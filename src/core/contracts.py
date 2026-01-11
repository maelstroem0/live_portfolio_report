"""
Domain contracts - Frozen dataclasses for type-safe data passing between layers.

All data passed between modules uses these immutable contracts.
"""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional, Tuple, Dict, List, FrozenSet


# ═══════════════════════════════════════════════════════════════════════════════
# Performance & History Contracts
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class AccountHistory:
    """Time series data for performance calculation.

    dates, navs, cash_flows must have the same length.
    all_cash_flows is optional detailed list for Modified Dietz.
    """
    account_id: str
    dates: Tuple[date, ...]
    navs: Tuple[Decimal, ...]
    cash_flows: Tuple[Decimal, ...]  # External flows only (deposits/withdrawals)
    all_cash_flows: Tuple[Tuple[date, float], ...] = ()  # Detailed (date, amount) pairs

    def __post_init__(self):
        assert len(self.dates) == len(self.navs) == len(self.cash_flows), \
            "dates, navs, cash_flows must have same length"


@dataclass(frozen=True)
class PerformanceMetrics:
    """Calculated performance metrics for a period."""
    twr: Decimal  # Time-weighted return
    twr_annualized: Optional[Decimal]
    sharpe_ratio: Optional[Decimal]
    sortino_ratio: Optional[Decimal]
    calmar_ratio: Optional[Decimal]
    volatility: Optional[Decimal]  # Annualized
    max_drawdown: Decimal
    current_drawdown: Decimal
    drawdown_days: int
    tail_ratio: Optional[Decimal]
    ulcer_index: Optional[Decimal]
    gain_to_pain: Optional[Decimal]  # Sum(returns) / |Sum(negative returns)|
    confidence_level: str  # "HIGH", "MEDIUM", "LOW"
    trading_days: int  # Number of days in calculation


@dataclass(frozen=True)
class PeriodReturns:
    """Returns for standard periods (MTD, QTD, YTD, etc.)."""
    daily: Optional[Decimal]  # Latest day return
    week: Optional[Decimal]   # 5-day return
    mtd: Optional[Decimal]
    qtd: Optional[Decimal]
    ytd: Optional[Decimal]
    one_year: Optional[Decimal]
    three_year: Optional[Decimal]
    five_year: Optional[Decimal]
    inception: Decimal
    inception_annualized: Optional[Decimal]


# ═══════════════════════════════════════════════════════════════════════════════
# Position & Trade Contracts
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class PositionData:
    """Position for report display."""
    symbol: str
    underlying: str
    description: str  # Full company name
    asset_class: str  # STK, OPT, FUT, FOP, ETF
    quantity: Decimal
    mark_price: Decimal
    position_value: Decimal
    cost_basis: Optional[Decimal]
    weight_pct: Decimal  # % of NAV
    unrealized_pnl: Decimal
    position_pnl_pct: Optional[Decimal]  # P/L vs cost basis
    contribution_pct: Optional[Decimal]  # Contribution to portfolio return
    holding_days: Optional[int]
    sector: str
    industry: str
    # Option-specific fields
    strike: Optional[Decimal] = None
    expiry: Optional[date] = None
    put_call: Optional[str] = None  # "C" or "P"
    multiplier: int = 1


@dataclass(frozen=True)
class TradeData:
    """Trade record for analysis."""
    trade_id: str
    trade_date: date
    symbol: str
    underlying: str
    asset_class: str
    side: str  # "BUY" or "SELL"
    quantity: Decimal
    price: Decimal
    commission: Decimal
    net_cash: Decimal
    realized_pnl: Optional[Decimal]
    # Option fields
    strike: Optional[Decimal] = None
    expiry: Optional[date] = None
    put_call: Optional[str] = None


# ═══════════════════════════════════════════════════════════════════════════════
# Benchmark & Greeks Contracts
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class BenchmarkComparison:
    """Benchmark performance comparison."""
    ticker: str
    name: str
    return_pct: Decimal
    return_annualized: Optional[Decimal]
    volatility: Optional[Decimal]
    sharpe: Optional[Decimal]
    max_drawdown: Decimal
    correlation: Optional[Decimal]
    beta: Optional[Decimal]
    alpha: Optional[Decimal]  # Excess return vs benchmark
    # For composite benchmarks
    is_composite: bool = False
    weights: Optional[Dict[str, Decimal]] = None


@dataclass(frozen=True)
class GreeksData:
    """Portfolio-level options Greeks."""
    delta: Decimal
    gamma: Decimal
    theta: Decimal
    vega: Decimal
    # As % of NAV
    delta_pct: Decimal
    gamma_pct: Decimal
    theta_pct: Decimal
    vega_pct: Decimal
    # Metadata
    options_count: int
    options_notional: Decimal


@dataclass(frozen=True)
class StressTestResult:
    """Single stress test scenario result."""
    scenario_name: str
    description: str
    spy_shock_pct: Decimal
    vix_shock_pct: Decimal
    estimated_pnl_pct: Decimal  # As % of NAV
    confidence: str  # "HIGH", "MEDIUM", "LOW"


# ═══════════════════════════════════════════════════════════════════════════════
# Trading Statistics
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class ClosedTradeCycle:
    """A fully closed position within the report period.

    Tracks positions that existed at period start and closed (qty=0) by period end.
    P/L is YTD-based: cost basis from period start snapshot, proceeds from sells.

    Only fully closed positions are counted for win/loss statistics.
    Partial trims don't create a ClosedTradeCycle until position fully closes.
    """
    symbol: str
    asset_class: str
    close_date: date         # Date position went to 0
    holding_days: int        # From first open to close
    cost_basis: Decimal      # Position value at period start
    proceeds: Decimal        # Sum of all sell proceeds in period
    realized_pnl: Decimal    # proceeds - cost_basis
    realized_pnl_pct: Decimal  # P/L as % of cost_basis
    is_winner: bool          # realized_pnl > 0


@dataclass(frozen=True)
class TradingStats:
    """Trading activity statistics.

    Win/loss stats are based on ClosedTradeCycle (fully closed positions >= $150),
    not individual trade executions. Trims and fractional shares excluded from
    win/loss but included in realized P/L.
    """
    total_trades: int          # All trade executions in period
    winning_trades: int        # Closed positions with profit (>= $150)
    losing_trades: int         # Closed positions with loss (>= $150)
    win_rate: Optional[Decimal]  # winners / (winners + losers)
    avg_win_pct: Optional[Decimal]   # Avg winner P/L % (not $)
    avg_loss_pct: Optional[Decimal]  # Avg loser P/L % (not $)
    profit_factor: Optional[Decimal]  # Gross profit / gross loss
    total_realized_pnl: Decimal
    total_unrealized_pnl: Decimal
    total_commissions: Decimal
    turnover_pct: Optional[Decimal]  # Turnover as % of NAV
    # By asset class
    trades_by_class: Dict[str, int]
    pnl_by_class: Dict[str, Decimal]
    # Closed trade cycles for detailed analysis
    closed_cycles: Tuple['ClosedTradeCycle', ...] = ()
    # Trade type breakdown
    opening_trades: int = 0        # BUY trades opening new positions
    closing_trades: int = 0        # SELL trades fully closing positions
    trim_trades: int = 0           # SELL trades partially reducing positions
    fractional_trades: int = 0     # Dividend reinvestment sells (< 1 share)
    # P/L breakdown by type
    closed_pnl: Decimal = Decimal('0')     # P/L from fully closed positions
    trim_pnl: Decimal = Decimal('0')       # P/L from partial trims


@dataclass(frozen=True)
class ContributorData:
    """Top winner/loser for contribution display."""
    symbol: str
    contribution_pct: Decimal


@dataclass(frozen=True)
class MonthlyReturn:
    """Single month return."""
    year: int
    month: int
    return_pct: Decimal


@dataclass(frozen=True)
class StrategyContribution:
    """Strategy contribution to fund return."""
    account_name: str
    weight_pct: Decimal
    twr_pct: Decimal
    contribution_pct: Decimal


# ═══════════════════════════════════════════════════════════════════════════════
# Weekly Activity Contracts
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class PositionActivity:
    """Single position activity record for weekly activity section.

    Tracks positions that were NEW, CLOSED, ROUND-TRIP, or REBALANCED during the period.
    Excludes DRIP trades (fractional reinvestment).
    """
    symbol: str
    asset_class: str
    start_qty: Decimal          # Qty at period start (0 if new)
    end_qty: Decimal            # Qty at period end (0 if closed)
    bought_qty: Decimal         # Total bought during period
    sold_qty: Decimal           # Total sold during period
    end_value: Optional[Decimal]  # Value at period end (None if closed)
    realized_pnl: Optional[Decimal]  # P/L if closed
    activity_type: str          # NEW, CLOSED, ROUND-TRIP, REBALANCED
    # Option-specific fields
    strike: Optional[Decimal] = None
    expiry: Optional[date] = None
    put_call: Optional[str] = None  # "C" or "P"


@dataclass(frozen=True)
class WeeklyActivity:
    """Weekly position activity for an account.

    Shows what was opened, closed, or rebalanced during the report period.
    Excludes DRIP trades. Used for weekly/monthly reports.
    """
    new_positions: Tuple[PositionActivity, ...]       # Opened during period
    closed_positions: Tuple[PositionActivity, ...]    # Closed during period
    round_trips: Tuple[PositionActivity, ...]         # Opened AND closed in period
    rebalanced_positions: Tuple[PositionActivity, ...]  # Qty changed but still held


# ═══════════════════════════════════════════════════════════════════════════════
# Report Data Contracts (Top-Level)
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class AccountReportData:
    """Complete data for a single account in the report."""
    account_id: str
    account_name: str
    metrics: PerformanceMetrics
    period_returns: PeriodReturns
    positions: Tuple[PositionData, ...]
    sector_allocation: Dict[str, Decimal]
    asset_allocation: Dict[str, Decimal]
    trading_stats: TradingStats
    # P/L breakdown
    realized_pnl_pct: Decimal
    unrealized_pnl_pct: Decimal
    total_pnl_pct: Decimal
    # Exposure
    long_exposure_pct: Decimal
    short_exposure_pct: Decimal
    cash_pct: Decimal
    # Top contributors
    top_winners: Tuple[ContributorData, ...]
    top_losers: Tuple[ContributorData, ...]
    # Chart data
    equity_curve: Tuple[Tuple[date, Decimal], ...] = ()
    drawdown_curve: Tuple[Tuple[date, Decimal], ...] = ()
    # Optional
    greeks: Optional[GreeksData] = None
    stress_tests: Tuple[StressTestResult, ...] = ()
    # Weekly activity (for weekly/monthly reports)
    weekly_activity: Optional['WeeklyActivity'] = None


@dataclass(frozen=True)
class ReportData:
    """Complete report data structure - passed to presentation layer."""
    # Report metadata
    start_date: date
    end_date: date
    fund_name: str
    generated_at: str  # ISO timestamp
    report_version: str

    # Consolidated metrics
    metrics: PerformanceMetrics
    period_returns: PeriodReturns

    # Benchmarks
    benchmarks: Dict[str, BenchmarkComparison]
    benchmark_period_returns: Dict[str, PeriodReturns]  # Per-benchmark period returns

    # Strategy contribution (account breakdown)
    strategy_contributions: Tuple[StrategyContribution, ...]

    # Individual accounts
    accounts: Tuple[AccountReportData, ...]

    # Consolidated positions & allocations
    positions: Tuple[PositionData, ...]
    sector_allocation: Dict[str, Decimal]
    asset_allocation: Dict[str, Decimal]

    # Trading stats (consolidated)
    trading_stats: TradingStats

    # Portfolio-level exposure (calculated from actual $ values)
    long_exposure_pct: Decimal = Decimal('0')
    short_exposure_pct: Decimal = Decimal('0')
    cash_pct: Decimal = Decimal('0')

    # Options Greeks (consolidated)
    greeks: Optional[GreeksData] = None

    # Stress tests
    stress_tests: Tuple[StressTestResult, ...] = ()

    # Monthly returns heatmap
    monthly_returns: Tuple[MonthlyReturn, ...] = ()
    benchmark_monthly_returns: Dict[str, Tuple[MonthlyReturn, ...]] = None

    # Chart paths (for PDF - paths to generated PNG files)
    chart_paths: Tuple[str, ...] = ()

    # Chart data (for PDF - raw data)
    equity_curve: Tuple[Tuple[date, Decimal], ...] = ()
    drawdown_curve: Tuple[Tuple[date, Decimal], ...] = ()
