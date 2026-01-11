"""
Trade cycle tracking service.

Uses the trade_cycles table and trade_type column for accurate win/loss stats.
Cycles must be rebuilt via TradeCycleService.rebuild_all_cycles() after data import.
"""
from datetime import date
from decimal import Decimal
from typing import List, Dict, Optional
import logging

from sqlalchemy.orm import Session
from sqlalchemy import func

from ..core.contracts import ClosedTradeCycle, TradingStats
from ..data.models import Trade, TradeCycle

logger = logging.getLogger(__name__)


class TradeCycleService:
    """
    Trade cycle service using database-backed cycle tracking.

    Win/loss stats are based on closed cycles in trade_cycles table.
    Total realized P/L includes all sells (closes + trims + DRIP).
    """

    def __init__(self, session: Session):
        self.session = session

    def calculate_trading_stats(
        self,
        account_id: int,
        start_date: date,
        end_date: date
    ) -> TradingStats:
        """
        Calculate trading stats from trade_cycles table and trade_type column.

        Win/loss: From closed cycles only
        Total realized: From ALL sell trades (closes + trims + DRIP)
        """
        # Get trades in period
        trades = self.session.query(Trade).filter(
            Trade.account_id == account_id,
            Trade.trade_date >= start_date,
            Trade.trade_date <= end_date
        ).all()

        total_trades = len(trades)

        # Get closed cycles that closed in this period
        closed_cycles = self.session.query(TradeCycle).filter(
            TradeCycle.account_id == account_id,
            TradeCycle.status == 'closed',
            TradeCycle.close_date >= start_date,
            TradeCycle.close_date <= end_date
        ).all()

        # Count trades by type
        opening_trades = sum(1 for t in trades if t.trade_type == 'open')
        add_trades = sum(1 for t in trades if t.trade_type == 'add')
        closing_trades = sum(1 for t in trades if t.trade_type == 'close')
        trim_trades = sum(1 for t in trades if t.trade_type == 'trim')
        fractional_trades = sum(1 for t in trades if t.trade_type in ('drip_buy', 'drip_sell', 'drip_liquidation'))

        # P/L from trade_type
        close_pnl = Decimal('0')
        trim_pnl = Decimal('0')
        drip_pnl = Decimal('0')

        for t in trades:
            if t.side != 'SELL':
                continue
            pnl = Decimal(str(t.realized_pnl or 0))
            if t.trade_type == 'close':
                close_pnl += pnl
            elif t.trade_type == 'trim':
                trim_pnl += pnl
            elif t.trade_type in ('drip_sell', 'drip_liquidation'):
                drip_pnl += pnl

        total_realized = close_pnl + trim_pnl + drip_pnl

        # Win/loss from closed cycles
        winners = [c for c in closed_cycles if c.is_winner == 1]
        losers = [c for c in closed_cycles if c.is_winner == 0]

        winning_trades = len(winners)
        losing_trades = len(losers)

        # Win rate
        win_rate = None
        if closed_cycles:
            win_rate = Decimal(str(winning_trades / len(closed_cycles)))

        # Avg win/loss %
        avg_win_pct = None
        if winners:
            avg_win_pct = sum(Decimal(str(c.realized_pnl_pct or 0)) for c in winners) / len(winners)

        avg_loss_pct = None
        if losers:
            avg_loss_pct = sum(Decimal(str(c.realized_pnl_pct or 0)) for c in losers) / len(losers)

        # Profit factor
        profit_factor = None
        gross_profit = sum(float(c.realized_pnl or 0) for c in winners)
        gross_loss = abs(sum(float(c.realized_pnl or 0) for c in losers))
        if gross_loss > 0:
            profit_factor = Decimal(str(gross_profit / gross_loss))

        # Commissions
        total_commissions = Decimal(str(sum(abs(float(t.commission or 0)) for t in trades)))

        # By asset class
        trades_by_class: Dict[str, int] = {}
        pnl_by_class: Dict[str, Decimal] = {}

        for t in trades:
            ac = t.asset_class or 'STK'
            trades_by_class[ac] = trades_by_class.get(ac, 0) + 1

        for c in closed_cycles:
            ac = c.asset_class or 'STK'
            pnl_by_class[ac] = pnl_by_class.get(ac, Decimal('0')) + Decimal(str(c.realized_pnl or 0))

        # Build ClosedTradeCycle contracts for compatibility
        cycle_contracts = tuple(
            ClosedTradeCycle(
                symbol=c.symbol,
                asset_class=c.asset_class or 'STK',
                close_date=c.close_date,
                holding_days=c.holding_days or 0,
                cost_basis=Decimal(str(c.total_cost or 0)),
                proceeds=Decimal(str(c.total_proceeds or 0)),
                realized_pnl=Decimal(str(c.realized_pnl or 0)),
                realized_pnl_pct=Decimal(str(c.realized_pnl_pct or 0)),
                is_winner=c.is_winner == 1
            )
            for c in closed_cycles
        )

        return TradingStats(
            total_trades=total_trades,
            winning_trades=winning_trades,
            losing_trades=losing_trades,
            win_rate=win_rate,
            avg_win_pct=avg_win_pct,
            avg_loss_pct=avg_loss_pct,
            profit_factor=profit_factor,
            total_realized_pnl=total_realized,
            total_unrealized_pnl=Decimal('0'),  # Set by caller
            total_commissions=total_commissions,
            turnover_pct=None,  # Set by caller
            trades_by_class=trades_by_class,
            pnl_by_class=pnl_by_class,
            closed_cycles=cycle_contracts,
            opening_trades=opening_trades,
            closing_trades=closing_trades,
            trim_trades=trim_trades,
            fractional_trades=fractional_trades,
            closed_pnl=close_pnl,
            trim_pnl=trim_pnl,
        )
