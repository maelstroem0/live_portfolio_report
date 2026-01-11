"""
Trade repository - Trade queries and analysis.
"""
from datetime import date
from decimal import Decimal
from typing import List, Optional, Dict
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import Trade
from ...core.contracts import TradeData, TradingStats


class TradeRepository:
    """Repository for Trade entity."""

    def __init__(self, session: Session):
        self.session = session

    def get_by_account_date_range(
        self,
        account_id: int,
        start_date: date,
        end_date: date
    ) -> List[Trade]:
        """Get trades for account within date range."""
        return self.session.query(Trade).filter(
            Trade.account_id == account_id,
            Trade.trade_date >= start_date,
            Trade.trade_date <= end_date
        ).order_by(Trade.trade_date, Trade.id).all()

    def get_trades(
        self,
        account_id: int,
        start_date: date,
        end_date: date
    ) -> List[Trade]:
        """Alias for get_by_account_date_range - used by report service."""
        return self.get_by_account_date_range(account_id, start_date, end_date)

    def get_by_symbol(
        self,
        symbol: str,
        account_id: int = None,
        start_date: date = None,
        end_date: date = None
    ) -> List[Trade]:
        """Get trades for a specific symbol."""
        query = self.session.query(Trade).filter(Trade.symbol == symbol)

        if account_id:
            query = query.filter(Trade.account_id == account_id)
        if start_date:
            query = query.filter(Trade.trade_date >= start_date)
        if end_date:
            query = query.filter(Trade.trade_date <= end_date)

        return query.order_by(Trade.trade_date).all()

    def get_by_underlying(
        self,
        underlying: str,
        account_id: int = None,
        start_date: date = None,
        end_date: date = None
    ) -> List[Trade]:
        """Get trades for a specific underlying (includes options on it)."""
        query = self.session.query(Trade).filter(
            (Trade.symbol == underlying) |
            (Trade.underlying_symbol == underlying)
        )

        if account_id:
            query = query.filter(Trade.account_id == account_id)
        if start_date:
            query = query.filter(Trade.trade_date >= start_date)
        if end_date:
            query = query.filter(Trade.trade_date <= end_date)

        return query.order_by(Trade.trade_date).all()

    def get_trade_data(
        self,
        account_id: int,
        start_date: date,
        end_date: date
    ) -> List[TradeData]:
        """Get trades as domain contracts."""
        trades = self.get_by_account_date_range(account_id, start_date, end_date)

        return [
            TradeData(
                trade_id=t.trade_id or str(t.id),
                trade_date=t.trade_date,
                symbol=t.symbol,
                underlying=t.underlying_symbol or t.symbol,
                asset_class=t.asset_class or 'STK',
                side=t.side or ('BUY' if t.quantity > 0 else 'SELL'),
                quantity=Decimal(str(abs(t.quantity))),
                price=Decimal(str(t.price)),
                commission=Decimal(str(t.commission or 0)),
                net_cash=Decimal(str(t.net_cash or 0)),
                realized_pnl=Decimal(str(t.realized_pnl)) if t.realized_pnl else None,
                strike=Decimal(str(t.strike)) if t.strike else None,
                expiry=t.expiry,
                put_call=t.put_call
            )
            for t in trades
        ]

    def calculate_trading_stats(
        self,
        account_id: int,
        start_date: date,
        end_date: date
    ) -> TradingStats:
        """Calculate trading statistics for account."""
        trades = self.get_by_account_date_range(account_id, start_date, end_date)

        # Filter to closing trades with P&L
        closing_trades = [t for t in trades if t.realized_pnl is not None]

        winners = [t for t in closing_trades if t.realized_pnl > 0]
        losers = [t for t in closing_trades if t.realized_pnl < 0]

        total_trades = len(trades)
        winning_trades = len(winners)
        losing_trades = len(losers)

        # Win rate
        win_rate = None
        if closing_trades:
            win_rate = Decimal(str(winning_trades / len(closing_trades)))

        # Average win/loss (as %, not $) - legacy calc, prefer TradeCycleService
        avg_win_pct = None
        if winners:
            avg_win_pct = Decimal(str(sum(float(t.realized_pnl) for t in winners) / len(winners)))

        avg_loss_pct = None
        if losers:
            avg_loss_pct = Decimal(str(sum(float(t.realized_pnl) for t in losers) / len(losers)))

        # Profit factor
        profit_factor = None
        gross_profit = sum(float(t.realized_pnl) for t in winners)
        gross_loss = abs(sum(float(t.realized_pnl) for t in losers))
        if gross_loss > 0:
            profit_factor = Decimal(str(gross_profit / gross_loss))

        # Total P&L and commissions
        total_realized_pnl = Decimal(str(sum(
            float(t.realized_pnl or 0) for t in trades
        )))
        total_commissions = Decimal(str(sum(
            float(t.commission or 0) for t in trades
        )))

        # By asset class
        trades_by_class: Dict[str, int] = {}
        pnl_by_class: Dict[str, Decimal] = {}

        for t in trades:
            asset_class = t.asset_class or 'STK'
            trades_by_class[asset_class] = trades_by_class.get(asset_class, 0) + 1
            pnl_by_class[asset_class] = (
                pnl_by_class.get(asset_class, Decimal('0')) +
                Decimal(str(t.realized_pnl or 0))
            )

        return TradingStats(
            total_trades=total_trades,
            winning_trades=winning_trades,
            losing_trades=losing_trades,
            win_rate=win_rate,
            avg_win_pct=avg_win_pct,
            avg_loss_pct=avg_loss_pct,
            profit_factor=profit_factor,
            total_realized_pnl=total_realized_pnl,
            total_unrealized_pnl=Decimal('0'),  # Calculated separately with positions
            total_commissions=total_commissions,
            turnover_pct=None,  # Calculated separately with NAV data
            trades_by_class=trades_by_class,
            pnl_by_class=pnl_by_class,
            closed_cycles=()  # Not populated here, use TradeCycleService
        )

    def exists(self, trade_id: str) -> bool:
        """Check if trade exists by trade_id."""
        return self.session.query(Trade).filter(
            Trade.trade_id == trade_id
        ).count() > 0

    def insert(self, trade: Trade):
        """Insert a new trade."""
        self.session.add(trade)
