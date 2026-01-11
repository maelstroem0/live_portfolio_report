"""
Import Service - Data import with proper calculations at ingest time.

Key principle: Derived fields (percent_of_nav, cost_basis) are calculated
during import, not at report time. This ensures data consistency and
allows any downstream consumer to access complete position data.
"""
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Dict, Optional, Tuple
import logging
import re

from sqlalchemy.orm import Session

from ..data.models import (
    Account, DailySnapshot, Position, Trade, CashTransaction,
    FifoPnlSummary, DailyPnlBreakdown,
    # Schema v2 models
    TaxLot, Order, DailyPositionSnapshot, DividendDetail
)
from ..parsers import FlexCSVParser, extract_daily_nav, extract_cash_flows, extract_cumulative_mtm_pnl
from ..parsers import FlexXMLParser, extract_daily_nav_xml, extract_cash_flows_xml
from ..parsers import ActivityStatementParser
from ..parsers import load_multi_account_report, AccountData

logger = logging.getLogger(__name__)

# Map IBKR raw transaction types to normalized internal types
CASH_TYPE_MAP = {
    'Deposits/Withdrawals': 'deposit_withdrawal',  # Normalized type for deposits/withdrawals
    'deposit': 'deposit',
    'withdrawal': 'withdrawal',
    'Dividends': 'dividend',
    'Payment In Lieu Of Dividends': 'dividend',
    'Withholding Tax': 'withholding_tax',
    'Broker Interest Paid': 'interest',
    'Broker Interest Received': 'interest',
    'Other Fees': 'fee',
}


def normalize_cash_type(ibkr_type: str) -> str:
    """Normalize IBKR transaction type to internal type."""
    return CASH_TYPE_MAP.get(ibkr_type, ibkr_type.lower() if ibkr_type else 'other')


def parse_option_description(description: str) -> Dict:
    """
    Parse IBKR option description to extract strike, expiry, put_call.

    Formats:
      "EWG 17APR26 43 C"      -> strike=43, expiry=2026-04-17, put_call=C
      "SPXW 30JAN26 6750 P"   -> strike=6750, expiry=2026-01-30, put_call=P
      "JPY 06MAR26 0.0064 C"  -> strike=0.0064, expiry=2026-03-06, put_call=C
      "ES 20MAR26 6650 P"     -> strike=6650, expiry=2026-03-20, put_call=P

    Returns:
        Dict with strike, expiry, put_call (or empty dict if parsing fails)
    """
    if not description:
        return {}

    # Pattern: SYMBOL DDMMMYY STRIKE C/P
    # Example: EWG 17APR26 43 C
    pattern = r'(\d{1,2})([A-Z]{3})(\d{2})\s+([0-9.]+)\s+([CP])$'
    match = re.search(pattern, description.upper())

    if not match:
        return {}

    day = int(match.group(1))
    month_str = match.group(2)
    year_2digit = int(match.group(3))
    strike_str = match.group(4)
    put_call = match.group(5)

    # Parse month
    months = {'JAN': 1, 'FEB': 2, 'MAR': 3, 'APR': 4, 'MAY': 5, 'JUN': 6,
              'JUL': 7, 'AUG': 8, 'SEP': 9, 'OCT': 10, 'NOV': 11, 'DEC': 12}
    month = months.get(month_str)
    if not month:
        return {}

    # Year (assume 20xx for 2-digit years)
    year = 2000 + year_2digit

    try:
        expiry = date(year, month, day)
        strike = float(strike_str)
        return {
            'strike': strike,
            'expiry': expiry,
            'put_call': put_call
        }
    except (ValueError, TypeError):
        return {}


class ImportService:
    """
    Service for importing IBKR Flex data into the database.

    Handles:
    - NAV/snapshot data
    - Position data with calculated weights
    - Trade data with P/L
    - Cash transactions
    """

    def __init__(self, session: Session):
        self.session = session

    def import_flex_csv(self, csv_path: Path) -> Dict[str, int]:
        """
        Import all data from IBKR Flex CSV file.

        Returns counts of imported records by type.
        """
        logger.info(f"Importing: {csv_path}")

        parser = FlexCSVParser(csv_path)
        parsed = parser.parse()

        counts = {
            'snapshots': 0,
            'positions': 0,
            'trades': 0,
            'cash_transactions': 0,
        }

        # Build NAV lookup for weight calculations
        nav_lookup = self._build_nav_lookup(parsed)

        # Build MTM P/L lookup for unrealized P/L (used when FifoPnlUnrealized is 0)
        mtm_lookup = self._build_mtm_lookup(parsed)

        # Import in order: accounts -> snapshots -> positions -> trades
        counts['snapshots'] = self._import_snapshots(parsed, nav_lookup)
        counts['positions'] = self._import_positions(parsed, nav_lookup, mtm_lookup)
        counts['trades'] = self._import_trades(parsed)
        counts['cash_transactions'] = self._import_cash_transactions(parsed)

        self.session.commit()

        logger.info(f"Import complete: {counts}")
        return counts

    def import_flex_xml(self, xml_path: Path) -> Dict[str, int]:
        """
        Import all data from IBKR Flex XML file.

        Returns counts of imported records by type.
        """
        logger.info(f"Importing XML: {xml_path}")

        parser = FlexXMLParser(xml_path)
        parsed = parser.parse()

        counts = {
            'snapshots': 0,
            'positions': 0,
            'trades': 0,
            'cash_transactions': 0,
        }

        # Build NAV lookup for weight calculations (XML version)
        nav_lookup = self._build_nav_lookup_xml(parsed)

        # Build MTM P/L lookup - XML has positions in 'mtm' key
        mtm_lookup = self._build_mtm_lookup_xml(parsed)

        # Import in order: accounts -> snapshots -> positions -> trades
        counts['snapshots'] = self._import_snapshots_xml(parsed, nav_lookup)
        counts['positions'] = self._import_positions(parsed, nav_lookup, mtm_lookup)
        counts['trades'] = self._import_trades(parsed)
        counts['cash_transactions'] = self._import_cash_transactions(parsed)

        self.session.commit()

        logger.info(f"XML import complete: {counts}")
        return counts

    def import_flex(self, file_path: Path) -> Dict[str, int]:
        """
        Auto-detect file format (CSV or XML) and import.
        """
        suffix = file_path.suffix.lower()
        if suffix == '.xml':
            return self.import_flex_xml(file_path)
        else:
            return self.import_flex_csv(file_path)

    def _build_nav_lookup(self, parsed: Dict) -> Dict[Tuple[str, date], float]:
        """
        Build lookup table: (account_id, date) -> NAV.

        Used to calculate percent_of_nav for positions.
        """
        nav_df = extract_daily_nav(parsed)
        lookup = {}

        for _, row in nav_df.iterrows():
            key = (row['account_id'], row['date'])
            lookup[key] = float(row['nav'])

        logger.debug(f"Built NAV lookup with {len(lookup)} entries")
        return lookup

    def _build_mtm_lookup(self, parsed: Dict) -> Dict[Tuple[str, str], float]:
        """
        Build lookup table: (account_id, symbol) -> cumulative MTM P/L.

        Used to populate unrealized_pnl when FifoPnlUnrealized is 0 in positions.
        """
        mtm_df = extract_cumulative_mtm_pnl(parsed)
        lookup = {}

        if mtm_df is None or mtm_df.empty:
            return lookup

        for _, row in mtm_df.iterrows():
            key = (row['account_id'], row['symbol'])
            lookup[key] = float(row['cumulative_pnl'])

        logger.debug(f"Built MTM lookup with {len(lookup)} entries")
        return lookup

    def _get_or_create_account(self, account_id: str, name: str = None) -> Account:
        """Get existing account or create new one."""
        account = self.session.query(Account).filter_by(account_id=account_id).first()
        if not account:
            account = Account(account_id=account_id, name=name or account_id)
            self.session.add(account)
            self.session.flush()  # Get ID
        return account

    def _import_snapshots(self, parsed: Dict, nav_lookup: Dict) -> int:
        """Import daily NAV snapshots."""
        nav_df = extract_daily_nav(parsed)
        cash_df = extract_cash_flows(parsed)

        # Build cash flow lookup
        cf_lookup = {}
        for _, row in cash_df.iterrows():
            key = (row['account_id'], row['date'])
            cf_lookup[key] = float(row['cash_flow'])

        count = 0
        for _, row in nav_df.iterrows():
            account = self._get_or_create_account(
                row['account_id'],
                row.get('account_name')
            )

            report_date = row['date']
            nav = float(row['nav'])
            cash_flow = cf_lookup.get((row['account_id'], report_date), 0.0)

            # Upsert snapshot
            existing = self.session.query(DailySnapshot).filter_by(
                account_id=account.id,
                date=report_date
            ).first()

            if existing:
                existing.nav = nav
                existing.cash = float(row.get('cash', 0) or 0)
                existing.securities_value = float(row.get('stock', 0) or 0)
            else:
                snapshot = DailySnapshot(
                    account_id=account.id,
                    date=report_date,
                    nav=nav,
                    cash=float(row.get('cash', 0) or 0),
                    securities_value=float(row.get('stock', 0) or 0),
                )
                self.session.add(snapshot)
                count += 1

        return count

    def _import_positions(self, parsed: Dict, nav_lookup: Dict, mtm_lookup: Dict) -> int:
        """
        Import position data with calculated weights.

        Key calculations at import time:
        - percent_of_nav: position_value / NAV (always calculated for consistency)
        - unrealized_pnl: from FifoPnlUnrealized, or fallback to MTM lookup
        - cost_basis: from CostBasisMoney, or derive from position_value - unrealized_pnl
        """
        positions_df = parsed.get('positions')
        if positions_df is None or positions_df.empty:
            return 0

        count = 0
        for _, row in positions_df.iterrows():
            account_id = row.get('ClientAccountID')
            if not account_id:
                continue

            account = self._get_or_create_account(account_id)
            report_date = row.get('ReportDate')
            symbol = str(row.get('Symbol', ''))[:50]

            if not report_date or not symbol:
                continue

            # Get position value
            position_value = self._safe_float(row.get('PositionValue'))

            # Get unrealized P/L - fallback to MTM lookup if FifoPnlUnrealized is 0
            unrealized_pnl = self._safe_float(row.get('FifoPnlUnrealized'))
            if unrealized_pnl is None or unrealized_pnl == 0:
                mtm_key = (account_id, symbol)
                unrealized_pnl = mtm_lookup.get(mtm_key, 0.0)

            # Get NAV for this account/date
            nav_key = (account_id, report_date)
            nav = nav_lookup.get(nav_key, 0.0)

            # Calculate percent_of_nav if not provided or if we have better data
            csv_pct = self._safe_float(row.get('PercentOfNAV'))
            if nav > 0 and position_value != 0:
                # Always calculate from position_value/NAV for consistency
                percent_of_nav = (position_value / nav) * 100
            elif csv_pct:
                percent_of_nav = csv_pct
            else:
                percent_of_nav = None

            # Calculate cost_basis if not provided (derive from value - P/L)
            csv_cost = self._safe_float(row.get('CostBasisMoney'))
            if csv_cost and csv_cost != 0:
                cost_basis = csv_cost
            elif position_value and unrealized_pnl is not None:
                cost_basis = position_value - unrealized_pnl
            else:
                cost_basis = None

            # Quantity and side
            qty = self._safe_float(row.get('Quantity'), 0)
            side = 'LONG' if qty >= 0 else 'SHORT'

            # Upsert position
            existing = self.session.query(Position).filter_by(
                account_id=account.id,
                report_date=report_date,
                symbol=symbol
            ).first()

            if existing:
                existing.quantity = qty
                existing.side = side
                existing.mark_price = self._safe_float(row.get('MarkPrice'))
                existing.position_value = position_value
                existing.cost_basis = cost_basis
                existing.unrealized_pnl = unrealized_pnl
                existing.percent_of_nav = percent_of_nav
            else:
                position = Position(
                    account_id=account.id,
                    report_date=report_date,
                    symbol=symbol,
                    description=str(row.get('Description', ''))[:200] if row.get('Description') else None,
                    asset_class=str(row.get('AssetClass', 'STK'))[:20],
                    underlying_symbol=str(row.get('UnderlyingSymbol', ''))[:20] if row.get('UnderlyingSymbol') else None,
                    strike=self._safe_float(row.get('Strike')),
                    expiry=row.get('Expiry') if row.get('Expiry') and not self._is_nat(row.get('Expiry')) else None,
                    put_call=str(row.get('Put/Call', ''))[:1] if row.get('Put/Call') else None,
                    multiplier=self._safe_float(row.get('Multiplier')),
                    quantity=qty,
                    side=side,
                    mark_price=self._safe_float(row.get('MarkPrice')),
                    position_value=position_value,
                    cost_basis=cost_basis,
                    unrealized_pnl=unrealized_pnl,
                    percent_of_nav=percent_of_nav,
                )
                self.session.add(position)
                count += 1

        return count

    def _import_trades(self, parsed: Dict) -> int:
        """Import trade data."""
        trades_df = parsed.get('trades')
        if trades_df is None or trades_df.empty:
            return 0

        count = 0
        for _, row in trades_df.iterrows():
            account_id = row.get('ClientAccountID')
            if not account_id:
                continue

            account = self._get_or_create_account(account_id)
            trade_date = row.get('TradeDate')
            symbol = str(row.get('Symbol', ''))[:50]
            trade_id = row.get('TradeID')

            if not trade_date or not symbol:
                continue

            # Normalize trade_id (strip .0 suffix from float conversion)
            if trade_id:
                trade_id_str = str(trade_id).rstrip('0').rstrip('.')
                existing = self.session.query(Trade).filter_by(
                    account_id=account.id,
                    trade_id=trade_id_str
                ).first()
                if existing:
                    continue
            else:
                trade_id_str = None

            qty = self._safe_float(row.get('Quantity'), 0)
            side = row.get('Buy/Sell', 'BUY' if qty > 0 else 'SELL')

            trade = Trade(
                account_id=account.id,
                trade_date=trade_date,
                symbol=symbol,
                description=str(row.get('Description', ''))[:200] if row.get('Description') else None,
                asset_class=str(row.get('AssetClass', 'STK'))[:20],
                underlying_symbol=str(row.get('UnderlyingSymbol', ''))[:20] if row.get('UnderlyingSymbol') else None,
                strike=self._safe_float(row.get('Strike')),
                expiry=row.get('Expiry') if row.get('Expiry') and not self._is_nat(row.get('Expiry')) else None,
                put_call=str(row.get('Put/Call', ''))[:1] if row.get('Put/Call') else None,
                multiplier=int(self._safe_float(row.get('Multiplier'), 1)),
                quantity=abs(qty),
                side=side,
                price=self._safe_float(row.get('TradePrice')),
                proceeds=self._safe_float(row.get('Proceeds')),
                commission=self._safe_float(row.get('IBCommission')),
                realized_pnl=self._calc_realized_pnl(row, side),
                trade_id=trade_id_str,
            )
            self.session.add(trade)
            count += 1

        return count

    def _import_cash_transactions(self, parsed: Dict) -> int:
        """Import cash transactions (dividends, interest, etc.)."""
        cash_df = parsed.get('cash_transactions')
        if cash_df is None or cash_df.empty:
            return 0

        count = 0
        for _, row in cash_df.iterrows():
            account_id = row.get('ClientAccountID')
            if not account_id:
                continue

            account = self._get_or_create_account(account_id)
            report_date = row.get('ReportDate')

            if not report_date:
                continue

            amount = self._safe_float(row.get('Amount'))
            if amount == 0:
                continue

            # Normalize IBKR type to internal type
            raw_type = str(row.get('Type', '')) if row.get('Type') else ''
            normalized_type = normalize_cash_type(raw_type)

            txn = CashTransaction(
                account_id=account.id,
                date=report_date,
                type=normalized_type[:50],
                symbol=str(row.get('Symbol', ''))[:20] if row.get('Symbol') else None,
                description=str(row.get('Description', ''))[:500] if row.get('Description') else None,
                amount=amount,
            )
            self.session.add(txn)
            count += 1

        return count

    @staticmethod
    def _safe_float(value, default: float = None) -> Optional[float]:
        """Safely convert value to float."""
        if value is None:
            return default
        try:
            import pandas as pd
            if pd.isna(value):
                return default
            return float(value)
        except (ValueError, TypeError):
            return default

    @staticmethod
    def _is_nat(value) -> bool:
        """Check if value is pandas NaT."""
        import pandas as pd
        return pd.isna(value)

    def _calc_realized_pnl(self, row, side: str) -> Optional[float]:
        """Calculate realized P/L for a trade.

        If FifoPnlRealized is provided and non-zero, use it.
        Otherwise for SELL trades, calculate from proceeds + cost.
        (cost is negative for sells, so proceeds + cost = profit)

        Note: XML has 'Cost' field, CSV has 'CostBasis' - check both.
        """
        fifo_pnl = self._safe_float(row.get('FifoPnlRealized'))
        if fifo_pnl and fifo_pnl != 0:
            return fifo_pnl

        # Only calculate for closing trades (SELL for long positions)
        if side != 'SELL':
            return None

        proceeds = self._safe_float(row.get('Proceeds'))
        # XML has 'Cost', CSV has 'CostBasis' - try both
        cost = self._safe_float(row.get('Cost')) or self._safe_float(row.get('CostBasis'))

        if proceeds is not None and cost is not None:
            # cost is negative for sells (debit), proceeds is positive
            # Realized P/L = proceeds + cost
            return proceeds + cost

        return None

    def _build_nav_lookup_xml(self, parsed: Dict) -> Dict[Tuple[str, date], float]:
        """Build NAV lookup for XML data."""
        nav_df = extract_daily_nav_xml(parsed)
        lookup = {}

        for _, row in nav_df.iterrows():
            key = (row['account_id'], row['date'])
            lookup[key] = float(row['nav'])

        logger.debug(f"Built XML NAV lookup with {len(lookup)} entries")
        return lookup

    def _build_mtm_lookup_xml(self, parsed: Dict) -> Dict[Tuple[str, str], float]:
        """Build MTM P/L lookup for XML data (uses 'Total' from positions)."""
        mtm_df = parsed.get('mtm')
        lookup = {}

        if mtm_df is None or mtm_df.empty:
            return lookup

        for _, row in mtm_df.iterrows():
            account_id = row.get('ClientAccountID')
            symbol = row.get('Symbol')
            total = self._safe_float(row.get('Total'))
            if account_id and symbol and total:
                key = (account_id, symbol)
                lookup[key] = lookup.get(key, 0) + total

        logger.debug(f"Built XML MTM lookup with {len(lookup)} entries")
        return lookup

    def _import_snapshots_xml(self, parsed: Dict, nav_lookup: Dict) -> int:
        """Import daily NAV snapshots from XML data."""
        nav_df = extract_daily_nav_xml(parsed)
        cash_df = extract_cash_flows_xml(parsed)

        # Build cash flow lookup
        cf_lookup = {}
        for _, row in cash_df.iterrows():
            key = (row['account_id'], row['date'])
            cf_lookup[key] = float(row['cash_flow'])

        count = 0
        for _, row in nav_df.iterrows():
            account = self._get_or_create_account(
                row['account_id'],
                row.get('account_name')
            )

            report_date = row['date']
            nav = float(row['nav'])

            # Upsert snapshot
            existing = self.session.query(DailySnapshot).filter_by(
                account_id=account.id,
                date=report_date
            ).first()

            if existing:
                existing.nav = nav
                existing.cash = float(row.get('cash', 0) or 0)
                existing.securities_value = float(row.get('stock', 0) or 0)
            else:
                snapshot = DailySnapshot(
                    account_id=account.id,
                    date=report_date,
                    nav=nav,
                    cash=float(row.get('cash', 0) or 0),
                    securities_value=float(row.get('stock', 0) or 0),
                )
                self.session.add(snapshot)
                count += 1

        return count

    # =========================================================================
    # Activity Statement Import (FIFO-based)
    # =========================================================================

    def import_activity_statement(self, csv_path: Path) -> Dict[str, int]:
        """
        Import data from IBKR Activity Statement CSV.

        This is the preferred import method for accurate FIFO P/L tracking.
        Activity Statements contain actual FIFO cost basis and realized P/L
        values that Flex Queries sometimes report as 0.

        Returns counts of imported records by type.
        """
        logger.info(f"Importing Activity Statement: {csv_path}")

        parser = ActivityStatementParser(csv_path)
        parsed = parser.parse()

        counts = {
            'snapshots': 0,
            'positions': 0,
            'trades': 0,
            'cash_transactions': 0,
            'fifo_summaries': 0,
            'daily_pnl': 0,
        }

        account_id = parsed['account_id']
        account = self._get_or_create_account(account_id)
        report_date = parsed['period_end']

        # Import in order
        counts['snapshots'] = self._import_activity_snapshots(account, parsed)
        counts['positions'] = self._import_activity_positions(account, parsed, report_date)
        counts['trades'] = self._import_activity_trades(account, parsed)
        counts['cash_transactions'] = self._import_activity_cash(account, parsed)
        counts['fifo_summaries'] = self._import_fifo_summaries(account, parsed, report_date)
        counts['daily_pnl'] = self._import_daily_pnl_breakdown(account, parsed, report_date)

        self.session.commit()

        logger.info(f"Activity Statement import complete: {counts}")
        return counts

    def _import_activity_snapshots(self, account: Account, parsed: Dict) -> int:
        """
        Import NAV snapshots from Activity Statement.

        Activity Statement provides period-level NAV (prior and current),
        so we create two snapshots: one for period_start and one for period_end.
        """
        nav_data = parsed.get('nav', {})
        if not nav_data:
            return 0

        count = 0
        period_start = parsed.get('period_start')
        period_end = parsed.get('period_end')

        # Import prior period snapshot (period_start)
        if period_start:
            prior_nav = self._safe_float(nav_data.get('prior_total'))
            prior_cash = self._safe_float(nav_data.get('prior_cash'))
            prior_stock = self._safe_float(nav_data.get('prior_stock'))

            if prior_nav is not None:
                existing = self.session.query(DailySnapshot).filter_by(
                    account_id=account.id,
                    date=period_start
                ).first()

                if existing:
                    existing.nav = prior_nav
                    existing.cash = prior_cash
                    existing.securities_value = prior_stock
                else:
                    snapshot = DailySnapshot(
                        account_id=account.id,
                        date=period_start,
                        nav=prior_nav,
                        cash=prior_cash,
                        securities_value=prior_stock,
                    )
                    self.session.add(snapshot)
                    count += 1

        # Import current period snapshot (period_end)
        if period_end:
            current_nav = self._safe_float(nav_data.get('current_total'))
            current_cash = self._safe_float(nav_data.get('current_cash'))
            current_stock = self._safe_float(nav_data.get('current_stock'))

            if current_nav is not None:
                existing = self.session.query(DailySnapshot).filter_by(
                    account_id=account.id,
                    date=period_end
                ).first()

                if existing:
                    existing.nav = current_nav
                    existing.cash = current_cash
                    existing.securities_value = current_stock
                else:
                    snapshot = DailySnapshot(
                        account_id=account.id,
                        date=period_end,
                        nav=current_nav,
                        cash=current_cash,
                        securities_value=current_stock,
                    )
                    self.session.add(snapshot)
                    count += 1

        return count

    def _import_activity_positions(self, account: Account, parsed: Dict, report_date: date) -> int:
        """
        Import positions from Activity Statement with FIFO cost basis.

        Key fields from Activity Statement:
        - cost_price: FIFO average cost per share
        - cost_basis: Total FIFO cost (qty * cost_price)
        - unrealized_pnl: FIFO unrealized P/L
        """
        positions = parsed.get('positions', [])
        if not positions:
            return 0

        # Get current NAV for percent_of_nav calculation
        nav_data = parsed.get('nav', {})
        nav = self._safe_float(nav_data.get('current_total'))

        count = 0
        for pos in positions:
            symbol = pos.get('symbol')
            if not symbol:
                continue

            position_value = self._safe_float(pos.get('position_value'))  # Parser uses position_value
            cost_basis = self._safe_float(pos.get('cost_basis'))
            cost_price = self._safe_float(pos.get('cost_price'))
            unrealized_pnl = self._safe_float(pos.get('unrealized_pnl'))
            qty = self._safe_float(pos.get('quantity'), 0)

            # Calculate percent_of_nav
            percent_of_nav = None
            if nav and nav > 0 and position_value:
                percent_of_nav = (position_value / nav) * 100

            side = 'LONG' if qty >= 0 else 'SHORT'

            existing = self.session.query(Position).filter_by(
                account_id=account.id,
                report_date=report_date,
                symbol=symbol
            ).first()

            if existing:
                existing.quantity = qty
                existing.side = side
                existing.mark_price = self._safe_float(pos.get('close_price'))
                existing.position_value = position_value
                existing.cost_basis = cost_basis
                existing.cost_price = cost_price
                existing.unrealized_pnl = unrealized_pnl
                existing.percent_of_nav = percent_of_nav
            else:
                position = Position(
                    account_id=account.id,
                    report_date=report_date,
                    symbol=symbol,
                    description=pos.get('description', '')[:200] if pos.get('description') else None,
                    asset_class=pos.get('asset_class', 'STK')[:20],
                    underlying_symbol=pos.get('underlying')[:20] if pos.get('underlying') else None,
                    strike=self._safe_float(pos.get('strike')),
                    expiry=pos.get('expiry') if pos.get('expiry') else None,
                    put_call=pos.get('put_call', '')[:1] if pos.get('put_call') else None,
                    multiplier=self._safe_float(pos.get('multiplier')),
                    quantity=qty,
                    side=side,
                    mark_price=self._safe_float(pos.get('close_price')),
                    position_value=position_value,
                    cost_basis=cost_basis,
                    cost_price=cost_price,
                    unrealized_pnl=unrealized_pnl,
                    percent_of_nav=percent_of_nav,
                )
                self.session.add(position)
                count += 1

        return count

    def _import_activity_trades(self, account: Account, parsed: Dict) -> int:
        """
        Import trades from Activity Statement with FIFO realized P/L.

        Key fields:
        - basis: FIFO cost basis for closing trades
        - realized_pnl: FIFO realized P/L (Proceeds - Basis)
        - open_close: O=opening, C=closing
        """
        trades = parsed.get('trades', [])
        if not trades:
            return 0

        count = 0
        for trade in trades:
            symbol = trade.get('symbol')
            trade_date = trade.get('trade_date')  # Parser uses trade_date, not date
            if not symbol or not trade_date:
                continue

            # Generate unique trade_id from date+symbol+qty+price
            qty = self._safe_float(trade.get('quantity'), 0)
            price = self._safe_float(trade.get('price'))
            trade_id = f"{trade_date}_{symbol}_{qty}_{price}"

            existing = self.session.query(Trade).filter_by(
                account_id=account.id,
                trade_id=trade_id
            ).first()
            if existing:
                continue

            # Use side from parser, or determine from qty
            side = trade.get('side', 'BUY' if qty > 0 else 'SELL')
            open_close = trade.get('open_close')  # Parser extracts this directly

            trade_obj = Trade(
                account_id=account.id,
                trade_date=trade_date,
                symbol=symbol,
                description=trade.get('description', '')[:200] if trade.get('description') else None,
                asset_class=trade.get('asset_class', 'STK')[:20],
                underlying_symbol=trade.get('underlying')[:20] if trade.get('underlying') else None,
                strike=self._safe_float(trade.get('strike')),
                expiry=trade.get('expiry') if trade.get('expiry') else None,
                put_call=trade.get('put_call', '')[:1] if trade.get('put_call') else None,
                multiplier=int(self._safe_float(trade.get('multiplier'), 1)),
                quantity=abs(qty),
                side=side,
                price=price,
                proceeds=self._safe_float(trade.get('proceeds')),
                commission=self._safe_float(trade.get('commission')),
                cost_basis=self._safe_float(trade.get('basis')),  # Parser uses 'basis' not 'cost_basis'
                realized_pnl=self._safe_float(trade.get('realized_pnl')),
                mtm_pnl=self._safe_float(trade.get('mtm_pnl')),
                open_close=open_close,
                trade_id=trade_id,
            )
            self.session.add(trade_obj)
            count += 1

        return count

    def _import_activity_cash(self, account: Account, parsed: Dict) -> int:
        """
        Import cash transactions from Activity Statement sections.

        Note: cash_report is a summary dict (not a list), so deposits/withdrawals
        would need to come from a separate Deposits section if available.
        """
        count = 0

        # Import dividends
        for div in parsed.get('dividends', []):
            if self._import_cash_txn(account, div, 'dividend'):
                count += 1

        # Import interest
        for interest in parsed.get('interest', []):
            if self._import_cash_txn(account, interest, 'interest'):
                count += 1

        # Import fees
        for fee in parsed.get('fees', []):
            if self._import_cash_txn(account, fee, 'fee'):
                count += 1

        # Import withholding tax
        for tax in parsed.get('withholding_tax', []):
            if self._import_cash_txn(account, tax, 'withholding_tax'):
                count += 1

        # Note: cash_report is a summary dict with totals, not individual transactions
        # Deposits/withdrawals would be in a separate 'Deposits & Withdrawals' section if present

        return count

    def _import_cash_txn(self, account: Account, row: Dict, txn_type: str) -> bool:
        """Import a single cash transaction. Returns True if imported."""
        txn_date = row.get('date')
        amount = self._safe_float(row.get('amount'))

        if not txn_date or amount == 0 or amount is None:
            return False

        # Check for duplicate using date+type+amount+symbol
        symbol = row.get('symbol', '')
        desc = row.get('description', '')

        # Simple dedup: check if exists with same date/type/amount
        existing = self.session.query(CashTransaction).filter_by(
            account_id=account.id,
            date=txn_date,
            type=txn_type,
            amount=amount,
            symbol=symbol[:20] if symbol else None
        ).first()
        if existing:
            return False

        txn = CashTransaction(
            account_id=account.id,
            date=txn_date,
            type=txn_type[:50],
            symbol=symbol[:20] if symbol else None,
            description=desc[:500] if desc else None,
            amount=amount,
        )
        self.session.add(txn)
        return True

    def _import_fifo_summaries(self, account: Account, parsed: Dict, report_date: date) -> int:
        """Import per-symbol FIFO P/L summary from Realized & Unrealized section."""
        summaries = parsed.get('fifo_pnl_summary', [])
        if not summaries:
            return 0

        count = 0
        for row in summaries:
            symbol = row.get('symbol')
            if not symbol:
                continue

            existing = self.session.query(FifoPnlSummary).filter_by(
                account_id=account.id,
                report_date=report_date,
                symbol=symbol
            ).first()

            if existing:
                existing.realized_st_profit = self._safe_float(row.get('realized_st_profit'))
                existing.realized_st_loss = self._safe_float(row.get('realized_st_loss'))
                existing.realized_lt_profit = self._safe_float(row.get('realized_lt_profit'))
                existing.realized_lt_loss = self._safe_float(row.get('realized_lt_loss'))
                existing.realized_total = self._safe_float(row.get('realized_total'))
                existing.unrealized_st_profit = self._safe_float(row.get('unrealized_st_profit'))
                existing.unrealized_st_loss = self._safe_float(row.get('unrealized_st_loss'))
                existing.unrealized_lt_profit = self._safe_float(row.get('unrealized_lt_profit'))
                existing.unrealized_lt_loss = self._safe_float(row.get('unrealized_lt_loss'))
                existing.unrealized_total = self._safe_float(row.get('unrealized_total'))
            else:
                summary = FifoPnlSummary(
                    account_id=account.id,
                    report_date=report_date,
                    symbol=symbol,
                    realized_st_profit=self._safe_float(row.get('realized_st_profit')),
                    realized_st_loss=self._safe_float(row.get('realized_st_loss')),
                    realized_lt_profit=self._safe_float(row.get('realized_lt_profit')),
                    realized_lt_loss=self._safe_float(row.get('realized_lt_loss')),
                    realized_total=self._safe_float(row.get('realized_total')),
                    unrealized_st_profit=self._safe_float(row.get('unrealized_st_profit')),
                    unrealized_st_loss=self._safe_float(row.get('unrealized_st_loss')),
                    unrealized_lt_profit=self._safe_float(row.get('unrealized_lt_profit')),
                    unrealized_lt_loss=self._safe_float(row.get('unrealized_lt_loss')),
                    unrealized_total=self._safe_float(row.get('unrealized_total')),
                )
                self.session.add(summary)
                count += 1

        return count

    def _import_daily_pnl_breakdown(self, account: Account, parsed: Dict, report_date: date) -> int:
        """
        Import daily P/L breakdown from Change in NAV section.

        Parser field names → DB column names:
        - mark_to_market → mtm_pnl
        - change_in_dividend_accruals → dividend_accrual_change
        - change_in_interest_accruals → interest_accrual_change
        """
        change_in_nav = parsed.get('change_in_nav', {})
        if not change_in_nav:
            return 0

        existing = self.session.query(DailyPnlBreakdown).filter_by(
            account_id=account.id,
            report_date=report_date
        ).first()

        if existing:
            existing.starting_value = self._safe_float(change_in_nav.get('starting_value'))
            existing.ending_value = self._safe_float(change_in_nav.get('ending_value'))
            existing.mtm_pnl = self._safe_float(change_in_nav.get('mark_to_market'))
            existing.dividends = self._safe_float(change_in_nav.get('dividends'))
            existing.dividend_accrual_change = self._safe_float(change_in_nav.get('change_in_dividend_accruals'))
            existing.withholding_tax = self._safe_float(change_in_nav.get('withholding_tax'))
            existing.interest = self._safe_float(change_in_nav.get('interest'))
            existing.interest_accrual_change = self._safe_float(change_in_nav.get('change_in_interest_accruals'))
            existing.commissions = self._safe_float(change_in_nav.get('commissions'))
            existing.other_fees = self._safe_float(change_in_nav.get('other_fees'))
            existing.deposits_withdrawals = self._safe_float(
                change_in_nav.get('deposits_withdrawals') or change_in_nav.get('deposits_&_withdrawals')
            )
            existing.twr_pct = self._safe_float(change_in_nav.get('twr'))
            return 0
        else:
            breakdown = DailyPnlBreakdown(
                account_id=account.id,
                report_date=report_date,
                starting_value=self._safe_float(change_in_nav.get('starting_value')),
                ending_value=self._safe_float(change_in_nav.get('ending_value')),
                mtm_pnl=self._safe_float(change_in_nav.get('mark_to_market')),
                dividends=self._safe_float(change_in_nav.get('dividends')),
                dividend_accrual_change=self._safe_float(change_in_nav.get('change_in_dividend_accruals')),
                withholding_tax=self._safe_float(change_in_nav.get('withholding_tax')),
                interest=self._safe_float(change_in_nav.get('interest')),
                interest_accrual_change=self._safe_float(change_in_nav.get('change_in_interest_accruals')),
                commissions=self._safe_float(change_in_nav.get('commissions')),
                other_fees=self._safe_float(change_in_nav.get('other_fees')),
                deposits_withdrawals=self._safe_float(
                    change_in_nav.get('deposits_withdrawals') or change_in_nav.get('deposits_&_withdrawals')
                ),
                twr_pct=self._safe_float(change_in_nav.get('twr')),
            )
            self.session.add(breakdown)
            return 1

    # =========================================================================
    # Multi-Account Custom Statement Import
    # =========================================================================

    def import_multi_account_statement(self, csv_path: Path) -> Dict[str, int]:
        """
        Import data from multi-account custom Activity Statement.

        This is the PREFERRED import method - single file contains:
        - Pre-calculated TWR from IBKR
        - Prior + Current positions (enables closed position detection)
        - FIFO cost basis and realized P/L
        - Complete P/L breakdown (MTM, dividends, interest, fees)
        - All accounts bundled together
        - Schema v2: Individual tax lots, execution times, orders, dividend details

        Returns counts of imported records by type.
        """
        logger.info(f"Importing Multi-Account Statement: {csv_path}")

        report = load_multi_account_report(str(csv_path))

        counts = {
            'snapshots': 0,
            'positions': 0,
            'trades': 0,
            'cash_transactions': 0,
            'fifo_summaries': 0,
            'daily_pnl': 0,
            # Schema v2
            'tax_lots': 0,
            'daily_position_snapshots': 0,
            'dividend_details': 0,
        }

        for account_id, acc_data in report.accounts.items():
            account = self._get_or_create_account(
                account_id,
                acc_data.account_alias or acc_data.name
            )

            # Import each section
            counts['snapshots'] += self._import_multi_snapshots(
                account, acc_data, report.period_start, report.period_end
            )
            counts['positions'] += self._import_multi_positions(
                account, acc_data, report.period_start, report.period_end
            )
            counts['trades'] += self._import_multi_trades(account, acc_data)
            counts['cash_transactions'] += self._import_multi_cash(account, acc_data)
            counts['fifo_summaries'] += self._import_multi_fifo_summary(
                account, acc_data, report.period_end
            )
            counts['daily_pnl'] += self._import_multi_daily_pnl(
                account, acc_data, report.period_end
            )
            # Schema v2: Import new data types
            counts['tax_lots'] += self._import_multi_tax_lots(account, acc_data)
            counts['daily_position_snapshots'] += self._import_daily_position_snapshots(
                account, acc_data, report.period_end
            )
            counts['dividend_details'] += self._import_multi_dividend_details(
                account, acc_data
            )

        self.session.commit()

        logger.info(f"Multi-account import complete: {counts}")
        return counts

    def _import_multi_snapshots(
        self, account: Account, acc_data: AccountData,
        period_start: date, period_end: date
    ) -> int:
        """Import NAV snapshots from multi-account report.

        For single-day files (period_start == period_end, e.g., Jan 2):
        - prior_nav is EOD of previous trading day (not calendar day)
        - current_nav is EOD of this date
        - Only import prior_nav if no snapshots exist yet (first file)

        For multi-day files (period_start != period_end, e.g., Jan 1-9):
        - prior_nav is EOD period_start
        - current_nav is EOD period_end
        """
        from datetime import timedelta
        count = 0

        is_single_day = (period_start == period_end)

        # Prior period snapshot
        if acc_data.prior_nav is not None:
            prior_nav = float(acc_data.prior_nav)
            prior_cash = float(acc_data.nav.get('prior_cash') or 0)
            prior_stock = float(acc_data.nav.get('prior_stock') or 0)

            if is_single_day:
                # Single-day: prior_nav is previous trading day
                # Only import if no snapshots exist (this is first file)
                has_snapshots = self.session.query(DailySnapshot).filter_by(
                    account_id=account.id
                ).first() is not None

                if not has_snapshots:
                    # First file - calculate prior date (previous trading day)
                    # Go back 1 day, then skip weekends
                    prior_date = period_start - timedelta(days=1)
                    while prior_date.weekday() >= 5:  # Sat=5, Sun=6
                        prior_date -= timedelta(days=1)

                    snapshot = DailySnapshot(
                        account_id=account.id,
                        date=prior_date,
                        nav=prior_nav,
                        cash=prior_cash,
                        securities_value=prior_stock,
                    )
                    self.session.add(snapshot)
                    count += 1
            else:
                # Multi-day file: prior_nav goes to period_start
                existing = self.session.query(DailySnapshot).filter_by(
                    account_id=account.id,
                    date=period_start
                ).first()

                if existing:
                    existing.nav = prior_nav
                    existing.cash = prior_cash
                    existing.securities_value = prior_stock
                else:
                    snapshot = DailySnapshot(
                        account_id=account.id,
                        date=period_start,
                        nav=prior_nav,
                        cash=prior_cash,
                        securities_value=prior_stock,
                    )
                    self.session.add(snapshot)
                    count += 1

        # Current period snapshot (period_end)
        if acc_data.current_nav is not None:
            current_nav = float(acc_data.current_nav)
            current_cash = float(acc_data.nav.get('current_cash') or 0)
            current_stock = float(acc_data.nav.get('current_stock') or 0)

            existing = self.session.query(DailySnapshot).filter_by(
                account_id=account.id,
                date=period_end
            ).first()

            if existing:
                existing.nav = current_nav
                existing.cash = current_cash
                existing.securities_value = current_stock
            else:
                snapshot = DailySnapshot(
                    account_id=account.id,
                    date=period_end,
                    nav=current_nav,
                    cash=current_cash,
                    securities_value=current_stock,
                )
                self.session.add(snapshot)
                count += 1

        return count

    def _import_multi_positions(
        self, account: Account, acc_data: AccountData,
        period_start: date, period_end: date
    ) -> int:
        """
        Import positions from MTM positions (prior+current) and open positions (FIFO).

        MTM positions contain prior_quantity and quantity - used for position tracking.
        Open positions contain FIFO cost_basis - used for P/L calculation.
        """
        count = 0
        current_nav = float(acc_data.current_nav or 0)
        prior_nav = float(acc_data.prior_nav or 0)

        # Build cost basis lookup from open positions (FIFO)
        cost_lookup = {}
        for pos in acc_data.open_positions:
            symbol = pos.get('symbol')
            if symbol:
                cost_lookup[symbol] = {
                    'cost_basis': float(pos.get('cost_basis') or 0),
                    'cost_price': float(pos.get('cost_price') or 0),
                    'unrealized_pnl': float(pos.get('unrealized_pnl') or 0),
                }

        # For sequential daily imports, we need:
        # 1. Prior positions (to establish starting state on first file)
        # 2. Current positions INCLUDING qty=0 (to track closures)

        is_single_day = (period_start == period_end)

        # Import from MTM positions (has both prior and current)
        for pos in acc_data.mtm_positions:
            symbol = pos.get('symbol')
            if not symbol:
                continue

            prior_qty = float(pos.get('prior_quantity') or 0)
            current_qty = float(pos.get('quantity') or 0)

            # For first file only: import prior positions to establish baseline
            # (Check if we have any positions for this account yet)
            if prior_qty != 0 and not is_single_day:
                # Multi-day file: import prior to period_start
                prior_value = float(pos.get('prior_market_value') or 0)
                prior_price = float(pos.get('prior_price') or 0)
                pct_nav = (prior_value / prior_nav * 100) if prior_nav > 0 else None

                existing = self.session.query(Position).filter_by(
                    account_id=account.id,
                    report_date=period_start,
                    symbol=symbol
                ).first()

                if not existing:
                    position = Position(
                        account_id=account.id,
                        report_date=period_start,
                        symbol=symbol,
                        description=pos.get('description', '')[:200] if pos.get('description') else None,
                        asset_class=self._normalize_asset_class(pos.get('asset_class', 'STK')),
                        quantity=prior_qty,
                        side='LONG' if prior_qty >= 0 else 'SHORT',
                        mark_price=prior_price,
                        position_value=prior_value,
                        percent_of_nav=pct_nav,
                    )
                    self.session.add(position)
                    count += 1

            elif prior_qty != 0 and is_single_day:
                # Single-day file: check if this is first file (no existing positions)
                has_positions = self.session.query(Position).filter_by(
                    account_id=account.id
                ).first() is not None

                if not has_positions:
                    # First file - import prior as day before
                    from datetime import timedelta
                    prior_date = period_start - timedelta(days=1)
                    while prior_date.weekday() >= 5:
                        prior_date -= timedelta(days=1)

                    prior_value = float(pos.get('prior_market_value') or 0)
                    prior_price = float(pos.get('prior_price') or 0)
                    pct_nav = (prior_value / prior_nav * 100) if prior_nav > 0 else None

                    position = Position(
                        account_id=account.id,
                        report_date=prior_date,
                        symbol=symbol,
                        description=pos.get('description', '')[:200] if pos.get('description') else None,
                        asset_class=self._normalize_asset_class(pos.get('asset_class', 'STK')),
                        quantity=prior_qty,
                        side='LONG' if prior_qty >= 0 else 'SHORT',
                        mark_price=prior_price,
                        position_value=prior_value,
                        percent_of_nav=pct_nav,
                    )
                    self.session.add(position)
                    count += 1

            # ALWAYS import current position (including qty=0 for closures)
            # This is the END-OF-DAY state for period_end
            current_value = float(pos.get('market_value') or 0)
            current_price = float(pos.get('price') or 0)

            # Get FIFO data from open positions (only exists for qty > 0)
            # For options: description has full symbol (e.g., "EWG 17APR26 43 C")
            # For stocks: symbol matches directly
            lookup_key = symbol
            description = pos.get('description', '')
            # Check if description looks like an option symbol (has strike/expiry)
            if description and ' ' in description and any(c.isdigit() for c in description):
                # Try full description as lookup key for options
                lookup_key = description.strip()
                if lookup_key not in cost_lookup:
                    lookup_key = symbol  # Fall back to symbol

            fifo = cost_lookup.get(lookup_key, {})
            cost_basis = fifo.get('cost_basis') if current_qty != 0 else None
            cost_price = fifo.get('cost_price') if current_qty != 0 else None
            unrealized_pnl = fifo.get('unrealized_pnl') if current_qty != 0 else None

            pct_nav = (current_value / current_nav * 100) if current_nav > 0 and current_qty != 0 else None

            existing = self.session.query(Position).filter_by(
                account_id=account.id,
                report_date=period_end,
                symbol=symbol
            ).first()

            if existing:
                existing.quantity = current_qty
                existing.mark_price = current_price
                existing.position_value = current_value
                existing.cost_basis = cost_basis
                existing.cost_price = cost_price
                existing.unrealized_pnl = unrealized_pnl
                existing.percent_of_nav = pct_nav
                # Update option details if not set
                if existing.asset_class in ('OPT', 'FOP') and not existing.strike:
                    opt_details = parse_option_description(description)
                    existing.strike = opt_details.get('strike')
                    existing.expiry = opt_details.get('expiry')
                    existing.put_call = opt_details.get('put_call')
            else:
                # Parse option details from description
                asset_class = self._normalize_asset_class(pos.get('asset_class', 'STK'))
                opt_details = {}
                if asset_class in ('OPT', 'FOP'):
                    opt_details = parse_option_description(description)

                position = Position(
                    account_id=account.id,
                    report_date=period_end,
                    symbol=symbol,
                    description=pos.get('description', '')[:200] if pos.get('description') else None,
                    asset_class=asset_class,
                    quantity=current_qty,
                    side='LONG' if current_qty >= 0 else 'SHORT',
                    mark_price=current_price,
                    position_value=current_value,
                    cost_basis=cost_basis,
                    cost_price=cost_price,
                    unrealized_pnl=unrealized_pnl,
                    percent_of_nav=pct_nav,
                    strike=opt_details.get('strike'),
                    expiry=opt_details.get('expiry'),
                    put_call=opt_details.get('put_call'),
                )
                self.session.add(position)
                count += 1

        return count

    def _normalize_asset_class(self, raw: str) -> str:
        """Normalize asset class to standard format."""
        if not raw:
            return 'STK'
        raw_upper = raw.upper()
        if 'STOCK' in raw_upper:
            return 'STK'
        if 'OPTION' in raw_upper and 'FUTURE' in raw_upper:
            return 'FOP'
        if 'OPTION' in raw_upper:
            return 'OPT'
        if 'FUTURE' in raw_upper:
            return 'FUT'
        if 'FOREX' in raw_upper:
            return 'CASH'
        return raw[:20]

    def _is_drip_trade(
        self, account_id: int, symbol: str, trade_date: date,
        qty: float, side: str, code: str
    ) -> bool:
        """
        Detect if trade is DRIP-related (dividend reinvestment).

        Primary detection: Non-integer qty = DRIP
        - BUY with fractional qty = DRIP purchase
        - SELL with fractional qty = selling DRIP shares (not a real close)

        Real trades are always whole shares.

        Returns True if trade is DRIP-related.
        """
        # Non-integer qty = DRIP (real trades are always whole shares)
        if qty != int(qty):
            return True

        # Code 'R' is explicit DRIP marker
        if 'R' in code:
            return True

        return False

    def _import_multi_trades(self, account: Account, acc_data: AccountData) -> int:
        """Import trades with FIFO realized P/L, DRIP detection, and execution time."""
        count = 0

        for trade in acc_data.trades:
            symbol = trade.get('symbol')
            trade_date = trade.get('trade_date')
            if not symbol or not trade_date:
                continue

            # Generate trade_id (include execution_time for uniqueness)
            qty = float(trade.get('quantity') or 0)
            price = float(trade.get('trade_price') or 0)
            exec_time = trade.get('execution_time')
            time_str = str(exec_time) if exec_time else ''
            trade_id = f"{trade_date}_{symbol}_{qty}_{price}_{time_str}"

            existing = self.session.query(Trade).filter_by(
                account_id=account.id,
                trade_id=trade_id
            ).first()
            if existing:
                continue

            # Determine side from code (O=open/buy, C=close/sell)
            # Code can be compound like "C;P" (Close;Partial) or "O;R" (Open;Reinvest)
            code = trade.get('code', '')
            if 'C' in code:
                side = 'SELL'
                open_close = 'C'
            elif 'O' in code:
                side = 'BUY'
                open_close = 'O'
            else:
                # Determine from proceeds sign (negative = buy)
                proceeds = float(trade.get('proceeds') or 0)
                side = 'BUY' if proceeds < 0 else 'SELL'
                open_close = None

            # Detect DRIP trades
            is_drip = self._is_drip_trade(
                account.id, symbol, trade_date, abs(qty), side, code
            )

            trade_obj = Trade(
                account_id=account.id,
                trade_date=trade_date,
                symbol=symbol,
                asset_class=self._normalize_asset_class(trade.get('asset_class', 'STK')),
                quantity=abs(qty),
                side=side,
                price=price,
                proceeds=float(trade.get('proceeds') or 0),
                commission=float(trade.get('commission') or 0),
                cost_basis=float(trade.get('basis') or 0),
                realized_pnl=float(trade.get('realized_pnl') or 0),
                mtm_pnl=float(trade.get('mtm_pnl') or 0),
                open_close=open_close,
                trade_id=trade_id,
                is_drip=1 if is_drip else 0,
                # Schema v2: execution time and trade code
                execution_time=exec_time,
                trade_code=code,
            )
            self.session.add(trade_obj)
            count += 1

        return count

    def _import_multi_cash(self, account: Account, acc_data: AccountData) -> int:
        """Import cash transactions (dividends, interest, deposits/withdrawals)."""
        count = 0

        # Import dividends
        for div in acc_data.dividends:
            div_date = div.get('date')
            amount = float(div.get('amount') or 0)
            if not div_date or amount == 0:
                continue

            symbol = div.get('symbol', '')
            existing = self.session.query(CashTransaction).filter_by(
                account_id=account.id,
                date=div_date,
                type='dividend',
                amount=amount,
                symbol=symbol[:20] if symbol else None
            ).first()
            if existing:
                continue

            txn = CashTransaction(
                account_id=account.id,
                date=div_date,
                type='dividend',
                symbol=symbol[:20] if symbol else None,
                description=div.get('description', '')[:500] if div.get('description') else None,
                amount=amount,
            )
            self.session.add(txn)
            count += 1

        # Import interest
        for interest in acc_data.interest:
            int_date = interest.get('date')
            amount = float(interest.get('amount') or 0)
            if not int_date or amount == 0:
                continue

            existing = self.session.query(CashTransaction).filter_by(
                account_id=account.id,
                date=int_date,
                type='interest',
                amount=amount
            ).first()
            if existing:
                continue

            txn = CashTransaction(
                account_id=account.id,
                date=int_date,
                type='interest',
                description=interest.get('description', '')[:500] if interest.get('description') else None,
                amount=amount,
            )
            self.session.add(txn)
            count += 1

        # Import deposits/withdrawals
        for dw in acc_data.deposits_withdrawals:
            settle_date = dw.get('settle_date')
            amount = float(dw.get('amount') or 0)
            if not settle_date or amount == 0:
                continue

            # For TWR, use the NAV-effective date (when NAV was adjusted)
            # In IBKR single-day reports, cash flows appear in "Change in NAV"
            # for the report period, even if settlement is next day.
            # Use settle_date - 1 day as the effective date for TWR.
            # This matches when IBKR applies the NAV adjustment.
            from datetime import timedelta
            effective_date = settle_date - timedelta(days=1)

            # Skip weekends (if Friday withdrawal settles Monday, effective is Friday)
            while effective_date.weekday() >= 5:
                effective_date -= timedelta(days=1)

            # Determine type from amount sign
            txn_type = 'deposit' if amount > 0 else 'withdrawal'

            existing = self.session.query(CashTransaction).filter_by(
                account_id=account.id,
                date=effective_date,
                type=txn_type,
                amount=amount
            ).first()
            if existing:
                continue

            txn = CashTransaction(
                account_id=account.id,
                date=effective_date,
                type=txn_type,
                description=dw.get('description', '')[:500] if dw.get('description') else None,
                amount=amount,
            )
            self.session.add(txn)
            count += 1

        return count

    def _import_multi_fifo_summary(
        self, account: Account, acc_data: AccountData, report_date: date
    ) -> int:
        """Import per-symbol FIFO P/L summary with cumulative realized P/L.

        IBKR daily reports show:
        - Realized P/L: Daily increment (what was realized THAT day)
        - Unrealized P/L: Point-in-time snapshot (current mark-to-market)

        We cumulate realized P/L across days to get YTD totals.
        Unrealized is stored as-is (point-in-time).
        """
        count = 0

        # Get previous day's cumulative realized P/L for this account
        from sqlalchemy import func
        prev_date = self.session.query(func.max(FifoPnlSummary.report_date)).filter(
            FifoPnlSummary.account_id == account.id,
            FifoPnlSummary.report_date < report_date
        ).scalar()

        # Build lookup of previous cumulative realized by symbol
        prev_realized = {}
        if prev_date:
            prev_records = self.session.query(FifoPnlSummary).filter(
                FifoPnlSummary.account_id == account.id,
                FifoPnlSummary.report_date == prev_date
            ).all()
            for rec in prev_records:
                prev_realized[rec.symbol] = {
                    'realized_st_profit': float(rec.realized_st_profit or 0),
                    'realized_st_loss': float(rec.realized_st_loss or 0),
                    'realized_lt_profit': float(rec.realized_lt_profit or 0),
                    'realized_lt_loss': float(rec.realized_lt_loss or 0),
                    'realized_total': float(rec.realized_total or 0),
                }

        # Track which symbols we process from today's data
        processed_symbols = set()

        for summary in acc_data.fifo_summary:
            symbol = summary.get('symbol')
            if not symbol:
                continue
            processed_symbols.add(symbol)

            # Get this day's incremental realized P/L from IBKR
            day_realized_st_profit = float(summary.get('realized_st_profit') or 0)
            day_realized_st_loss = float(summary.get('realized_st_loss') or 0)
            day_realized_lt_profit = float(summary.get('realized_lt_profit') or 0)
            day_realized_lt_loss = float(summary.get('realized_lt_loss') or 0)
            day_realized_total = float(summary.get('realized_total') or 0)

            # Add to previous cumulative to get new cumulative
            prev = prev_realized.get(symbol, {})
            cum_realized_st_profit = prev.get('realized_st_profit', 0) + day_realized_st_profit
            cum_realized_st_loss = prev.get('realized_st_loss', 0) + day_realized_st_loss
            cum_realized_lt_profit = prev.get('realized_lt_profit', 0) + day_realized_lt_profit
            cum_realized_lt_loss = prev.get('realized_lt_loss', 0) + day_realized_lt_loss
            cum_realized_total = prev.get('realized_total', 0) + day_realized_total

            # Unrealized is point-in-time (not cumulated)
            unrealized_st_profit = float(summary.get('unrealized_st_profit') or 0)
            unrealized_st_loss = float(summary.get('unrealized_st_loss') or 0)
            unrealized_lt_profit = float(summary.get('unrealized_lt_profit') or 0)
            unrealized_lt_loss = float(summary.get('unrealized_lt_loss') or 0)
            unrealized_total = float(summary.get('unrealized_total') or 0)

            existing = self.session.query(FifoPnlSummary).filter_by(
                account_id=account.id,
                report_date=report_date,
                symbol=symbol
            ).first()

            if existing:
                existing.realized_st_profit = cum_realized_st_profit
                existing.realized_st_loss = cum_realized_st_loss
                existing.realized_lt_profit = cum_realized_lt_profit
                existing.realized_lt_loss = cum_realized_lt_loss
                existing.realized_total = cum_realized_total
                existing.unrealized_st_profit = unrealized_st_profit
                existing.unrealized_st_loss = unrealized_st_loss
                existing.unrealized_lt_profit = unrealized_lt_profit
                existing.unrealized_lt_loss = unrealized_lt_loss
                existing.unrealized_total = unrealized_total
            else:
                fifo = FifoPnlSummary(
                    account_id=account.id,
                    report_date=report_date,
                    symbol=symbol,
                    realized_st_profit=cum_realized_st_profit,
                    realized_st_loss=cum_realized_st_loss,
                    realized_lt_profit=cum_realized_lt_profit,
                    realized_lt_loss=cum_realized_lt_loss,
                    realized_total=cum_realized_total,
                    unrealized_st_profit=unrealized_st_profit,
                    unrealized_st_loss=unrealized_st_loss,
                    unrealized_lt_profit=unrealized_lt_profit,
                    unrealized_lt_loss=unrealized_lt_loss,
                    unrealized_total=unrealized_total,
                )
                self.session.add(fifo)
                count += 1

        # Carry forward realized P/L for symbols not in today's FIFO report
        # (positions that were fully closed but had YTD realized P/L)
        for symbol, prev in prev_realized.items():
            if symbol in processed_symbols:
                continue  # Already handled above

            # Only carry forward if there was non-zero realized P/L
            if prev.get('realized_total', 0) == 0:
                continue

            fifo = FifoPnlSummary(
                account_id=account.id,
                report_date=report_date,
                symbol=symbol,
                realized_st_profit=prev.get('realized_st_profit', 0),
                realized_st_loss=prev.get('realized_st_loss', 0),
                realized_lt_profit=prev.get('realized_lt_profit', 0),
                realized_lt_loss=prev.get('realized_lt_loss', 0),
                realized_total=prev.get('realized_total', 0),
                # Unrealized is 0 for closed positions
                unrealized_st_profit=0,
                unrealized_st_loss=0,
                unrealized_lt_profit=0,
                unrealized_lt_loss=0,
                unrealized_total=0,
            )
            self.session.add(fifo)
            count += 1

        return count

    def _import_multi_daily_pnl(
        self, account: Account, acc_data: AccountData, report_date: date
    ) -> int:
        """Import daily P/L breakdown from Change in NAV."""
        change = acc_data.change_in_nav
        if not change:
            return 0

        # Also store IBKR's pre-calculated TWR
        twr = float(acc_data.twr_pct) if acc_data.twr_pct else None

        existing = self.session.query(DailyPnlBreakdown).filter_by(
            account_id=account.id,
            report_date=report_date
        ).first()

        if existing:
            existing.starting_value = float(change.get('starting_value') or 0)
            existing.ending_value = float(change.get('ending_value') or 0)
            existing.mtm_pnl = float(change.get('mark_to_market') or 0)
            existing.dividends = float(change.get('dividends') or 0)
            existing.dividend_accrual_change = float(change.get('change_in_dividend_accruals') or 0)
            existing.withholding_tax = float(change.get('withholding_tax') or 0)
            existing.interest = float(change.get('interest') or 0)
            existing.interest_accrual_change = float(change.get('change_in_interest_accruals') or 0)
            existing.commissions = float(change.get('commissions') or 0)
            existing.other_fees = float(change.get('other_fees') or 0)
            existing.deposits_withdrawals = float(change.get('deposits_and_withdrawals') or 0)
            existing.twr_pct = twr
            return 0
        else:
            breakdown = DailyPnlBreakdown(
                account_id=account.id,
                report_date=report_date,
                starting_value=float(change.get('starting_value') or 0),
                ending_value=float(change.get('ending_value') or 0),
                mtm_pnl=float(change.get('mark_to_market') or 0),
                dividends=float(change.get('dividends') or 0),
                dividend_accrual_change=float(change.get('change_in_dividend_accruals') or 0),
                withholding_tax=float(change.get('withholding_tax') or 0),
                interest=float(change.get('interest') or 0),
                interest_accrual_change=float(change.get('change_in_interest_accruals') or 0),
                commissions=float(change.get('commissions') or 0),
                other_fees=float(change.get('other_fees') or 0),
                deposits_withdrawals=float(change.get('deposits_and_withdrawals') or 0),
                twr_pct=twr,
            )
            self.session.add(breakdown)
            return 1

    # =========================================================================
    # Schema v2: Tax Lots, Daily Snapshots, Dividend Details
    # =========================================================================

    def _import_multi_tax_lots(self, account: Account, acc_data: AccountData) -> int:
        """Import individual tax lots from Long Open Positions Lot rows.

        Tax lots track individual purchase lots with:
        - Open datetime (when lot was purchased)
        - Quantity per lot
        - Cost price and basis
        - Holding period (ST/LT)
        """
        count = 0

        for lot in acc_data.tax_lots:
            symbol = lot.get('symbol')
            open_dt = lot.get('open_datetime')
            qty = lot.get('quantity')

            if not symbol or not open_dt or not qty:
                continue

            # Create unique identifier for lot
            lot_key = f"{symbol}_{open_dt}_{qty}"

            # Check for existing lot with same key
            existing = self.session.query(TaxLot).filter_by(
                account_id=account.id,
                symbol=symbol,
                open_datetime=open_dt,
                quantity=float(qty)
            ).first()

            if existing:
                # Update existing lot
                existing.cost_price = float(lot.get('cost_price') or 0)
                existing.cost_basis = float(lot.get('cost_basis') or 0)
                existing.holding_period = lot.get('holding_period', '')[:2] if lot.get('holding_period') else None
                continue

            tax_lot = TaxLot(
                account_id=account.id,
                symbol=symbol,
                asset_class=self._normalize_asset_class(lot.get('asset_class', 'STK')),
                open_datetime=open_dt,
                quantity=float(qty),
                cost_price=float(lot.get('cost_price') or 0),
                cost_basis=float(lot.get('cost_basis') or 0),
                holding_period=lot.get('holding_period', '')[:2] if lot.get('holding_period') else None,
                status='open',
                remaining_qty=float(qty),
            )
            self.session.add(tax_lot)
            count += 1

        return count

    def _import_daily_position_snapshots(
        self, account: Account, acc_data: AccountData, report_date: date
    ) -> int:
        """Build daily position snapshots with opening/closing state.

        Uses MTM positions which have both prior and current quantities.
        Calculates intraday activity from trades.
        Detects day trades (same-day buy+sell of same symbol).
        """
        from datetime import timedelta
        count = 0

        # Get prior date for opening state lookup
        prior_date = report_date - timedelta(days=1)
        while prior_date.weekday() >= 5:  # Skip weekends
            prior_date -= timedelta(days=1)

        # Build trade activity lookup
        trade_activity = {}
        for trade in acc_data.trades:
            symbol = trade.get('symbol')
            if not symbol:
                continue
            if symbol not in trade_activity:
                trade_activity[symbol] = {'bought_qty': 0, 'sold_qty': 0, 'bought_value': 0, 'sold_value': 0}

            qty = float(trade.get('quantity') or 0)
            price = float(trade.get('trade_price') or 0)
            code = trade.get('code', '')

            if 'O' in code or qty > 0:  # Buy
                trade_activity[symbol]['bought_qty'] += abs(qty)
                trade_activity[symbol]['bought_value'] += abs(qty * price)
            else:  # Sell
                trade_activity[symbol]['sold_qty'] += abs(qty)
                trade_activity[symbol]['sold_value'] += abs(qty * price)

        # Build cost lookup from open positions
        cost_lookup = {}
        for pos in acc_data.open_positions:
            symbol = pos.get('symbol')
            if symbol:
                cost_lookup[symbol] = {
                    'cost_basis': float(pos.get('cost_basis') or 0),
                    'unrealized_pnl': float(pos.get('unrealized_pnl') or 0),
                }

        current_nav = float(acc_data.current_nav or 0)

        for pos in acc_data.mtm_positions:
            symbol = pos.get('symbol')
            if not symbol:
                continue

            # Opening state (from prior period)
            opening_qty = float(pos.get('prior_quantity') or 0)
            opening_price = float(pos.get('prior_price') or 0)
            opening_value = float(pos.get('prior_market_value') or 0)

            # Closing state (current)
            closing_qty = float(pos.get('quantity') or 0)
            closing_price = float(pos.get('price') or 0)
            closing_value = float(pos.get('market_value') or 0)

            # Get cost basis from open positions
            fifo = cost_lookup.get(symbol, {})
            closing_cost_basis = fifo.get('cost_basis') if closing_qty != 0 else None

            # Intraday activity
            activity = trade_activity.get(symbol, {})
            bought_qty = activity.get('bought_qty', 0)
            sold_qty = activity.get('sold_qty', 0)
            bought_value = activity.get('bought_value', 0)
            sold_value = activity.get('sold_value', 0)

            # Day trade detection
            has_day_trade = bought_qty > 0 and sold_qty > 0
            day_trade_pnl = None
            if has_day_trade:
                # Simple P/L estimate: (sell price - buy price) * min(bought, sold)
                day_trade_qty = min(bought_qty, sold_qty)
                avg_buy = bought_value / bought_qty if bought_qty > 0 else 0
                avg_sell = sold_value / sold_qty if sold_qty > 0 else 0
                day_trade_pnl = (avg_sell - avg_buy) * day_trade_qty

            # P/L
            mtm_pnl = float(pos.get('mtm_total') or 0)
            realized_pnl = float(pos.get('mtm_trading') or 0)  # Trading P/L from MTM section

            # Weight
            pct_nav = (closing_value / current_nav * 100) if current_nav > 0 and closing_qty != 0 else None

            # Check for existing snapshot
            existing = self.session.query(DailyPositionSnapshot).filter_by(
                account_id=account.id,
                snapshot_date=report_date,
                symbol=symbol
            ).first()

            if existing:
                existing.opening_qty = opening_qty
                existing.opening_price = opening_price
                existing.opening_value = opening_value
                existing.closing_qty = closing_qty
                existing.closing_price = closing_price
                existing.closing_value = closing_value
                existing.closing_cost_basis = closing_cost_basis
                existing.bought_qty = bought_qty
                existing.sold_qty = sold_qty
                existing.bought_value = bought_value
                existing.sold_value = sold_value
                existing.mtm_pnl = mtm_pnl
                existing.realized_pnl = realized_pnl
                existing.has_day_trade = has_day_trade
                existing.day_trade_pnl = day_trade_pnl
                existing.pct_of_nav = pct_nav
            else:
                snapshot = DailyPositionSnapshot(
                    account_id=account.id,
                    snapshot_date=report_date,
                    symbol=symbol,
                    asset_class=self._normalize_asset_class(pos.get('asset_class', 'STK')),
                    opening_qty=opening_qty,
                    opening_price=opening_price,
                    opening_value=opening_value,
                    closing_qty=closing_qty,
                    closing_price=closing_price,
                    closing_value=closing_value,
                    closing_cost_basis=closing_cost_basis,
                    bought_qty=bought_qty,
                    sold_qty=sold_qty,
                    bought_value=bought_value,
                    sold_value=sold_value,
                    mtm_pnl=mtm_pnl,
                    realized_pnl=realized_pnl,
                    has_day_trade=has_day_trade,
                    day_trade_pnl=day_trade_pnl,
                    pct_of_nav=pct_nav,
                )
                self.session.add(snapshot)
                count += 1

        return count

    def _import_multi_dividend_details(self, account: Account, acc_data: AccountData) -> int:
        """Import detailed dividend accrual data with ex-date, pay-date, rates.

        Schema v2 captures dividend details that were previously thrown away:
        - Ex-date (when shares must be held)
        - Pay-date (when dividend is paid)
        - Record-date
        - Gross rate per share
        - Tax withheld
        """
        count = 0

        for accrual in acc_data.dividend_accruals:
            symbol = accrual.get('symbol')
            ex_date = accrual.get('ex_date')

            if not symbol or not ex_date:
                continue

            # Check for existing
            existing = self.session.query(DividendDetail).filter_by(
                account_id=account.id,
                symbol=symbol,
                ex_date=ex_date
            ).first()

            if existing:
                # Update
                existing.pay_date = accrual.get('pay_date')
                existing.record_date = accrual.get('record_date')
                existing.shares_held = float(accrual.get('quantity') or 0)
                existing.gross_rate = float(accrual.get('gross_rate') or 0)
                existing.gross_amount = float(accrual.get('gross_amount') or 0)
                existing.withholding_tax = float(accrual.get('tax') or 0)
                existing.net_amount = float(accrual.get('net_amount') or 0)
                continue

            detail = DividendDetail(
                account_id=account.id,
                symbol=symbol,
                ex_date=ex_date,
                pay_date=accrual.get('pay_date'),
                record_date=accrual.get('record_date'),
                shares_held=float(accrual.get('quantity') or 0),
                gross_rate=float(accrual.get('gross_rate') or 0),
                gross_amount=float(accrual.get('gross_amount') or 0),
                withholding_tax=float(accrual.get('tax') or 0),
                net_amount=float(accrual.get('net_amount') or 0),
            )
            self.session.add(detail)
            count += 1

        return count
