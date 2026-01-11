"""
Database models for portfolio tracking.

SQLAlchemy ORM models.
Schema v2: Added lot-level tracking, day trades, position changes, dividend details.
"""
from datetime import date, datetime, time
from decimal import Decimal
from typing import Optional
from sqlalchemy import (
    create_engine, Column, Integer, String, Date, DateTime, Time, Boolean,
    Numeric, ForeignKey, Index, BigInteger
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

Base = declarative_base()


# ═══════════════════════════════════════════════════════════════════════════════
# Schema Version
# ═══════════════════════════════════════════════════════════════════════════════
SCHEMA_VERSION = 2  # Bump when schema changes


class Account(Base):
    """Trading account (Algo, Options, etc.)"""
    __tablename__ = 'accounts'

    id = Column(Integer, primary_key=True)
    account_id = Column(String(20), unique=True, nullable=False)  # IBKR account ID
    name = Column(String(100), nullable=False)  # "Algo", "Options"
    account_type = Column(String(20))  # "margin", "cash"
    base_currency = Column(String(3), default='USD')
    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    daily_snapshots = relationship("DailySnapshot", back_populates="account")
    cash_transactions = relationship(
        "CashTransaction",
        back_populates="account",
        foreign_keys="CashTransaction.account_id"
    )
    trades = relationship("Trade", back_populates="account")
    positions = relationship("Position", back_populates="account")


class DailySnapshot(Base):
    """End-of-day NAV snapshot for an account."""
    __tablename__ = 'daily_snapshots'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    date = Column(Date, nullable=False)

    # Core values
    nav = Column(Numeric(15, 2), nullable=False)  # Net Liquidation Value
    cash = Column(Numeric(15, 2))
    securities_value = Column(Numeric(15, 2))

    # Exposure
    long_value = Column(Numeric(15, 2))
    short_value = Column(Numeric(15, 2))
    exposure_ratio = Column(Numeric(6, 4))  # e.g., 1.25 = 125%

    # Calculated returns (filled by performance module)
    daily_return = Column(Numeric(10, 6))  # e.g., 0.0234 = 2.34%
    twr_cumulative = Column(Numeric(10, 6))  # cumulative TWR from start

    # Metadata
    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    account = relationship("Account", back_populates="daily_snapshots")

    __table_args__ = (
        Index('ix_snapshot_account_date', 'account_id', 'date', unique=True),
    )


class CashTransaction(Base):
    """Deposits, withdrawals, dividends, interest, fees."""
    __tablename__ = 'cash_transactions'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    date = Column(Date, nullable=False)
    settle_date = Column(Date)

    # Transaction details
    type = Column(String(50), nullable=False)  # deposit, withdrawal, dividend, etc.
    amount = Column(Numeric(15, 2), nullable=False)  # positive=inflow, negative=outflow
    currency = Column(String(3), default='USD')

    # For dividends/interest
    symbol = Column(String(20))
    description = Column(String(500))

    # For inter-account transfers
    related_account_id = Column(Integer, ForeignKey('accounts.id'))

    # IBKR reference
    transaction_id = Column(String(50))

    # Schema v2: Dividend details
    ex_date = Column(Date)                           # Ex-dividend date
    pay_date = Column(Date)                          # Payment date
    gross_amount = Column(Numeric(15, 2))            # Before withholding
    tax_withheld = Column(Numeric(15, 2))            # Withholding tax amount
    shares_held = Column(Numeric(15, 4))             # Shares at ex-date
    rate_per_share = Column(Numeric(15, 8))          # Dividend per share
    is_accrual = Column(Boolean, default=False)      # Accrual vs actual payment

    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    account = relationship(
        "Account",
        back_populates="cash_transactions",
        foreign_keys=[account_id],
        lazy='select'
    )
    related_account = relationship(
        "Account",
        foreign_keys=[related_account_id],
        lazy='select'
    )

    __table_args__ = (
        Index('ix_cash_account_date', 'account_id', 'date'),
    )


class Trade(Base):
    """Individual trade execution."""
    __tablename__ = 'trades'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    trade_date = Column(Date, nullable=False)
    settle_date = Column(Date)

    # Instrument
    symbol = Column(String(20), nullable=False)
    asset_class = Column(String(20))  # STK, OPT, FUT, etc.
    sub_category = Column(String(50))
    description = Column(String(200))
    isin = Column(String(20))
    exchange = Column(String(20))

    # Options-specific fields
    underlying_symbol = Column(String(20))
    multiplier = Column(Integer, default=1)
    strike = Column(Numeric(15, 4))
    expiry = Column(Date)
    put_call = Column(String(1))  # P or C

    # Trade details
    side = Column(String(4))  # BUY or SELL
    quantity = Column(Numeric(15, 4), nullable=False)
    price = Column(Numeric(15, 6), nullable=False)
    trade_money = Column(Numeric(15, 2))  # quantity * price * multiplier
    proceeds = Column(Numeric(15, 2))  # signed: negative for buys
    commission = Column(Numeric(10, 4))
    net_cash = Column(Numeric(15, 2))  # proceeds - commission

    # P&L (if closing trade)
    open_close = Column(String(1))  # O=opening, C=closing
    realized_pnl = Column(Numeric(15, 2))
    cost_basis = Column(Numeric(15, 2))
    mtm_pnl = Column(Numeric(15, 2))

    # DRIP detection
    is_drip = Column(Integer, default=0)  # 1 if dividend reinvestment, 0 otherwise

    # Trade classification
    trade_type = Column(String(10))  # open, add, trim, close, drip_buy, drip_sell
    cycle_id = Column(Integer, ForeignKey('trade_cycles.id'))

    # IBKR reference
    trade_id = Column(String(50), unique=True)
    order_id = Column(String(50))
    transaction_id = Column(String(50))
    open_datetime = Column(DateTime)
    holding_period_datetime = Column(DateTime)

    # Schema v2: Intraday and lot tracking
    execution_time = Column(Time)                    # HH:MM:SS from IBKR timestamp
    order_id_ref = Column(Integer, ForeignKey('orders.id'))  # Link to orders table
    lot_id_ref = Column(Integer, ForeignKey('tax_lots.id'))  # Which lot closed
    is_day_trade = Column(Boolean, default=False)    # Same-day open+close
    day_trade_pair_id = Column(Integer, ForeignKey('trades.id'))  # Paired trade
    benchmark_price = Column(Numeric(15, 6))         # SPY price at trade time
    slippage_bps = Column(Numeric(10, 4))            # Execution slippage in bps
    ibkr_conid = Column(String(20))                  # IBKR contract ID
    trade_code = Column(String(20))                  # O, C, R, FP, ST, LT etc.

    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    account = relationship("Account", back_populates="trades")

    __table_args__ = (
        Index('ix_trade_account_date', 'account_id', 'trade_date'),
        Index('ix_trade_symbol', 'symbol'),
        Index('ix_trade_underlying', 'underlying_symbol'),
        Index('ix_trade_asset_class', 'asset_class'),
        Index('ix_trade_day_trade', 'is_day_trade'),
    )


class Position(Base):
    """Open positions snapshot from flex reports."""
    __tablename__ = 'positions'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    report_date = Column(Date, nullable=False)

    # Instrument identification
    symbol = Column(String(50), nullable=False)
    description = Column(String(200))
    asset_class = Column(String(20))  # STK, OPT, FUT, FOP, CASH
    underlying_symbol = Column(String(20))

    # Option/Future specifics
    strike = Column(Numeric(15, 4))
    expiry = Column(Date)
    put_call = Column(String(1))  # P or C
    multiplier = Column(Numeric(10, 2))

    # Position details
    quantity = Column(Numeric(15, 4), nullable=False)
    side = Column(String(10))  # LONG or SHORT
    mark_price = Column(Numeric(15, 4))
    position_value = Column(Numeric(20, 2))
    cost_basis = Column(Numeric(20, 2))       # FIFO total cost (qty * cost_price)
    cost_price = Column(Numeric(15, 6))       # FIFO avg cost per share
    unrealized_pnl = Column(Numeric(20, 2))   # FIFO unrealized P/L
    percent_of_nav = Column(Numeric(8, 4))

    # Schema v2: Opening state and daily P/L
    opening_qty = Column(Numeric(15, 4))         # BOD quantity (from prior day)
    opening_value = Column(Numeric(20, 2))       # BOD market value
    daily_mtm_pnl = Column(Numeric(15, 2))       # MTM P/L for that day
    daily_realized_pnl = Column(Numeric(15, 2))  # Realized P/L for that day
    ibkr_conid = Column(String(20))              # IBKR contract ID
    num_lots = Column(Integer)                   # Number of tax lots

    created_at = Column(DateTime, default=datetime.utcnow)

    account = relationship("Account", back_populates="positions")

    __table_args__ = (
        Index('ix_position_account_date', 'account_id', 'report_date'),
        Index('ix_position_symbol', 'symbol'),
        Index('ix_position_date', 'report_date'),
    )


class TradeCycle(Base):
    """
    Complete trade cycle: open → (adds/trims) → close.

    A cycle tracks a position from first entry to full exit.
    Win/loss stats are calculated per cycle, not per trade.
    """
    __tablename__ = 'trade_cycles'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    symbol = Column(String(50), nullable=False)
    asset_class = Column(String(20))

    # Cycle timing
    open_date = Column(Date, nullable=False)   # First buy date
    close_date = Column(Date)                   # Final sell date (NULL if still open)
    holding_days = Column(Integer)              # Days from open to close

    # Cycle status
    status = Column(String(10), nullable=False)  # open, closed

    # Aggregated financials (accumulated from all trades in cycle)
    total_buy_qty = Column(Numeric(15, 4))      # Sum of all buys
    total_sell_qty = Column(Numeric(15, 4))     # Sum of all sells
    total_cost = Column(Numeric(15, 2))         # Total $ spent buying
    total_proceeds = Column(Numeric(15, 2))     # Total $ received selling
    total_commission = Column(Numeric(10, 4))   # Total commissions paid

    # P/L (only valid when closed)
    realized_pnl = Column(Numeric(15, 2))       # proceeds - cost
    realized_pnl_pct = Column(Numeric(10, 4))   # P/L as % of cost
    is_winner = Column(Integer)                  # 1 if profit, 0 if loss

    # Trade counts in this cycle
    num_buys = Column(Integer, default=0)
    num_sells = Column(Integer, default=0)

    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    account = relationship("Account")
    trades = relationship("Trade", backref="cycle")

    __table_args__ = (
        Index('ix_cycle_account_symbol', 'account_id', 'symbol'),
        Index('ix_cycle_status', 'status'),
    )


class PerformanceMetric(Base):
    """Calculated performance metrics for reporting."""
    __tablename__ = 'performance_metrics'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'))  # NULL for consolidated
    date = Column(Date, nullable=False)
    period = Column(String(10), nullable=False)  # 'daily', 'weekly', 'monthly', etc.

    # Returns
    twr = Column(Numeric(10, 6))  # Time-Weighted Return
    mwr = Column(Numeric(10, 6))  # Money-Weighted Return (XIRR)

    # Risk metrics
    volatility = Column(Numeric(10, 6))  # annualized std dev
    sharpe_ratio = Column(Numeric(8, 4))
    sortino_ratio = Column(Numeric(8, 4))
    calmar_ratio = Column(Numeric(8, 4))

    # Drawdown
    max_drawdown = Column(Numeric(10, 6))
    current_drawdown = Column(Numeric(10, 6))
    drawdown_days = Column(Integer)

    # Benchmark comparison
    benchmark_return = Column(Numeric(10, 6))
    alpha = Column(Numeric(10, 6))
    beta = Column(Numeric(8, 4))

    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index('ix_perf_account_date_period', 'account_id', 'date', 'period', unique=True),
    )


class FifoPnlSummary(Base):
    """Per-symbol FIFO P/L summary from IBKR Realized & Unrealized Performance Summary."""
    __tablename__ = 'fifo_pnl_summary'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    report_date = Column(Date, nullable=False)
    symbol = Column(String(50), nullable=False)

    # Realized P/L breakdown (FIFO)
    realized_st_profit = Column(Numeric(15, 2))   # Short-term gains
    realized_st_loss = Column(Numeric(15, 2))     # Short-term losses
    realized_lt_profit = Column(Numeric(15, 2))   # Long-term gains
    realized_lt_loss = Column(Numeric(15, 2))     # Long-term losses
    realized_total = Column(Numeric(15, 2))       # Net realized

    # Unrealized P/L breakdown (FIFO)
    unrealized_st_profit = Column(Numeric(15, 2))
    unrealized_st_loss = Column(Numeric(15, 2))
    unrealized_lt_profit = Column(Numeric(15, 2))
    unrealized_lt_loss = Column(Numeric(15, 2))
    unrealized_total = Column(Numeric(15, 2))     # Net unrealized

    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index('ix_fifo_pnl_account_date_symbol', 'account_id', 'report_date', 'symbol', unique=True),
    )


class DailyPnlBreakdown(Base):
    """Daily P/L breakdown matching IBKR 'Change in NAV' section."""
    __tablename__ = 'daily_pnl_breakdown'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    report_date = Column(Date, nullable=False)

    # NAV values
    starting_value = Column(Numeric(15, 2))
    ending_value = Column(Numeric(15, 2))

    # P/L components (must sum to ending - starting - deposits_withdrawals)
    mtm_pnl = Column(Numeric(15, 2))               # Mark-to-market position changes
    dividends = Column(Numeric(15, 2))              # Dividend income received
    dividend_accrual_change = Column(Numeric(15, 2))  # Change in accrued dividends
    withholding_tax = Column(Numeric(15, 2))        # Tax withheld (negative)
    interest = Column(Numeric(15, 2))               # Net interest (can be negative)
    interest_accrual_change = Column(Numeric(15, 2))  # Change in accrued interest
    commissions = Column(Numeric(15, 2))            # Trading commissions (negative)
    other_fees = Column(Numeric(15, 2))             # Data fees etc (negative)

    # External cash flows
    deposits_withdrawals = Column(Numeric(15, 2))   # External flows (not P/L)

    # IBKR's TWR for reconciliation
    twr_pct = Column(Numeric(10, 6))

    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index('ix_daily_pnl_account_date', 'account_id', 'report_date', unique=True),
    )


# ═══════════════════════════════════════════════════════════════════════════════
# Schema v2: New Tables
# ═══════════════════════════════════════════════════════════════════════════════

class TaxLot(Base):
    """Individual tax lot tracking for FIFO/specific-ID optimization."""
    __tablename__ = 'tax_lots'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    symbol = Column(String(50), nullable=False)
    asset_class = Column(String(20))

    # Lot identification
    lot_id = Column(String(50))                  # IBKR lot identifier if available
    open_datetime = Column(DateTime, nullable=False)  # When lot was opened
    open_trade_id = Column(Integer, ForeignKey('trades.id'))

    # Lot details
    quantity = Column(Numeric(15, 4), nullable=False)
    cost_price = Column(Numeric(15, 6), nullable=False)
    cost_basis = Column(Numeric(20, 2), nullable=False)

    # Holding period
    holding_period = Column(String(2))           # ST or LT (short-term/long-term)
    holding_days = Column(Integer)

    # Close tracking (NULL if still open)
    close_datetime = Column(DateTime)
    close_trade_id = Column(Integer, ForeignKey('trades.id'))
    close_price = Column(Numeric(15, 6))
    proceeds = Column(Numeric(20, 2))
    realized_pnl = Column(Numeric(20, 2))

    # Status
    status = Column(String(10), default='open')  # open, closed, partial
    remaining_qty = Column(Numeric(15, 4))

    # Wash sale tracking
    is_wash_sale = Column(Boolean, default=False)
    wash_sale_disallowed = Column(Numeric(15, 2))
    replacement_lot_id = Column(Integer, ForeignKey('tax_lots.id'))

    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    account = relationship("Account")

    __table_args__ = (
        Index('ix_lot_account_symbol', 'account_id', 'symbol'),
        Index('ix_lot_status', 'status'),
        Index('ix_lot_open_date', 'open_datetime'),
    )


class Order(Base):
    """Order-level aggregation for partial fills."""
    __tablename__ = 'orders'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)

    # Order identification
    order_id = Column(String(50), unique=True)
    order_datetime = Column(DateTime)

    # Instrument
    symbol = Column(String(50), nullable=False)
    asset_class = Column(String(20))
    underlying_symbol = Column(String(20))

    # Order details
    side = Column(String(4), nullable=False)     # BUY, SELL
    order_type = Column(String(20))              # MARKET, LIMIT, STOP
    limit_price = Column(Numeric(15, 6))

    # Execution summary
    filled_qty = Column(Numeric(15, 4))
    avg_fill_price = Column(Numeric(15, 6))
    total_commission = Column(Numeric(10, 4))
    num_fills = Column(Integer, default=0)

    # Status
    status = Column(String(20))                  # FILLED, PARTIAL, CANCELLED

    # For slippage analysis
    benchmark_price_at_order = Column(Numeric(15, 6))  # Market price when order placed
    slippage_bps = Column(Numeric(10, 4))              # (avg_fill - benchmark) / benchmark * 10000

    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    account = relationship("Account")
    trades = relationship("Trade", foreign_keys="Trade.order_id_ref")

    __table_args__ = (
        Index('ix_order_account', 'account_id'),
        Index('ix_order_datetime', 'order_datetime'),
    )


class PositionChange(Base):
    """Event log of position changes for audit trail."""
    __tablename__ = 'position_changes'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    change_date = Column(Date, nullable=False)
    change_datetime = Column(DateTime)

    # Position identification
    symbol = Column(String(50), nullable=False)
    asset_class = Column(String(20))

    # Before state
    qty_before = Column(Numeric(15, 4))
    value_before = Column(Numeric(20, 2))
    cost_basis_before = Column(Numeric(20, 2))

    # After state
    qty_after = Column(Numeric(15, 4))
    value_after = Column(Numeric(20, 2))
    cost_basis_after = Column(Numeric(20, 2))

    # Change details
    qty_change = Column(Numeric(15, 4))
    change_type = Column(String(20))             # TRADE, CORPORATE_ACTION, TRANSFER, EXPIRY, ASSIGNMENT

    # Reference to source
    trade_id = Column(Integer, ForeignKey('trades.id'))
    corporate_action_id = Column(Integer, ForeignKey('corporate_actions.id'))

    # Day trade detection
    is_day_trade = Column(Boolean, default=False)
    day_trade_pnl = Column(Numeric(15, 2))

    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    account = relationship("Account")

    __table_args__ = (
        Index('ix_poschange_account_date', 'account_id', 'change_date'),
        Index('ix_poschange_symbol', 'symbol'),
        Index('ix_poschange_type', 'change_type'),
    )


class CorporateAction(Base):
    """Corporate actions: splits, mergers, spin-offs."""
    __tablename__ = 'corporate_actions'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'))  # NULL for market-wide

    # Event details
    action_type = Column(String(30), nullable=False)  # SPLIT, REVERSE_SPLIT, MERGER, SPINOFF, DIVIDEND
    effective_date = Column(Date, nullable=False)
    record_date = Column(Date)

    # Symbol details
    symbol = Column(String(50), nullable=False)
    new_symbol = Column(String(50))              # For mergers/spinoffs

    # Adjustment factors
    ratio_from = Column(Numeric(10, 4))          # e.g., 1 for 1:4 split
    ratio_to = Column(Numeric(10, 4))            # e.g., 4 for 1:4 split
    cash_in_lieu = Column(Numeric(15, 2))        # For fractional shares

    # Impact tracking
    qty_before = Column(Numeric(15, 4))
    qty_after = Column(Numeric(15, 4))
    cost_basis_adjustment = Column(Numeric(20, 2))

    description = Column(String(500))
    ibkr_reference = Column(String(100))

    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    account = relationship("Account")

    __table_args__ = (
        Index('ix_corpaction_date', 'effective_date'),
        Index('ix_corpaction_symbol', 'symbol'),
    )


class DailyPositionSnapshot(Base):
    """Complete daily position state with opening/closing values."""
    __tablename__ = 'daily_position_snapshot'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    snapshot_date = Column(Date, nullable=False)

    # Position identification
    symbol = Column(String(50), nullable=False)
    asset_class = Column(String(20))
    underlying_symbol = Column(String(20))

    # Quantity & Value (OPENING state - BOD)
    opening_qty = Column(Numeric(15, 4))
    opening_price = Column(Numeric(15, 6))
    opening_value = Column(Numeric(20, 2))
    opening_cost_basis = Column(Numeric(20, 2))

    # Quantity & Value (CLOSING state - EOD)
    closing_qty = Column(Numeric(15, 4))
    closing_price = Column(Numeric(15, 6))
    closing_value = Column(Numeric(20, 2))
    closing_cost_basis = Column(Numeric(20, 2))

    # Intraday activity
    bought_qty = Column(Numeric(15, 4), default=0)
    sold_qty = Column(Numeric(15, 4), default=0)
    bought_value = Column(Numeric(20, 2), default=0)
    sold_value = Column(Numeric(20, 2), default=0)

    # P/L for the day
    mtm_pnl = Column(Numeric(15, 2))             # Mark-to-market
    realized_pnl = Column(Numeric(15, 2))        # From closes
    total_pnl = Column(Numeric(15, 2))

    # Day trade flag
    has_day_trade = Column(Boolean, default=False)
    day_trade_pnl = Column(Numeric(15, 2))

    # Weight
    pct_of_nav = Column(Numeric(8, 4))

    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    account = relationship("Account")

    __table_args__ = (
        Index('ix_daily_pos_unique', 'account_id', 'snapshot_date', 'symbol', unique=True),
        Index('ix_daily_pos_date', 'snapshot_date'),
        Index('ix_daily_pos_day_trade', 'has_day_trade'),
    )


class DividendDetail(Base):
    """Granular dividend tracking with ex-date, pay-date, withholding."""
    __tablename__ = 'dividend_details'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)

    # Dividend event
    symbol = Column(String(50), nullable=False)
    ex_date = Column(Date, nullable=False)
    record_date = Column(Date)
    pay_date = Column(Date)

    # Amounts
    shares_held = Column(Numeric(15, 4))
    gross_rate = Column(Numeric(15, 8))          # Per share
    gross_amount = Column(Numeric(15, 2))
    withholding_tax = Column(Numeric(15, 2))
    net_amount = Column(Numeric(15, 2))

    # Type
    dividend_type = Column(String(30))           # ORDINARY, QUALIFIED, RETURN_OF_CAPITAL
    tax_code = Column(String(20))                # NRA exempt, etc.

    # Reinvestment
    is_reinvested = Column(Boolean, default=False)
    reinvest_trade_id = Column(Integer, ForeignKey('trades.id'))

    # IBKR reference
    transaction_id = Column(String(50))

    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    account = relationship("Account")

    __table_args__ = (
        Index('ix_dividend_account_date', 'account_id', 'pay_date'),
        Index('ix_dividend_symbol', 'symbol'),
    )


class BenchmarkPrice(Base):
    """Historical benchmark prices for slippage analysis."""
    __tablename__ = 'benchmark_prices'

    id = Column(Integer, primary_key=True)
    symbol = Column(String(20), nullable=False)
    price_date = Column(Date, nullable=False)

    # OHLC
    open_price = Column(Numeric(15, 6))
    high_price = Column(Numeric(15, 6))
    low_price = Column(Numeric(15, 6))
    close_price = Column(Numeric(15, 6))

    # Intraday reference points
    vwap = Column(Numeric(15, 6))                # Volume-weighted avg
    twap = Column(Numeric(15, 6))                # Time-weighted avg (if available)

    # Volume
    volume = Column(BigInteger)

    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index('ix_benchmark_symbol_date', 'symbol', 'price_date', unique=True),
    )


class MarginSnapshot(Base):
    """Daily margin utilization tracking."""
    __tablename__ = 'margin_snapshot'

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    snapshot_date = Column(Date, nullable=False)

    # Margin values
    net_liquidation = Column(Numeric(15, 2))
    equity_with_loan = Column(Numeric(15, 2))
    initial_margin = Column(Numeric(15, 2))
    maintenance_margin = Column(Numeric(15, 2))
    available_funds = Column(Numeric(15, 2))
    excess_liquidity = Column(Numeric(15, 2))

    # Utilization
    margin_utilization_pct = Column(Numeric(8, 4))  # (maint_margin / net_liq) * 100

    # SMA
    sma = Column(Numeric(15, 2))                 # Special Memorandum Account

    # Buying power
    buying_power = Column(Numeric(15, 2))

    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    account = relationship("Account")

    __table_args__ = (
        Index('ix_margin_account_date', 'account_id', 'snapshot_date', unique=True),
    )


# ═══════════════════════════════════════════════════════════════════════════════
# Database Initialization
# ═══════════════════════════════════════════════════════════════════════════════

def init_db(db_path: str = "data/portfolio.db"):
    """Initialize database and return session factory."""
    engine = create_engine(f"sqlite:///{db_path}", echo=False)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    return engine, Session


def migrate_schema(db_path: str = "data/portfolio.db"):
    """
    Migrate existing database to schema v2.

    Adds new columns to existing tables (SQLite ALTER TABLE ADD COLUMN).
    Creates new tables if they don't exist.
    """
    import sqlite3

    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    # Check which columns exist
    def column_exists(table, column):
        cursor.execute(f"PRAGMA table_info({table})")
        columns = [row[1] for row in cursor.fetchall()]
        return column in columns

    # Add new columns to trades table
    trades_new_cols = [
        ("execution_time", "TEXT"),
        ("order_id_ref", "INTEGER"),
        ("lot_id_ref", "INTEGER"),
        ("is_day_trade", "INTEGER DEFAULT 0"),
        ("day_trade_pair_id", "INTEGER"),
        ("benchmark_price", "REAL"),
        ("slippage_bps", "REAL"),
        ("ibkr_conid", "TEXT"),
        ("trade_code", "TEXT"),
    ]
    for col, dtype in trades_new_cols:
        if not column_exists('trades', col):
            cursor.execute(f"ALTER TABLE trades ADD COLUMN {col} {dtype}")

    # Add new columns to positions table
    positions_new_cols = [
        ("opening_qty", "REAL"),
        ("opening_value", "REAL"),
        ("daily_mtm_pnl", "REAL"),
        ("daily_realized_pnl", "REAL"),
        ("ibkr_conid", "TEXT"),
        ("num_lots", "INTEGER"),
    ]
    for col, dtype in positions_new_cols:
        if not column_exists('positions', col):
            cursor.execute(f"ALTER TABLE positions ADD COLUMN {col} {dtype}")

    # Add new columns to cash_transactions table
    cash_new_cols = [
        ("ex_date", "TEXT"),
        ("pay_date", "TEXT"),
        ("gross_amount", "REAL"),
        ("tax_withheld", "REAL"),
        ("shares_held", "REAL"),
        ("rate_per_share", "REAL"),
        ("is_accrual", "INTEGER DEFAULT 0"),
    ]
    for col, dtype in cash_new_cols:
        if not column_exists('cash_transactions', col):
            cursor.execute(f"ALTER TABLE cash_transactions ADD COLUMN {col} {dtype}")

    conn.commit()
    conn.close()

    # Now create new tables via SQLAlchemy
    engine = create_engine(f"sqlite:///{db_path}", echo=False)
    Base.metadata.create_all(engine)

    return engine
