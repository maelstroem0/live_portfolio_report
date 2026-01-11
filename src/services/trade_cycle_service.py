"""
Trade Cycle Service - Detect and track complete trade cycles.

A trade cycle = position opens (0 → non-zero) → closes (non-zero → 0)

Trade types:
- open: First buy when position was 0
- add: Buy more of existing position
- trim: Partial sell (position remains > 0)
- close: Final sell (position → 0)
- drip_buy / drip_sell: Fractional DRIP trades (excluded from stats)
"""
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
import logging

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..data.models import Account, Trade, Position, TradeCycle

logger = logging.getLogger(__name__)


class TradeCycleService:
    """
    Service to detect trade cycles and classify trade types.

    Algorithm:
    1. For each symbol, get position history (daily qty snapshots)
    2. Detect transitions: 0 → non-zero (cycle start), non-zero → 0 (cycle end)
    3. Group trades into cycles based on dates
    4. Classify each trade as open/add/trim/close
    5. Calculate cycle P/L from aggregated trades
    """

    def __init__(self, session: Session):
        self.session = session

    def rebuild_all_cycles(self) -> Dict[str, int]:
        """
        Rebuild all trade cycles from scratch.

        Clears existing cycles and reclassifies all trades.
        Returns counts of cycles created.
        """
        # Clear existing
        self.session.query(TradeCycle).delete()
        self.session.query(Trade).update({Trade.cycle_id: None, Trade.trade_type: None})
        self.session.commit()

        counts = {'cycles_created': 0, 'trades_classified': 0}

        # Process each account
        accounts = self.session.query(Account).all()
        for account in accounts:
            result = self._process_account(account)
            counts['cycles_created'] += result['cycles']
            counts['trades_classified'] += result['trades']

        self.session.commit()
        logger.info(f"Rebuilt cycles: {counts}")
        return counts

    def _process_account(self, account: Account) -> Dict[str, int]:
        """Process all symbols for one account."""
        counts = {'cycles': 0, 'trades': 0}

        # Get all symbols with trades (excluding DRIP)
        symbols = self.session.query(Trade.symbol).filter(
            Trade.account_id == account.id,
            Trade.is_drip == 0
        ).distinct().all()

        for (symbol,) in symbols:
            result = self._process_symbol(account.id, symbol)
            counts['cycles'] += result['cycles']
            counts['trades'] += result['trades']

        # Classify DRIP trades separately
        drip_count = self._classify_drip_trades(account.id)
        counts['trades'] += drip_count

        return counts

    def _process_symbol(self, account_id: int, symbol: str) -> Dict[str, int]:
        """
        Process one symbol: detect cycles and classify trades.

        Uses position history to detect cycle boundaries.
        Excludes DRIP-only cycles (positions created solely by dividend reinvestment).
        """
        counts = {'cycles': 0, 'trades': 0}

        # Get position history for this symbol (ordered by date)
        positions = self.session.query(Position).filter(
            Position.account_id == account_id,
            Position.symbol == symbol
        ).order_by(Position.report_date).all()

        # Get all non-DRIP trades for this symbol
        trades = self.session.query(Trade).filter(
            Trade.account_id == account_id,
            Trade.symbol == symbol,
            Trade.is_drip == 0
        ).order_by(Trade.trade_date).all()

        if not trades:
            return counts

        # Check if this is a DRIP-originated position (only sells, no non-DRIP buys)
        # These are positions created solely from dividend reinvestment, then liquidated
        non_drip_buys = [t for t in trades if t.side == 'BUY']
        if not non_drip_buys:
            # Check if there were any DRIP buys for this symbol
            drip_buys = self.session.query(Trade).filter(
                Trade.account_id == account_id,
                Trade.symbol == symbol,
                Trade.is_drip == 1,
                Trade.side == 'BUY'
            ).count()
            if drip_buys > 0:
                # DRIP-originated position - classify sells as drip_sell equivalent
                for trade in trades:
                    trade.trade_type = 'drip_liquidation'
                return counts

        # Build position qty timeline
        pos_by_date = {p.report_date: float(p.quantity or 0) for p in positions}

        # Detect cycle boundaries from position transitions
        cycles = self._detect_cycles_from_positions(account_id, symbol, pos_by_date, trades)

        for cycle_data in cycles:
            cycle = self._create_cycle(account_id, symbol, cycle_data, trades)
            if cycle:
                counts['cycles'] += 1
                counts['trades'] += len(cycle_data['trades'])

        return counts

    def _detect_cycles_from_positions(
        self, account_id: int, symbol: str,
        pos_by_date: Dict[date, float],
        trades: List[Trade]
    ) -> List[Dict]:
        """
        Detect cycle boundaries from position qty changes.

        A cycle starts when position goes from 0 to non-zero.
        A cycle ends when position goes from non-zero to 0 (or near 0 for DRIP fractions).

        Handles pre-existing positions (sells without prior buys in our data).
        """
        if not trades:
            return []

        cycles = []
        current_cycle = None

        # Check if position existed before our first trade (pre-existing position)
        sorted_dates = sorted(pos_by_date.keys())
        first_trade_date = min(t.trade_date for t in trades)

        # Find earliest position before first trade
        prior_positions = [d for d in sorted_dates if d < first_trade_date]
        had_prior_position = False
        if prior_positions:
            prior_qty = pos_by_date.get(prior_positions[-1], 0)
            had_prior_position = abs(prior_qty) > 0.01

        # If pre-existing position, start cycle from that position (regardless of first trade side)
        # This ensures BUYs on existing positions are classified as 'add' not 'open'
        if had_prior_position:
            # Use the earliest position date as cycle open
            earliest_pos_date = sorted_dates[0] if sorted_dates else first_trade_date
            current_cycle = {
                'open_date': earliest_pos_date,
                'close_date': None,
                'trades': [],
                'status': 'open',
                'pre_existing': True
            }

        # Group trades by date for processing
        from collections import defaultdict
        trades_by_date = defaultdict(list)
        for trade in trades:
            trades_by_date[trade.trade_date].append(trade)

        # Process trades date by date
        for trade_date in sorted(trades_by_date.keys()):
            day_trades = trades_by_date[trade_date]

            # Get EOD position for this date
            pos_on_date = None
            for d in sorted(pos_by_date.keys()):
                if d >= trade_date:
                    pos_on_date = pos_by_date.get(d, None)
                    break

            for trade in day_trades:
                if current_cycle is None:
                    # No active cycle - BUY starts one
                    if trade.side == 'BUY':
                        current_cycle = {
                            'open_date': trade.trade_date,
                            'close_date': None,
                            'trades': [trade],
                            'status': 'open',
                            'pre_existing': False
                        }
                else:
                    # Active cycle - add trade
                    current_cycle['trades'].append(trade)

            # After processing all trades for the day, check if cycle closed
            if current_cycle and pos_on_date is not None and abs(pos_on_date) < 0.01:
                current_cycle['close_date'] = trade_date
                current_cycle['status'] = 'closed'
                cycles.append(current_cycle)
                current_cycle = None

        # If cycle still open, save it
        if current_cycle and current_cycle['trades']:
            cycles.append(current_cycle)

        return cycles

    def _create_cycle(
        self, account_id: int, symbol: str,
        cycle_data: Dict, all_trades: List[Trade]
    ) -> Optional[TradeCycle]:
        """Create TradeCycle record and link trades."""
        trades = cycle_data['trades']
        if not trades:
            return None

        is_pre_existing = cycle_data.get('pre_existing', False)

        # Calculate aggregates
        total_buy_qty = Decimal('0')
        total_sell_qty = Decimal('0')
        total_cost = Decimal('0')
        total_proceeds = Decimal('0')
        total_commission = Decimal('0')
        num_buys = 0
        num_sells = 0

        # For pre-existing positions, use FIFO cost_basis from SELL trades
        total_fifo_cost = Decimal('0')

        for trade in trades:
            qty = Decimal(str(trade.quantity or 0))
            commission = Decimal(str(trade.commission or 0))
            total_commission += abs(commission)

            if trade.side == 'BUY':
                total_buy_qty += qty
                # Cost = qty * price (negative proceeds for buys)
                cost = abs(Decimal(str(trade.proceeds or 0)))
                total_cost += cost
                num_buys += 1
            else:
                total_sell_qty += qty
                proceeds = Decimal(str(trade.proceeds or 0))
                total_proceeds += proceeds
                num_sells += 1
                # Accumulate FIFO cost basis from closing trades
                if trade.cost_basis:
                    total_fifo_cost += abs(Decimal(str(trade.cost_basis)))

        # For pre-existing positions, use FIFO cost from trades
        if is_pre_existing and total_fifo_cost > 0:
            total_cost = total_fifo_cost

        # Calculate P/L - use FIFO realized_pnl sum if available
        total_fifo_pnl = sum(
            Decimal(str(t.realized_pnl or 0)) for t in trades if t.side == 'SELL'
        )

        if total_fifo_pnl != 0:
            # Use IBKR's FIFO P/L
            realized_pnl = total_fifo_pnl
            # Use FIFO cost basis for % calculation
            cost_for_pct = total_fifo_cost if total_fifo_cost > 0 else total_cost
            realized_pnl_pct = (realized_pnl / cost_for_pct * 100) if cost_for_pct > 0 else None
        else:
            # Fall back to proceeds - cost
            realized_pnl = total_proceeds - total_cost - total_commission
            realized_pnl_pct = (realized_pnl / total_cost * 100) if total_cost > 0 else None

        # Holding days
        open_date = cycle_data['open_date']
        close_date = cycle_data.get('close_date')
        holding_days = (close_date - open_date).days if close_date else None

        # Create cycle
        cycle = TradeCycle(
            account_id=account_id,
            symbol=symbol,
            asset_class=trades[0].asset_class if trades else 'STK',
            open_date=open_date,
            close_date=close_date,
            holding_days=holding_days,
            status=cycle_data['status'],
            total_buy_qty=total_buy_qty,
            total_sell_qty=total_sell_qty,
            total_cost=total_cost,
            total_proceeds=total_proceeds,
            total_commission=total_commission,
            realized_pnl=realized_pnl if close_date else None,
            realized_pnl_pct=realized_pnl_pct if close_date else None,
            is_winner=1 if (close_date and realized_pnl > 0) else (0 if close_date else None),
            num_buys=num_buys,
            num_sells=num_sells,
        )
        self.session.add(cycle)
        self.session.flush()  # Get ID

        # Link trades and classify
        self._classify_trades_in_cycle(trades, cycle, is_pre_existing)

        return cycle

    def _classify_trades_in_cycle(self, trades: List[Trade], cycle: TradeCycle, is_pre_existing: bool = False):
        """Classify each trade as open/add/trim/close."""
        buys = [t for t in trades if t.side == 'BUY']
        sells = [t for t in trades if t.side == 'SELL']

        # For pre-existing positions, all buys are 'add' (position was opened before our data)
        # For new positions, first buy = 'open', rest = 'add'
        for i, trade in enumerate(buys):
            trade.cycle_id = cycle.id
            if is_pre_existing:
                trade.trade_type = 'add'  # Position existed before our data window
            else:
                trade.trade_type = 'open' if i == 0 else 'add'

        # Last sell (if cycle closed) = close, rest = trim
        for i, trade in enumerate(sells):
            trade.cycle_id = cycle.id
            if cycle.status == 'closed' and i == len(sells) - 1:
                trade.trade_type = 'close'
            else:
                trade.trade_type = 'trim'

    def _classify_drip_trades(self, account_id: int) -> int:
        """Classify all DRIP trades."""
        drip_trades = self.session.query(Trade).filter(
            Trade.account_id == account_id,
            Trade.is_drip == 1
        ).all()

        for trade in drip_trades:
            trade.trade_type = 'drip_buy' if trade.side == 'BUY' else 'drip_sell'

        return len(drip_trades)

    def get_trading_stats(self, account_id: int = None) -> Dict:
        """
        Get trading statistics.

        Win/loss stats: Based on closed cycles only
        Total realized P/L: From ALL sell trades (closes + trims + DRIP)
        """
        # Get closed cycles for win/loss stats
        query = self.session.query(TradeCycle).filter(
            TradeCycle.status == 'closed'
        )
        if account_id:
            query = query.filter(TradeCycle.account_id == account_id)

        closed_cycles = query.all()

        # Get total realized from ALL sell trades
        from sqlalchemy import func
        sell_query = self.session.query(func.sum(Trade.realized_pnl)).filter(
            Trade.side == 'SELL'
        )
        if account_id:
            sell_query = sell_query.filter(Trade.account_id == account_id)
        total_realized_pnl = Decimal(str(sell_query.scalar() or 0))

        # Get P/L breakdown by trade type
        close_pnl = Decimal('0')
        trim_pnl = Decimal('0')
        drip_pnl = Decimal('0')

        type_query = self.session.query(
            Trade.trade_type, func.sum(Trade.realized_pnl)
        ).filter(Trade.side == 'SELL')
        if account_id:
            type_query = type_query.filter(Trade.account_id == account_id)
        type_query = type_query.group_by(Trade.trade_type)

        for trade_type, pnl in type_query.all():
            pnl = Decimal(str(pnl or 0))
            if trade_type == 'close':
                close_pnl = pnl
            elif trade_type == 'trim':
                trim_pnl = pnl
            elif trade_type in ('drip_sell', 'drip_liquidation'):
                drip_pnl += pnl

        if not closed_cycles:
            return {
                'total_cycles': 0,
                'winners': 0,
                'losers': 0,
                'win_rate': None,
                'avg_win_pct': None,
                'avg_loss_pct': None,
                'profit_factor': None,
                'total_realized_pnl': total_realized_pnl,
                'close_pnl': close_pnl,
                'trim_pnl': trim_pnl,
                'drip_pnl': drip_pnl,
                'avg_holding_days': None,
            }

        winners = [c for c in closed_cycles if c.is_winner == 1]
        losers = [c for c in closed_cycles if c.is_winner == 0]

        total_winners = len(winners)
        total_losers = len(losers)
        total = total_winners + total_losers

        win_rate = Decimal(total_winners) / Decimal(total) if total > 0 else None

        # Average win/loss %
        avg_win_pct = None
        avg_loss_pct = None
        if winners:
            avg_win_pct = sum(Decimal(str(c.realized_pnl_pct or 0)) for c in winners) / len(winners)
        if losers:
            avg_loss_pct = sum(Decimal(str(c.realized_pnl_pct or 0)) for c in losers) / len(losers)

        # Profit factor from closed cycles only
        gross_profit = sum(Decimal(str(c.realized_pnl or 0)) for c in winners)
        gross_loss = abs(sum(Decimal(str(c.realized_pnl or 0)) for c in losers))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else None

        return {
            'total_cycles': total,
            'winners': total_winners,
            'losers': total_losers,
            'win_rate': win_rate,
            'avg_win_pct': avg_win_pct,
            'avg_loss_pct': avg_loss_pct,
            'profit_factor': profit_factor,
            'total_realized_pnl': total_realized_pnl,
            'close_pnl': close_pnl,
            'trim_pnl': trim_pnl,
            'drip_pnl': drip_pnl,
            'avg_holding_days': sum(c.holding_days or 0 for c in closed_cycles) / len(closed_cycles) if closed_cycles else None,
        }
