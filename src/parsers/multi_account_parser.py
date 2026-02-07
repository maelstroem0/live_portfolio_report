"""
Multi-Account Custom Activity Statement Parser.

Parses IBKR custom activity statement with multiple accounts bundled.
Format: Account-by-Account Bundle CSV with sections per account.

Key sections parsed:
- Account Summary: TWR per account (pre-calculated by IBKR)
- Net Asset Value: Prior/Current totals
- Change in NAV: Complete P/L breakdown
- Positions and MTM P/L: Prior + Current positions (enables closed detection)
- Long Open Positions: FIFO cost basis per lot
- Realized & Unrealized Summary: FIFO P/L totals
- Trades: Trade-level FIFO P/L
- Dividends: Dividend income detail
- Deposits & Withdrawals: Cash flows
"""
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional, Any
import csv
import io
import logging
import re

logger = logging.getLogger(__name__)


@dataclass
class AccountData:
    """Parsed data for a single account."""
    account_id: str
    account_alias: str
    name: str

    # From Account Summary
    twr_pct: Optional[Decimal] = None
    prior_nav: Optional[Decimal] = None
    current_nav: Optional[Decimal] = None

    # From Net Asset Value
    nav: Dict[str, Any] = field(default_factory=dict)

    # From Change in NAV
    change_in_nav: Dict[str, Decimal] = field(default_factory=dict)

    # From Positions and MTM P/L (has prior + current)
    mtm_positions: List[Dict] = field(default_factory=list)

    # From Long Open Positions (FIFO cost basis)
    open_positions: List[Dict] = field(default_factory=list)

    # Schema v2: Individual tax lots from Long Open Positions
    tax_lots: List[Dict] = field(default_factory=list)

    # From Realized & Unrealized Summary
    fifo_summary: List[Dict] = field(default_factory=list)

    # From Trades
    trades: List[Dict] = field(default_factory=list)

    # Schema v2: Order-level aggregation from Trades
    orders: List[Dict] = field(default_factory=list)

    # Schema v2: Closed lot info from Trades (FIFO matching)
    closed_lots: List[Dict] = field(default_factory=list)

    # From Dividends
    dividends: List[Dict] = field(default_factory=list)

    # Schema v2: Detailed dividend accruals
    dividend_accruals: List[Dict] = field(default_factory=list)

    # From Deposits & Withdrawals
    deposits_withdrawals: List[Dict] = field(default_factory=list)

    # From Interest
    interest: List[Dict] = field(default_factory=list)

    # From MTM P&L On Previous Period (daily price breakdown)
    daily_mtm: List[Dict] = field(default_factory=list)

    # Schema v2: Financial instrument info (conid, security ID)
    instrument_info: Dict[str, Dict] = field(default_factory=dict)


@dataclass
class MultiAccountReport:
    """Parsed multi-account report."""
    period_start: date
    period_end: date
    generated_at: datetime
    accounts: Dict[str, AccountData] = field(default_factory=dict)

    # Combined totals from Account Summary
    total_prior_nav: Optional[Decimal] = None
    total_current_nav: Optional[Decimal] = None


class MultiAccountParser:
    """Parse multi-account custom activity statement."""

    def __init__(self, file_path: str):
        self.file_path = file_path
        self.raw_lines: List[str] = []
        self.report: Optional[MultiAccountReport] = None

    def parse(self) -> MultiAccountReport:
        """Parse the file and return structured data."""
        with open(self.file_path, 'r', encoding='utf-8-sig') as f:
            self.raw_lines = f.readlines()

        # Parse header info
        period_start, period_end, generated_at = self._parse_header()
        self.report = MultiAccountReport(
            period_start=period_start,
            period_end=period_end,
            generated_at=generated_at
        )

        # Parse Account Summary (at top, applies to all accounts)
        self._parse_account_summary()

        # Split into account sections
        account_sections = self._split_by_account()

        # Parse each account
        for account_id, lines in account_sections.items():
            account_data = self._parse_account_section(account_id, lines)
            self.report.accounts[account_id] = account_data

        return self.report

    def _to_decimal(self, value: str) -> Optional[Decimal]:
        """Convert string to Decimal, handling various formats."""
        if not value or value in ('--', '-', ''):
            return None
        try:
            # Remove commas and whitespace
            clean = value.replace(',', '').replace(' ', '').strip()
            # Handle percentage
            if clean.endswith('%'):
                clean = clean[:-1]
                return Decimal(clean) / 100
            return Decimal(clean)
        except (InvalidOperation, ValueError):
            return None

    def _parse_csv_line(self, line: str) -> List[str]:
        """Parse CSV line handling quoted fields."""
        reader = csv.reader(io.StringIO(line))
        try:
            return next(reader)
        except StopIteration:
            return []

    def _parse_header(self) -> tuple:
        """Parse report header for period and generation time."""
        period_start = date.today()
        period_end = date.today()
        generated_at = datetime.now()

        for line in self.raw_lines[:20]:
            if 'Statement,Data,Period,' in line:
                parts = self._parse_csv_line(line)
                if len(parts) >= 4:
                    period_str = parts[3]
                    # Try range format: "January 1, 2026 - January 9, 2026"
                    match = re.search(r'(\w+ \d+, \d+) - (\w+ \d+, \d+)', period_str)
                    if match:
                        try:
                            period_start = datetime.strptime(match.group(1), '%B %d, %Y').date()
                            period_end = datetime.strptime(match.group(2), '%B %d, %Y').date()
                        except ValueError:
                            pass
                    else:
                        # Try single-day format: "January 2, 2026"
                        single_match = re.search(r'(\w+ \d+, \d+)', period_str)
                        if single_match:
                            try:
                                single_date = datetime.strptime(single_match.group(1), '%B %d, %Y').date()
                                period_start = single_date
                                period_end = single_date
                            except ValueError:
                                pass
            elif 'Statement,Data,WhenGenerated,' in line:
                parts = self._parse_csv_line(line)
                if len(parts) >= 4:
                    try:
                        generated_at = datetime.strptime(parts[3], '%Y-%m-%d, %H:%M:%S EST')
                    except ValueError:
                        pass

        return period_start, period_end, generated_at

    def _parse_account_summary(self):
        """Parse Account Summary section at top of file."""
        for line in self.raw_lines:
            if line.startswith('Account Summary,Data,'):
                parts = self._parse_csv_line(line)
                if len(parts) >= 9 and parts[2] != 'Total':
                    # USD,UYYYYYYYY,Strategy B,Account Holder,XXXXX.XX,XXXXX.XX,X.XX%
                    account_id = parts[3]
                    alias = parts[4]
                    name = parts[5]
                    prior_nav = self._to_decimal(parts[6])
                    current_nav = self._to_decimal(parts[7])
                    twr_str = parts[8] if len(parts) > 8 else None

                    # Parse TWR (already as percentage like "8.43%")
                    twr_pct = None
                    if twr_str:
                        twr_pct = self._to_decimal(twr_str)

                    # Create or update account
                    if account_id not in self.report.accounts:
                        self.report.accounts[account_id] = AccountData(
                            account_id=account_id,
                            account_alias=alias,
                            name=name
                        )
                    self.report.accounts[account_id].twr_pct = twr_pct
                    self.report.accounts[account_id].prior_nav = prior_nav
                    self.report.accounts[account_id].current_nav = current_nav

                elif parts[2] == 'Total' and len(parts) >= 8:
                    self.report.total_prior_nav = self._to_decimal(parts[6])
                    self.report.total_current_nav = self._to_decimal(parts[7])

    def _split_by_account(self) -> Dict[str, List[str]]:
        """Split file into sections by account."""
        sections = {}
        current_account = None
        current_lines = []

        for i, line in enumerate(self.raw_lines):
            if 'Account Information,Data,Account,' in line:
                # Save previous account's lines
                if current_account and current_lines:
                    sections[current_account] = current_lines

                # Start new account
                parts = self._parse_csv_line(line)
                current_account = parts[3] if len(parts) > 3 else None
                current_lines = []

            if current_account:
                current_lines.append(line)

        # Save last account
        if current_account and current_lines:
            sections[current_account] = current_lines

        return sections

    def _parse_account_section(self, account_id: str, lines: List[str]) -> AccountData:
        """Parse all sections for a single account."""
        # Get or create account data
        if account_id in self.report.accounts:
            account = self.report.accounts[account_id]
        else:
            account = AccountData(account_id=account_id, account_alias='', name='')

        # Parse each section
        self._parse_account_info(account, lines)
        self._parse_nav_section(account, lines)
        self._parse_change_in_nav(account, lines)
        self._parse_mtm_positions(account, lines)
        self._parse_open_positions(account, lines)
        self._parse_fifo_summary(account, lines)
        self._parse_trades(account, lines)
        self._parse_dividends(account, lines)
        self._parse_deposits_withdrawals(account, lines)
        self._parse_interest(account, lines)
        self._parse_daily_mtm(account, lines)
        # Schema v2: New parsing methods
        self._parse_dividend_accruals(account, lines)
        self._parse_instrument_info(account, lines)

        return account

    def _parse_account_info(self, account: AccountData, lines: List[str]):
        """Parse Account Information section.

        Note: Account alias already set from Account Summary (more reliable).
        Only update name if not already set.
        """
        for line in lines:
            if 'Account Information,Data,Account Alias,' in line:
                # Only set if not already populated from Account Summary
                if not account.account_alias:
                    parts = self._parse_csv_line(line)
                    if len(parts) >= 4:
                        account.account_alias = parts[3]
            elif 'Account Information,Data,Name,' in line:
                parts = self._parse_csv_line(line)
                if len(parts) >= 4:
                    account.name = parts[3]

    def _parse_nav_section(self, account: AccountData, lines: List[str]):
        """Parse Net Asset Value section."""
        for line in lines:
            if line.startswith('Net Asset Value,Data,'):
                parts = self._parse_csv_line(line)
                if len(parts) >= 7:
                    category = parts[2].strip()
                    if category == 'Total':
                        account.nav = {
                            'prior_total': self._to_decimal(parts[3]),
                            'current_long': self._to_decimal(parts[4]),
                            'current_short': self._to_decimal(parts[5]),
                            'current_total': self._to_decimal(parts[6]),
                            'change': self._to_decimal(parts[7]) if len(parts) > 7 else None
                        }
                    else:
                        key = category.lower().replace(' ', '_')
                        account.nav[f'prior_{key}'] = self._to_decimal(parts[3])
                        account.nav[f'current_{key}'] = self._to_decimal(parts[6]) if len(parts) > 6 else None

            # Also capture TWR from this section if not from summary
            if 'Net Asset Value,Data,' in line and '%' in line:
                parts = self._parse_csv_line(line)
                if len(parts) >= 3 and '%' in parts[2]:
                    twr = self._to_decimal(parts[2])
                    if twr and not account.twr_pct:
                        account.twr_pct = twr

    def _parse_change_in_nav(self, account: AccountData, lines: List[str]):
        """Parse Change in NAV section."""
        for line in lines:
            if line.startswith('Change in NAV,Data,'):
                parts = self._parse_csv_line(line)
                if len(parts) >= 4:
                    field_name = parts[2].lower().replace(' ', '_').replace('-', '_')
                    field_name = field_name.replace('&', 'and')  # deposits_&_withdrawals
                    value = self._to_decimal(parts[3])
                    if value is not None:
                        account.change_in_nav[field_name] = value

    def _parse_mtm_positions(self, account: AccountData, lines: List[str]):
        """Parse Positions and Mark-to-Market P/L section."""
        in_section = False
        header = []

        for line in lines:
            if 'Positions and Mark-to-Market Profit and Loss,Header,' in line:
                in_section = True
                parts = self._parse_csv_line(line)
                header = [p.lower().replace(' ', '_') for p in parts[2:]]
                continue

            if in_section:
                if not line.startswith('Positions and Mark-to-Market'):
                    in_section = False
                    continue

                parts = self._parse_csv_line(line)
                if len(parts) < 5 or parts[1] != 'Data':
                    continue

                # Only process Summary rows (not Details or Total)
                discriminator = parts[2]
                if discriminator != 'Summary':
                    continue

                data = dict(zip(header, parts[2:]))

                # For options, IBKR uses underlying as symbol, full name in description
                # e.g. Symbol=EWG, Description="EWG 17APR26 43 C"
                asset_class = data.get('asset_class', '')
                symbol = data.get('symbol', '')
                description = data.get('description', '')

                # Use description as symbol for options (has full strike/expiry info)
                if 'OPTION' in asset_class.upper() and description:
                    symbol = description

                # Extract key fields
                position = {
                    'asset_class': asset_class,
                    'symbol': symbol,
                    'description': description,
                    'underlying': data.get('symbol', ''),  # Original underlying
                    'prior_quantity': self._to_decimal(data.get('prior_quantity', '')),
                    'quantity': self._to_decimal(data.get('quantity', '')),
                    'prior_price': self._to_decimal(data.get('prior_price', '')),
                    'price': self._to_decimal(data.get('price', '')),
                    'prior_market_value': self._to_decimal(data.get('prior_market_value', '')),
                    'market_value': self._to_decimal(data.get('market_value', '')),
                    'mtm_position': self._to_decimal(data.get('position', '')),
                    'mtm_trading': self._to_decimal(data.get('trading', '')),
                    'mtm_comm': self._to_decimal(data.get('comm.', '')),
                    'mtm_total': self._to_decimal(data.get('total', '')),
                }

                if position['symbol']:
                    account.mtm_positions.append(position)

    def _parse_open_positions(self, account: AccountData, lines: List[str]):
        """Parse Long Open Positions section (FIFO cost basis + individual lots)."""
        in_section = False
        header = []
        current_symbol = None  # Track symbol for Lot rows

        for line in lines:
            if 'Long Open Positions,Header,' in line:
                in_section = True
                parts = self._parse_csv_line(line)
                header = [p.lower().replace(' ', '_').replace('%_', 'pct_') for p in parts[2:]]
                continue

            if in_section:
                if not line.startswith('Long Open Positions,'):
                    in_section = False
                    continue

                parts = self._parse_csv_line(line)
                if len(parts) < 5:
                    continue

                discriminator = parts[2] if len(parts) > 2 else ''

                if discriminator == 'Summary':
                    # Summary row - aggregate position
                    data = dict(zip(header, parts[2:]))
                    current_symbol = data.get('symbol', '')

                    position = {
                        'asset_class': data.get('asset_category', ''),
                        'symbol': current_symbol,
                        'quantity': self._to_decimal(data.get('quantity', '')),
                        'multiplier': self._to_decimal(data.get('mult', '')),
                        'cost_price': self._to_decimal(data.get('cost_price', '')),
                        'cost_basis': self._to_decimal(data.get('cost_basis', '')),
                        'close_price': self._to_decimal(data.get('close_price', '')),
                        'value': self._to_decimal(data.get('value', '')),
                        'unrealized_pnl': self._to_decimal(data.get('unrealized_p/l', '')),
                        'pct_of_nav': self._to_decimal(data.get('pct_of_nav', '')),
                    }

                    if position['symbol']:
                        account.open_positions.append(position)

                elif discriminator == 'Lot':
                    # Schema v2: Individual tax lot row
                    # Format: Lot,AssetCat,Currency,Symbol,Open,Qty,Mult,CostPrice,CostBasis,ClosePrice,Value,UnrealPnL,PctNav,Code
                    data = dict(zip(header, parts[2:]))
                    symbol = data.get('symbol', '') or current_symbol

                    # Parse open datetime
                    open_datetime = None
                    open_str = data.get('open', '')
                    if open_str:
                        try:
                            open_datetime = datetime.strptime(open_str, '%Y-%m-%d, %H:%M:%S')
                        except ValueError:
                            pass

                    lot = {
                        'asset_class': data.get('asset_category', ''),
                        'symbol': symbol,
                        'open_datetime': open_datetime,
                        'quantity': self._to_decimal(data.get('quantity', '')),
                        'multiplier': self._to_decimal(data.get('mult', '')),
                        'cost_price': self._to_decimal(data.get('cost_price', '')),
                        'cost_basis': self._to_decimal(data.get('cost_basis', '')),
                        'close_price': self._to_decimal(data.get('close_price', '')),
                        'value': self._to_decimal(data.get('value', '')),
                        'unrealized_pnl': self._to_decimal(data.get('unrealized_p/l', '')),
                        'pct_of_nav': self._to_decimal(data.get('pct_of_nav', '')),
                        'holding_period': data.get('code', ''),  # ST or LT
                    }

                    if lot['symbol']:
                        account.tax_lots.append(lot)

    def _parse_fifo_summary(self, account: AccountData, lines: List[str]):
        """Parse Realized & Unrealized Performance Summary."""
        in_section = False
        header = []

        for line in lines:
            if 'Realized & Unrealized Performance Summary,Header,' in line:
                in_section = True
                parts = self._parse_csv_line(line)
                header = [p.lower().replace(' ', '_').replace('/', '_') for p in parts[2:]]
                continue

            if in_section:
                if not line.startswith('Realized & Unrealized'):
                    in_section = False
                    continue

                parts = self._parse_csv_line(line)
                if len(parts) < 5 or parts[1] != 'Data':
                    continue

                data = dict(zip(header, parts[2:]))

                # Skip total rows for now
                category = data.get('asset_category', '')
                symbol = data.get('symbol', '')
                if category in ('Total', 'Total (All Assets)') or not symbol:
                    continue

                summary = {
                    'asset_class': category,
                    'symbol': symbol,
                    'cost_adj': self._to_decimal(data.get('cost_adj.', '')),
                    'realized_st_profit': self._to_decimal(data.get('realized_s_t_profit', '')),
                    'realized_st_loss': self._to_decimal(data.get('realized_s_t_loss', '')),
                    'realized_lt_profit': self._to_decimal(data.get('realized_l_t_profit', '')),
                    'realized_lt_loss': self._to_decimal(data.get('realized_l_t_loss', '')),
                    'realized_total': self._to_decimal(data.get('realized_total', '')),
                    'unrealized_st_profit': self._to_decimal(data.get('unrealized_s_t_profit', '')),
                    'unrealized_st_loss': self._to_decimal(data.get('unrealized_s_t_loss', '')),
                    'unrealized_lt_profit': self._to_decimal(data.get('unrealized_l_t_profit', '')),
                    'unrealized_lt_loss': self._to_decimal(data.get('unrealized_l_t_loss', '')),
                    'unrealized_total': self._to_decimal(data.get('unrealized_total', '')),
                    'total': self._to_decimal(data.get('total', '')),
                }

                account.fifo_summary.append(summary)

    def _parse_trades(self, account: AccountData, lines: List[str]):
        """Parse Trades section (Trade, Order, ClosedLot rows)."""
        in_section = False
        header = []

        for line in lines:
            if 'Trades,Header,' in line:
                in_section = True
                parts = self._parse_csv_line(line)
                header = [p.lower().replace(' ', '_').replace('.', '').replace('/', '_') for p in parts[2:]]
                continue

            if in_section:
                if not line.startswith('Trades,'):
                    in_section = False
                    continue

                parts = self._parse_csv_line(line)
                if len(parts) < 5 or parts[1] != 'Data':
                    continue

                discriminator = parts[2]
                data = dict(zip(header, parts[2:]))

                if discriminator == 'Trade':
                    # Individual trade execution
                    trade_date = None
                    execution_time = None
                    datetime_str = data.get('date_time', '')
                    if datetime_str:
                        try:
                            dt = datetime.strptime(datetime_str, '%Y-%m-%d, %H:%M:%S')
                            trade_date = dt.date()
                            execution_time = dt.time()  # Schema v2: capture time
                        except ValueError:
                            pass

                    trade = {
                        'asset_class': data.get('asset_category', ''),
                        'symbol': data.get('symbol', ''),
                        'trade_date': trade_date,
                        'execution_time': execution_time,  # Schema v2
                        'trade_datetime': datetime.strptime(datetime_str, '%Y-%m-%d, %H:%M:%S') if datetime_str else None,
                        'exchange': data.get('exchange', ''),
                        'quantity': self._to_decimal(data.get('quantity', '')),
                        'trade_price': self._to_decimal(data.get('t_price', '')),
                        'close_price': self._to_decimal(data.get('c_price', '')),
                        'proceeds': self._to_decimal(data.get('proceeds', '')),
                        'commission': self._to_decimal(data.get('comm_fee', '')),
                        'basis': self._to_decimal(data.get('basis', '')),
                        'realized_pnl': self._to_decimal(data.get('realized_p_l', '')),
                        'mtm_pnl': self._to_decimal(data.get('mtm_p_l', '')),
                        'code': data.get('code', ''),
                    }

                    if trade['symbol']:
                        account.trades.append(trade)

                elif discriminator == 'Order':
                    # Schema v2: Order-level aggregation
                    order_datetime = None
                    datetime_str = data.get('date_time', '')
                    if datetime_str:
                        try:
                            order_datetime = datetime.strptime(datetime_str, '%Y-%m-%d, %H:%M:%S')
                        except ValueError:
                            pass

                    order = {
                        'asset_class': data.get('asset_category', ''),
                        'symbol': data.get('symbol', ''),
                        'order_datetime': order_datetime,
                        'exchange': data.get('exchange', ''),
                        'quantity': self._to_decimal(data.get('quantity', '')),
                        'trade_price': self._to_decimal(data.get('t_price', '')),
                        'close_price': self._to_decimal(data.get('c_price', '')),
                        'proceeds': self._to_decimal(data.get('proceeds', '')),
                        'commission': self._to_decimal(data.get('comm_fee', '')),
                        'basis': self._to_decimal(data.get('basis', '')),
                        'realized_pnl': self._to_decimal(data.get('realized_p_l', '')),
                        'mtm_pnl': self._to_decimal(data.get('mtm_p_l', '')),
                        'code': data.get('code', ''),
                    }

                    if order['symbol']:
                        account.orders.append(order)

                elif discriminator == 'ClosedLot':
                    # Schema v2: FIFO lot matching info
                    close_date = None
                    date_str = data.get('date_time', '') or data.get('symbol', '')  # Sometimes in wrong field
                    # ClosedLot format differs - date in field 6, qty in field 8
                    # ClosedLot,Stocks,USD,MSFT,2026-01-06,,QTY,COST_PRICE,,,,COST_BASIS,REALIZED_PNL,,ST
                    # Use raw parts instead of data dict
                    if len(parts) >= 15:
                        try:
                            close_date = datetime.strptime(parts[6], '%Y-%m-%d').date()
                        except ValueError:
                            pass

                        closed_lot = {
                            'asset_class': parts[3],
                            'symbol': parts[5],
                            'close_date': close_date,
                            'quantity': self._to_decimal(parts[8]) if len(parts) > 8 else None,
                            'avg_cost': self._to_decimal(parts[9]) if len(parts) > 9 else None,
                            'cost_basis': self._to_decimal(parts[13]) if len(parts) > 13 else None,
                            'realized_pnl': self._to_decimal(parts[14]) if len(parts) > 14 else None,
                            'holding_period': parts[16] if len(parts) > 16 else None,
                        }

                        if closed_lot['symbol']:
                            account.closed_lots.append(closed_lot)

    def _parse_dividends(self, account: AccountData, lines: List[str]):
        """Parse Dividends section."""
        for line in lines:
            if line.startswith('Dividends,Data,') and 'Total' not in line:
                parts = self._parse_csv_line(line)
                if len(parts) >= 5:
                    # Parse date
                    div_date = None
                    try:
                        div_date = datetime.strptime(parts[3], '%Y-%m-%d').date()
                    except ValueError:
                        pass

                    dividend = {
                        'currency': parts[2],
                        'date': div_date,
                        'description': parts[4],
                        'amount': self._to_decimal(parts[5]) if len(parts) > 5 else None
                    }

                    # Extract symbol from description
                    match = re.match(r'^(\w+)\(', parts[4])
                    if match:
                        dividend['symbol'] = match.group(1)

                    if dividend['amount']:
                        account.dividends.append(dividend)

    def _parse_deposits_withdrawals(self, account: AccountData, lines: List[str]):
        """Parse Deposits & Withdrawals section."""
        for line in lines:
            if line.startswith('Deposits & Withdrawals,Data,') and 'Total' not in line:
                parts = self._parse_csv_line(line)
                if len(parts) >= 5:
                    # Parse date
                    settle_date = None
                    try:
                        settle_date = datetime.strptime(parts[3], '%Y-%m-%d').date()
                    except ValueError:
                        pass

                    dw = {
                        'currency': parts[2],
                        'settle_date': settle_date,
                        'description': parts[4],
                        'amount': self._to_decimal(parts[5]) if len(parts) > 5 else None
                    }

                    if dw['amount']:
                        account.deposits_withdrawals.append(dw)

    def _parse_interest(self, account: AccountData, lines: List[str]):
        """Parse Interest section."""
        for line in lines:
            if line.startswith('Interest,Data,') and 'Total' not in line:
                parts = self._parse_csv_line(line)
                if len(parts) >= 5:
                    # Parse date
                    int_date = None
                    try:
                        int_date = datetime.strptime(parts[3], '%Y-%m-%d').date()
                    except ValueError:
                        pass

                    interest = {
                        'currency': parts[2],
                        'date': int_date,
                        'description': parts[4],
                        'amount': self._to_decimal(parts[5]) if len(parts) > 5 else None
                    }

                    if interest['amount']:
                        account.interest.append(interest)

    def _parse_daily_mtm(self, account: AccountData, lines: List[str]):
        """Parse MTM P&L On Previous Period's Positions (daily breakdown)."""
        in_section = False

        for line in lines:
            if "MTM P&L On Previous  Period's Positions,Header," in line:
                in_section = True
                continue

            if in_section:
                if not line.startswith("MTM P&L On Previous"):
                    in_section = False
                    continue

                parts = self._parse_csv_line(line)
                if len(parts) < 8 or parts[1] != 'Data':
                    continue

                # Skip totals
                if parts[2] in ('Total', 'Total (All Assets)'):
                    continue

                # Parse date (can be empty for period total)
                mtm_date = None
                date_str = parts[6]
                if date_str:
                    try:
                        mtm_date = datetime.strptime(date_str, '%Y-%m-%d').date()
                    except ValueError:
                        pass

                daily = {
                    'asset_class': parts[2],
                    'symbol': parts[4],
                    'description': parts[5],
                    'date': mtm_date,
                    'price': self._to_decimal(parts[7]),
                    'mtm_pnl': self._to_decimal(parts[8]) if len(parts) > 8 else None
                }

                if daily['symbol']:
                    account.daily_mtm.append(daily)

    def _parse_dividend_accruals(self, account: AccountData, lines: List[str]):
        """Parse Change in Dividend Accruals section (Schema v2)."""
        in_section = False

        for line in lines:
            if 'Change in Dividend Accruals,Header,' in line:
                in_section = True
                continue

            if in_section:
                if not line.startswith('Change in Dividend Accruals,'):
                    in_section = False
                    continue

                parts = self._parse_csv_line(line)
                if len(parts) < 5 or parts[1] != 'Data':
                    continue

                # Skip totals and starting/ending balance rows
                category = parts[2]
                if category in ('Total', 'Starting Dividend Accruals in USD', 'Ending Dividend Accruals in USD'):
                    continue

                # Format: Data,Stocks,USD,GOOG,2026-01-05,2025-12-29,2026-01-05,QTY,TAX,FEE,RATE,GROSS,NET,Re
                if len(parts) >= 14:
                    # Parse dates
                    pay_date = None
                    ex_date = None
                    record_date = None
                    try:
                        if parts[5]:
                            pay_date = datetime.strptime(parts[5], '%Y-%m-%d').date()
                        if parts[6]:
                            ex_date = datetime.strptime(parts[6], '%Y-%m-%d').date()
                        if parts[7]:
                            record_date = datetime.strptime(parts[7], '%Y-%m-%d').date()
                    except ValueError:
                        pass

                    accrual = {
                        'asset_class': parts[2],
                        'symbol': parts[4],
                        'pay_date': pay_date,
                        'ex_date': ex_date,
                        'record_date': record_date,
                        'quantity': self._to_decimal(parts[8]) if len(parts) > 8 else None,
                        'tax': self._to_decimal(parts[9]) if len(parts) > 9 else None,
                        'fee': self._to_decimal(parts[10]) if len(parts) > 10 else None,
                        'gross_rate': self._to_decimal(parts[11]) if len(parts) > 11 else None,
                        'gross_amount': self._to_decimal(parts[12]) if len(parts) > 12 else None,
                        'net_amount': self._to_decimal(parts[13]) if len(parts) > 13 else None,
                        'code': parts[14] if len(parts) > 14 else None,  # Re = reversal
                    }

                    if accrual['symbol']:
                        account.dividend_accruals.append(accrual)

    def _parse_instrument_info(self, account: AccountData, lines: List[str]):
        """Parse Financial Instrument Information section (Schema v2) for Conid."""
        in_section = False
        header = []

        for line in lines:
            if 'Financial Instrument Information,Header,' in line:
                in_section = True
                parts = self._parse_csv_line(line)
                header = [p.lower().replace(' ', '_') for p in parts[2:]]
                continue

            if in_section:
                if not line.startswith('Financial Instrument Information,'):
                    in_section = False
                    continue

                parts = self._parse_csv_line(line)
                if len(parts) < 5 or parts[1] != 'Data':
                    continue

                data = dict(zip(header, parts[2:]))
                symbol = data.get('symbol', '')

                if symbol:
                    info = {
                        'asset_class': data.get('asset_category', ''),
                        'description': data.get('description', ''),
                        'conid': data.get('conid', ''),
                        'security_id': data.get('security_id', ''),
                        'underlying': data.get('underlying', ''),
                        'exchange': data.get('listing_exch', ''),
                        'multiplier': self._to_decimal(data.get('multiplier', '')) or 1,
                        'expiry': None,
                        'option_type': data.get('type', ''),
                        'strike': self._to_decimal(data.get('strike', '')),
                    }

                    # Parse expiry
                    expiry_str = data.get('expiry', '')
                    if expiry_str:
                        try:
                            info['expiry'] = datetime.strptime(expiry_str, '%Y-%m-%d').date()
                        except ValueError:
                            pass

                    account.instrument_info[symbol] = info


def load_multi_account_report(file_path: str) -> MultiAccountReport:
    """Load and parse multi-account custom statement."""
    parser = MultiAccountParser(file_path)
    return parser.parse()
