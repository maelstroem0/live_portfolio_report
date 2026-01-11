"""
Position repository - Position queries and snapshots.
"""
from datetime import date
from decimal import Decimal
from typing import List, Optional, Dict
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import Position, Trade
from ...core.contracts import PositionData


class PositionRepository:
    """Repository for Position entity."""

    def __init__(self, session: Session):
        self.session = session

    def get_by_account_date(
        self,
        account_id: int,
        report_date: date
    ) -> List[Position]:
        """Get all positions for account on specific date."""
        return self.session.query(Position).filter(
            Position.account_id == account_id,
            Position.report_date == report_date
        ).all()

    def get_latest_positions(
        self,
        account_id: int,
        as_of_date: date = None
    ) -> List[Position]:
        """Get most recent positions for account.

        If as_of_date is provided, gets latest positions <= that date.
        If no positions found for that date range, falls back to latest available.
        """
        # Find the latest report date
        query = self.session.query(func.max(Position.report_date)).filter(
            Position.account_id == account_id
        )
        if as_of_date:
            query = query.filter(Position.report_date <= as_of_date)

        latest_date = query.scalar()

        # Fallback: if no positions in range, get latest available
        if not latest_date:
            latest_date = self.session.query(func.max(Position.report_date)).filter(
                Position.account_id == account_id
            ).scalar()

        if not latest_date:
            return []

        return self.get_by_account_date(account_id, latest_date)

    def get_position_data(
        self,
        account_id: int,
        report_date: date,
        sector_lookup: Dict[str, str] = None,
        industry_lookup: Dict[str, str] = None,
        holding_days_lookup: Dict[str, int] = None
    ) -> List[PositionData]:
        """
        Get positions as domain contracts with enrichment data.

        Args:
            account_id: Account primary key
            report_date: Position snapshot date
            sector_lookup: Dict mapping symbol -> sector
            industry_lookup: Dict mapping symbol -> industry
            holding_days_lookup: Dict mapping symbol -> holding days
        """
        positions = self.get_by_account_date(account_id, report_date)
        sector_lookup = sector_lookup or {}
        industry_lookup = industry_lookup or {}
        holding_days_lookup = holding_days_lookup or {}

        result = []
        for p in positions:
            # Skip cash positions
            if p.asset_class == 'CASH' or p.symbol in ('USD', 'BASE_SUMMARY'):
                continue

            # Skip closed positions (qty=0) - these shouldn't appear in current holdings
            if abs(float(p.quantity or 0)) < 0.0001:
                continue

            symbol = p.symbol
            underlying = p.underlying_symbol or symbol

            # Get stored values - these are calculated at import time
            unrealized_pnl = float(p.unrealized_pnl or 0)
            cost_basis = float(p.cost_basis or 0)

            # Calculate position P/L % from stored values
            position_pnl_pct = None
            if cost_basis != 0:
                position_pnl_pct = Decimal(str(unrealized_pnl / cost_basis * 100))

            # Get weight - stored as percentage (e.g., 2.0 = 2%)
            # If stored value is 0 or null, it means import didn't have NAV data
            weight_pct = Decimal(str(p.percent_of_nav or 0))

            # Description is full company name from DB
            description = p.description or underlying

            result.append(PositionData(
                symbol=symbol,
                underlying=underlying,
                description=description,
                asset_class=p.asset_class or 'STK',
                quantity=Decimal(str(p.quantity)),
                mark_price=Decimal(str(p.mark_price or 0)),
                position_value=Decimal(str(p.position_value or 0)),
                cost_basis=Decimal(str(cost_basis)) if cost_basis else None,
                weight_pct=weight_pct,
                unrealized_pnl=Decimal(str(unrealized_pnl)),
                position_pnl_pct=position_pnl_pct,
                contribution_pct=None,  # Calculated later in report service
                holding_days=holding_days_lookup.get(symbol),
                sector=sector_lookup.get(underlying, 'Unknown'),
                industry=industry_lookup.get(underlying, 'Unknown'),
                strike=Decimal(str(p.strike)) if p.strike else None,
                expiry=p.expiry,
                put_call=p.put_call,
                multiplier=int(p.multiplier or 1)
            ))

        return result

    def get_latest_date(self, account_id: int = None) -> Optional[date]:
        """Get most recent position date."""
        query = self.session.query(func.max(Position.report_date))
        if account_id:
            query = query.filter(Position.account_id == account_id)
        return query.scalar()

    def calculate_sector_allocation(
        self,
        account_id: int,
        report_date: date,
        sector_lookup: Dict[str, str] = None
    ) -> Dict[str, Decimal]:
        """Calculate sector allocation from positions."""
        positions = self.get_by_account_date(account_id, report_date)
        sector_lookup = sector_lookup or {}

        allocation: Dict[str, Decimal] = {}

        for p in positions:
            if p.asset_class == 'CASH':
                continue

            underlying = p.underlying_symbol or p.symbol
            weight = Decimal(str((p.percent_of_nav or 0) * 100))
            sector = sector_lookup.get(underlying, 'Unknown')

            allocation[sector] = allocation.get(sector, Decimal('0')) + weight

        # Sort by weight descending
        return dict(sorted(allocation.items(), key=lambda x: -x[1]))

    def calculate_asset_allocation(
        self,
        account_id: int,
        report_date: date
    ) -> Dict[str, Decimal]:
        """Calculate asset class allocation from positions."""
        positions = self.get_by_account_date(account_id, report_date)

        allocation: Dict[str, Decimal] = {}

        for p in positions:
            asset_class = p.asset_class or 'STK'
            weight = Decimal(str((p.percent_of_nav or 0) * 100))
            allocation[asset_class] = allocation.get(asset_class, Decimal('0')) + weight

        return dict(sorted(allocation.items(), key=lambda x: -x[1]))

    def delete_by_date(self, account_id: int, report_date: date):
        """Delete all positions for a specific date (for reimport)."""
        self.session.query(Position).filter(
            Position.account_id == account_id,
            Position.report_date == report_date
        ).delete()

    def insert(self, position: Position):
        """Insert a new position."""
        self.session.add(position)


def calculate_holding_days(
    session: Session,
    account_id: int,
    symbol: str,
    end_date: date
) -> Optional[int]:
    """
    Calculate days since position opened.

    For positions opened within our data window: uses first buy trade date.
    For pre-existing positions: uses earliest position snapshot date.
    """
    import re
    from sqlalchemy import func

    def normalize_option_symbol(sym: str) -> str:
        """Normalize option symbol for matching (handle 7 vs 8 digit strike)."""
        match = re.match(r'^([A-Z]+\s*)(\d{6})([CP])(\d+)', sym.strip())
        if match:
            ticker, date_part, opt_type, strike_str = match.groups()
            ticker_clean = ticker.strip().upper()
            strike_int = int(strike_str)
            if len(strike_str) == 8:
                strike_val = strike_int / 1000  # OCC format
            elif len(strike_str) == 7:
                strike_val = strike_int / 100   # IBKR format
            else:
                strike_val = strike_int / 1000
            return f"{ticker_clean}|{date_part}|{opt_type}|{strike_val:.2f}"
        return sym

    # Check earliest position snapshot for this symbol (for pre-existing positions)
    earliest_position_date = session.query(func.min(Position.report_date)).filter(
        Position.account_id == account_id,
        Position.symbol == symbol,
        Position.quantity != 0
    ).scalar()

    # First try exact symbol match
    trades = session.query(Trade).filter(
        Trade.account_id == account_id,
        Trade.symbol == symbol,
        Trade.trade_date <= end_date
    ).order_by(Trade.trade_date, Trade.id).all()

    # If no trades and looks like option, try fuzzy matching
    if not trades and any(c in symbol for c in 'CP') and any(c.isdigit() for c in symbol):
        normalized = normalize_option_symbol(symbol)
        all_trades = session.query(Trade).filter(
            Trade.account_id == account_id,
            Trade.trade_date <= end_date
        ).order_by(Trade.trade_date, Trade.id).all()
        trades = [t for t in all_trades if normalize_option_symbol(t.symbol) == normalized]

    # Check if position existed before any trades (pre-existing position)
    first_trade_date = min((t.trade_date for t in trades), default=None) if trades else None
    is_pre_existing = (
        earliest_position_date and
        (not first_trade_date or earliest_position_date < first_trade_date)
    )

    if not trades:
        # No trades - use earliest position snapshot if available
        if earliest_position_date:
            return (end_date - earliest_position_date).days
        return None

    # Walk through trades to find when position first opened
    # For pre-existing positions, we already know open_date from earliest snapshot
    if is_pre_existing:
        # Position existed before our trade data - use earliest snapshot date
        return (end_date - earliest_position_date).days

    # For positions opened via trades in our data window
    cumulative_qty = 0.0
    open_date = None

    for trade in trades:
        qty = float(trade.quantity or 0)
        # Buys are positive, sells are negative
        if trade.side == 'SELL':
            qty = -abs(qty)
        else:
            qty = abs(qty)

        prev_qty = cumulative_qty
        cumulative_qty += qty

        # Position went from 0 to non-0 -> opened
        if prev_qty == 0 and cumulative_qty != 0:
            open_date = trade.trade_date
        # Position went from non-0 to 0 -> closed
        elif prev_qty != 0 and cumulative_qty == 0:
            open_date = None

    if open_date is None:
        return None

    return (end_date - open_date).days
