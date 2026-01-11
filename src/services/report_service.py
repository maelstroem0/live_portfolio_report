"""
Report service - Orchestrates report data assembly.

This is the main orchestration layer that replaces the business logic
previously embedded in cli.py:pdf_report (680 lines).
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
import logging

import pandas as pd
from sqlalchemy.orm import Session

from ..core.config import REPORT_VERSION, get_config
from ..core.contracts import (
    AccountHistory,
    PerformanceMetrics,
    PositionData,
    BenchmarkComparison,
    ReportData,
    AccountReportData,
    PeriodReturns,
    TradingStats,
    GreeksData,
    StressTestResult,
    ContributorData,
    MonthlyReturn,
    StrategyContribution,
    WeeklyActivity,
    PositionActivity,
)
from ..data.repositories import (
    AccountRepository,
    SnapshotRepository,
    TradeRepository,
    PositionRepository,
    calculate_holding_days,
)
from ..data.models import DailyPnlBreakdown, FifoPnlSummary, DailyPositionSnapshot, Trade, Position
from .performance import PerformanceService
from .benchmarks import BenchmarkService
from .enrichment import EnrichmentService
from .greeks import GreeksService
from .trade_cycles import TradeCycleService

logger = logging.getLogger(__name__)


class ReportService:
    """
    Orchestrates complete report data assembly.

    This service coordinates all data gathering, enrichment, and calculation
    to produce a complete ReportData contract for the presentation layer.
    """

    def __init__(
        self,
        session: Session,
        performance_svc: PerformanceService = None,
        benchmark_svc: BenchmarkService = None,
        enrichment_svc: EnrichmentService = None,
        greeks_svc: GreeksService = None
    ):
        self.session = session
        self.perf_svc = performance_svc or PerformanceService()
        self.bench_svc = benchmark_svc or BenchmarkService()
        self.enrich_svc = enrichment_svc or EnrichmentService()
        self.greeks_svc = greeks_svc or GreeksService()

        # Repositories
        self.account_repo = AccountRepository(session)
        self.snapshot_repo = SnapshotRepository(session)
        self.trade_repo = TradeRepository(session)
        self.position_repo = PositionRepository(session)

        # Trade cycle service for win/loss stats
        self.cycle_svc = TradeCycleService(session)

    def build_report(
        self,
        start_date: date,
        end_date: date,
        fund_name: str = "My Fund"
    ) -> ReportData:
        """
        Build complete report data.

        This single entry point replaces 680+ lines in cli.py:pdf_report.

        Args:
            start_date: Report start date
            end_date: Report end date
            fund_name: Display name for the fund

        Returns:
            Complete ReportData contract ready for presentation layer
        """
        logger.info(f"Building report {fund_name} from {start_date} to {end_date}")

        # 1. Get all accounts and sort by defined order (Algo first, Options second)
        from ..core.reference_data import get_account_sort_key
        accounts = self.account_repo.get_all()
        if not accounts:
            raise ValueError("No accounts found in database")
        accounts = sorted(accounts, key=lambda a: get_account_sort_key(a.account_id))

        # 2. Build account histories and report data
        account_histories: List[AccountHistory] = []
        account_reports: List[AccountReportData] = []
        account_nav_start: Dict[str, Decimal] = {}
        account_nav_end: Dict[str, Decimal] = {}

        for account in accounts:
            history = self.snapshot_repo.get_account_history(
                account.id,
                account.account_id,
                start_date,
                end_date
            )

            if not history.dates:
                logger.warning(f"No data for account {account.account_id}")
                continue

            account_histories.append(history)
            account_nav_start[account.account_id] = history.navs[0] if history.navs else Decimal('0')
            account_nav_end[account.account_id] = history.navs[-1] if history.navs else Decimal('0')

            # Build account-level report
            account_report = self._build_account_report(
                account, history, start_date, end_date
            )
            account_reports.append(account_report)

        if not account_histories:
            raise ValueError(f"No data found for date range {start_date} to {end_date}")

        # 3. Consolidate accounts
        consolidated_history = self.perf_svc.consolidate_histories(account_histories)

        # 4. Calculate consolidated metrics
        metrics = self.perf_svc.calculate_metrics(consolidated_history)
        period_returns = self._calculate_period_returns(consolidated_history)

        # 5. Fetch and compare benchmarks
        benchmarks_df = self.bench_svc.fetch_all_benchmarks(start_date, end_date)
        benchmarks = self.bench_svc.compare_to_portfolio(consolidated_history, benchmarks_df)

        # 5b. Calculate benchmark period returns
        benchmark_period_returns = self._calculate_benchmark_period_returns(benchmarks_df, start_date, end_date)

        # 5c. Calculate benchmark monthly returns
        benchmark_monthly_returns = self._calculate_benchmark_monthly_returns(benchmarks_df)

        # 6. Get consolidated positions with YTD contribution
        positions = self._get_consolidated_positions_with_contribution(
            accounts, start_date, end_date, consolidated_history
        )

        # 7. Calculate sector/asset allocation
        sector_allocation = self._calculate_sector_allocation(positions)
        asset_allocation = self._calculate_asset_allocation(positions)

        # 8. Calculate trading stats
        trading_stats = self._calculate_consolidated_trading_stats(accounts, start_date, end_date)

        # 9. Calculate Greeks if we have options
        greeks = None
        stress_tests = ()
        option_positions = [p for p in positions if p.asset_class in ('OPT', 'FOP')]
        if option_positions:
            nav = consolidated_history.navs[-1] if consolidated_history.navs else Decimal('0')
            position_dicts = [self._position_to_dict(p) for p in positions]
            greeks, _ = self.greeks_svc.calculate_portfolio_greeks(position_dicts, nav)
            if greeks:
                options_value = sum(abs(p.position_value) for p in option_positions)
                stress_tests = self.greeks_svc.calculate_stress_tests(
                    greeks,
                    [self._position_to_dict(p) for p in positions if p.asset_class == 'STK'],
                    nav,
                    options_value
                )

        # 10. Build equity/drawdown curves
        equity_curve = self._build_equity_curve(consolidated_history)
        drawdown_curve = self._build_drawdown_curve(consolidated_history)

        # 11. Calculate strategy contributions
        strategy_contributions = self._calculate_strategy_contributions(
            account_reports, account_nav_start, account_nav_end, consolidated_history
        )

        # 12. Calculate monthly returns
        monthly_returns = self._calculate_monthly_returns(consolidated_history)

        # 13. Calculate portfolio-level exposure (NAV-weighted from accounts)
        port_long, port_short, port_cash = self._calculate_portfolio_exposure(
            account_reports, account_nav_end
        )

        return ReportData(
            start_date=start_date,
            end_date=end_date,
            fund_name=fund_name,
            generated_at=datetime.now().isoformat(),
            report_version=REPORT_VERSION,
            metrics=metrics,
            period_returns=period_returns,
            benchmarks=benchmarks,
            benchmark_period_returns=benchmark_period_returns,
            strategy_contributions=tuple(strategy_contributions),
            accounts=tuple(account_reports),
            positions=tuple(positions),
            sector_allocation=sector_allocation,
            asset_allocation=asset_allocation,
            long_exposure_pct=port_long,
            short_exposure_pct=port_short,
            cash_pct=port_cash,
            trading_stats=trading_stats,
            greeks=greeks,
            stress_tests=stress_tests,
            monthly_returns=tuple(monthly_returns),
            benchmark_monthly_returns=benchmark_monthly_returns,
            chart_paths=(),  # Filled by chart generator later
            equity_curve=equity_curve,
            drawdown_curve=drawdown_curve
        )

    def _calculate_period_returns(self, history: AccountHistory) -> PeriodReturns:
        """Calculate period returns with daily/week additions."""
        base_returns = self.perf_svc.calculate_period_returns(history)

        # Calculate daily and weekly returns (TWR-adjusted for cash flows)
        navs = [float(n) for n in history.navs]
        cash_flows = [float(cf) for cf in history.cash_flows]
        daily = None
        week = None

        if len(navs) >= 2:
            # Daily = last day return, adjusted for cash flow
            adj_begin = navs[-2] + cash_flows[-1]
            if adj_begin > 0:
                daily = Decimal(str(navs[-1] / adj_begin - 1))

        if len(navs) >= 6:
            # Week = compound last 5 days of TWR
            week_twr = 1.0
            for i in range(-5, 0):
                adj_begin = navs[i-1] + cash_flows[i]
                if adj_begin > 0:
                    week_twr *= (navs[i] / adj_begin)
            week = Decimal(str(week_twr - 1))
        elif len(navs) >= 2:
            # If less than 5 days, compound all available days
            week_twr = 1.0
            for i in range(1, len(navs)):
                adj_begin = navs[i-1] + cash_flows[i]
                if adj_begin > 0:
                    week_twr *= (navs[i] / adj_begin)
            week = Decimal(str(week_twr - 1))

        return PeriodReturns(
            daily=daily,
            week=week,
            mtd=base_returns.mtd,
            qtd=base_returns.qtd,
            ytd=base_returns.ytd,
            one_year=base_returns.one_year,
            three_year=base_returns.three_year,
            five_year=base_returns.five_year,
            inception=base_returns.inception,
            inception_annualized=base_returns.inception_annualized
        )

    def _calculate_benchmark_period_returns(
        self,
        benchmarks_data: Dict[str, pd.DataFrame],
        start_date: date,
        end_date: date
    ) -> Dict[str, PeriodReturns]:
        """Calculate period returns for each benchmark using return compounding.

        Matches old calculate_benchmark_period_returns: compounds daily returns
        rather than price-based calculations.

        Args:
            benchmarks_data: Dict mapping symbol -> DataFrame with 'date', 'close', 'return' columns
        """
        result = {}
        if benchmarks_data is None or not benchmarks_data:
            return result

        for ticker, df in benchmarks_data.items():
            if ticker not in ('SPY', 'QQQ', 'ACWI', 'COMP'):
                continue

            if df is None or df.empty:
                continue

            df = df.copy()
            # Ensure date column is date type
            if 'date' in df.columns and not isinstance(df['date'].iloc[0], date):
                df['date'] = pd.to_datetime(df['date']).dt.date

            df = df.sort_values('date').reset_index(drop=True)

            # Must have 'return' column (from pct_change)
            if 'return' not in df.columns or len(df) < 1:
                continue

            # Daily return = most recent return
            daily = Decimal(str(df['return'].iloc[-1])) if pd.notna(df['return'].iloc[-1]) else None

            # Week = compound last 5 trading days of returns
            week_data = df.tail(5)
            week_compound = float((1 + week_data['return'].fillna(0)).prod() - 1)
            week = Decimal(str(week_compound))

            # MTD - from first of month
            as_of = end_date
            month_start = as_of.replace(day=1)
            mtd_data = df[df['date'] >= month_start]
            mtd = Decimal(str((1 + mtd_data['return'].fillna(0)).prod() - 1)) if len(mtd_data) > 0 else Decimal('0')

            # QTD - from start of quarter
            q_month = ((as_of.month - 1) // 3) * 3 + 1
            quarter_start = as_of.replace(month=q_month, day=1)
            qtd_data = df[df['date'] >= quarter_start]
            qtd = Decimal(str((1 + qtd_data['return'].fillna(0)).prod() - 1)) if len(qtd_data) > 0 else Decimal('0')

            # YTD - from Jan 1
            year_start = as_of.replace(month=1, day=1)
            ytd_data = df[df['date'] >= year_start]
            ytd = Decimal(str((1 + ytd_data['return'].fillna(0)).prod() - 1)) if len(ytd_data) > 0 else Decimal('0')

            # Full inception = compound all returns
            inception = Decimal(str((1 + df['return'].fillna(0)).prod() - 1))

            result[ticker] = PeriodReturns(
                daily=daily,
                week=week,
                mtd=mtd,
                qtd=qtd,
                ytd=ytd,
                one_year=None,
                three_year=None,
                five_year=None,
                inception=inception,
                inception_annualized=None
            )

        return result

    def _calculate_benchmark_monthly_returns(
        self,
        benchmarks_data: Dict[str, pd.DataFrame]
    ) -> Dict[str, Tuple[MonthlyReturn, ...]]:
        """Calculate monthly returns for each benchmark.

        Compounds daily returns within each year/month, matching old cli.py logic.
        Works for partial months (unlike month-end resampling).

        Args:
            benchmarks_data: Dict mapping symbol -> DataFrame with 'date', 'close', 'return' columns
        """
        result = {}
        if benchmarks_data is None or not benchmarks_data:
            return result

        for ticker, df in benchmarks_data.items():
            if ticker not in ('SPY', 'QQQ', 'ACWI', 'COMP'):
                continue

            if df is None or df.empty or 'return' not in df.columns:
                continue

            b_df = df.copy()
            b_df['date'] = pd.to_datetime(b_df['date'])
            b_df['year'] = b_df['date'].dt.year
            b_df['month'] = b_df['date'].dt.month

            returns = []
            for year in sorted(b_df['year'].unique()):
                year_data = b_df[b_df['year'] == year]
                for month in sorted(year_data['month'].unique()):
                    month_data = year_data[year_data['month'] == month]
                    # Compound daily returns for this month
                    monthly_ret = float((1 + month_data['return'].fillna(0)).prod() - 1)
                    returns.append(MonthlyReturn(
                        year=int(year),
                        month=int(month),
                        return_pct=Decimal(str(monthly_ret))
                    ))

            result[ticker] = tuple(returns)

        return result

    def _calculate_monthly_returns(self, history: AccountHistory) -> List[MonthlyReturn]:
        """Calculate monthly returns from account history.

        Compounds daily TWR returns within each year/month, matching old cli.py logic.
        Works for partial months (unlike month-end resampling).
        """
        if not history.navs or len(history.navs) < 2:
            return []

        dates = list(history.dates)
        navs = [float(n) for n in history.navs]
        cash_flows = [float(cf) for cf in history.cash_flows]

        # Calculate daily TWR returns
        daily_returns = []
        for i in range(1, len(navs)):
            adj_begin = navs[i-1] + cash_flows[i]
            if adj_begin > 0:
                daily_returns.append((navs[i] / adj_begin) - 1)
            else:
                daily_returns.append(0.0)

        # Build dataframe for grouping
        df_returns = pd.DataFrame({'date': dates[1:], 'return': daily_returns})
        df_returns['date'] = pd.to_datetime(df_returns['date'])
        df_returns['year'] = df_returns['date'].dt.year
        df_returns['month'] = df_returns['date'].dt.month

        returns = []
        for year in sorted(df_returns['year'].unique()):
            year_data = df_returns[df_returns['year'] == year]
            for month in sorted(year_data['month'].unique()):
                month_data = year_data[year_data['month'] == month]
                # Compound daily returns for this month
                monthly_ret = float((1 + month_data['return']).prod() - 1)
                returns.append(MonthlyReturn(
                    year=int(year),
                    month=int(month),
                    return_pct=Decimal(str(monthly_ret))
                ))

        return returns

    def _calculate_strategy_contributions(
        self,
        account_reports: List[AccountReportData],
        nav_start: Dict[str, Decimal],
        nav_end: Dict[str, Decimal],
        consolidated_history: AccountHistory
    ) -> List[StrategyContribution]:
        """Calculate each strategy's contribution to overall return.

        OLD report sorted by TWR descending (best performer first).
        """
        total_nav_start = sum(nav_start.values())
        total_nav_end = sum(nav_end.values())

        if total_nav_start == 0:
            return []

        contributions = []
        for acc in account_reports:
            acct_nav_start = float(nav_start.get(acc.account_id, 0))
            acct_nav_end = float(nav_end.get(acc.account_id, 0))

            if acct_nav_start == 0:
                continue

            weight = acct_nav_start / float(total_nav_start)
            twr = float(acc.metrics.twr)
            contribution = weight * twr

            contributions.append(StrategyContribution(
                account_name=acc.account_name,
                weight_pct=Decimal(str(weight * 100)),
                twr_pct=Decimal(str(twr * 100)),
                contribution_pct=Decimal(str(contribution * 100))
            ))

        # Sort by TWR descending (best performer first) to match OLD report
        contributions.sort(key=lambda x: float(x.twr_pct), reverse=True)

        return contributions

    def _build_account_report(
        self,
        account,
        history: AccountHistory,
        start_date: date,
        end_date: date
    ) -> AccountReportData:
        """Build report data for a single account."""
        # Metrics
        metrics = self.perf_svc.calculate_metrics(history)
        period_returns = self._calculate_period_returns(history)

        # Positions with YTD contribution calculation
        positions = self._get_account_positions_with_contribution(
            account.id, start_date, end_date, history
        )

        # Allocations
        sector_allocation = self._calculate_sector_allocation(positions)
        asset_allocation = self._calculate_asset_allocation(positions)

        # Trading stats with unrealized P/L and turnover
        trading_stats = self._calculate_account_trading_stats(
            account.id, start_date, end_date, positions, history
        )

        # P/L breakdown (uses FIFO data from Activity Statement if available)
        realized_pnl_pct, unrealized_pnl_pct, total_pnl_pct = self._calculate_pnl_breakdown(
            trading_stats, positions, history,
            account_id=account.id, end_date=end_date
        )

        # Exposure breakdown
        long_exposure, short_exposure, cash_pct = self._calculate_exposure_breakdown(positions)

        # Top winners/losers
        top_winners, top_losers = self._calculate_top_contributors(positions)

        # Greeks (account-level)
        greeks = None
        stress_tests = ()
        option_positions = [p for p in positions if p.asset_class in ('OPT', 'FOP')]
        if option_positions:
            nav = history.navs[-1] if history.navs else Decimal('0')
            position_dicts = [self._position_to_dict(p) for p in positions]
            greeks, _ = self.greeks_svc.calculate_portfolio_greeks(position_dicts, nav)
            if greeks:
                options_value = sum(abs(p.position_value) for p in option_positions)
                stress_tests = self.greeks_svc.calculate_stress_tests(
                    greeks,
                    [self._position_to_dict(p) for p in positions if p.asset_class == 'STK'],
                    nav,
                    options_value
                )

        # Build chart data for account
        equity_curve = self._build_equity_curve(history)
        drawdown_curve = self._build_drawdown_curve(history)

        # Calculate weekly activity
        weekly_activity = self._calculate_weekly_activity(account.id, start_date, end_date)

        return AccountReportData(
            account_id=account.account_id,
            account_name=account.name,
            metrics=metrics,
            period_returns=period_returns,
            positions=tuple(positions),
            sector_allocation=sector_allocation,
            asset_allocation=asset_allocation,
            trading_stats=trading_stats,
            realized_pnl_pct=realized_pnl_pct,
            unrealized_pnl_pct=unrealized_pnl_pct,
            total_pnl_pct=total_pnl_pct,
            long_exposure_pct=long_exposure,
            short_exposure_pct=short_exposure,
            cash_pct=cash_pct,
            top_winners=tuple(top_winners),
            top_losers=tuple(top_losers),
            equity_curve=equity_curve,
            drawdown_curve=drawdown_curve,
            greeks=greeks,
            stress_tests=stress_tests,
            weekly_activity=weekly_activity
        )

    def _get_account_positions_with_contribution(
        self,
        account_id: int,
        start_date: date,
        end_date: date,
        history: AccountHistory
    ) -> List[PositionData]:
        """Get enriched positions with YTD P/L and contribution.

        HYBRID APPROACH:
        - Unrealized = simple position value change (end - start)
        - P/L % = price return (end_price/start_price - 1)
        - Contribution = unrealized $ / NAV at start

        Realized P/L is calculated separately from trades (not positions).
        Note: Unrealized + Realized won't sum to Total P/L exactly, but each
        number is intuitive and matches how investors think about P/L.
        """
        # Get positions at end date
        positions_end = self._get_account_positions(account_id, end_date)

        # Get positions at start date for YTD comparison
        positions_start = self.position_repo.get_latest_positions(account_id, start_date)
        start_lookup = {p.symbol: p for p in positions_start}

        nav_start = float(history.navs[0]) if history.navs else 1.0

        enhanced_positions = []
        for p in positions_end:
            pos_val_end = float(p.position_value)
            start_pos = start_lookup.get(p.symbol)
            cost_basis = float(p.cost_basis or 0)

            if start_pos and float(start_pos.position_value or 0) > 0:
                # Existing position
                pos_val_start = float(start_pos.position_value)
                start_qty = float(start_pos.quantity or 0)
                end_qty = float(p.quantity or 0)

                # P/L % based on PRICE change (not value change)
                # This shows the investment return, not the effect of adding/removing shares
                if start_qty > 0 and end_qty > 0:
                    start_price = pos_val_start / start_qty
                    end_price = pos_val_end / end_qty
                    price_return = (end_price / start_price - 1)
                    ytd_pnl_pct = Decimal(str(price_return * 100))
                else:
                    price_return = 0
                    ytd_pnl_pct = Decimal('0')

                # CTRB = weight_at_start × price_return
                # This shows contribution from price movement of original position
                # Note: Sum of CTRBs won't equal Unrealized P/L % when positions change size
                weight_start = pos_val_start / nav_start if nav_start > 0 else 0
                contribution_pct = Decimal(str(weight_start * price_return * 100))

                # Unrealized P/L $ = full value change (for totals)
                ytd_pnl = pos_val_end - pos_val_start
            else:
                # New position: P/L vs cost basis
                ytd_pnl = pos_val_end - cost_basis if cost_basis > 0 else 0
                ytd_pnl_pct = Decimal(str(ytd_pnl / cost_basis * 100)) if cost_basis > 0 else Decimal('0')
                contribution_pct = Decimal(str(ytd_pnl / nav_start * 100)) if nav_start > 0 else Decimal('0')

            enhanced_positions.append(PositionData(
                symbol=p.symbol,
                underlying=p.underlying,
                description=p.description,
                asset_class=p.asset_class,
                quantity=p.quantity,
                mark_price=p.mark_price,
                position_value=p.position_value,
                cost_basis=p.cost_basis,
                weight_pct=p.weight_pct,
                unrealized_pnl=Decimal(str(ytd_pnl)),  # Now stores YTD P/L
                position_pnl_pct=ytd_pnl_pct,  # Now YTD P/L %
                contribution_pct=contribution_pct,  # Now YTD contribution
                holding_days=p.holding_days,
                sector=p.sector,
                industry=p.industry,
                strike=p.strike,
                expiry=p.expiry,
                put_call=p.put_call,
                multiplier=p.multiplier
            ))

        return enhanced_positions

    def _get_account_positions(
        self,
        account_id: int,
        as_of_date: date
    ) -> List[PositionData]:
        """Get enriched positions for an account."""
        # Get raw positions
        raw_positions = self.position_repo.get_latest_positions(account_id, as_of_date)

        if not raw_positions:
            return []

        # Get actual position date (may differ from as_of_date if no data on that day)
        position_date = raw_positions[0].report_date

        # Build enrichment lookups - need to track asset_class for proper futures/options handling
        symbol_asset_class = {}
        for p in raw_positions:
            underlying = p.underlying_symbol or p.symbol
            if underlying and p.asset_class != 'CASH':
                # Use the asset_class to help with sector lookup (FUT/FOP for futures)
                symbol_asset_class[underlying] = p.asset_class

        # Sector/industry lookup - pass asset_class to enrichment service
        sector_lookup = {}
        industry_lookup = {}
        for symbol, asset_class in symbol_asset_class.items():
            sector, industry = self.enrich_svc.get_sector(symbol, asset_class)
            sector_lookup[symbol] = sector
            industry_lookup[symbol] = industry

        # Holding days lookup
        holding_days_lookup = {}
        for p in raw_positions:
            if p.asset_class != 'CASH':
                days = calculate_holding_days(
                    self.session, account_id, p.symbol, as_of_date
                )
                holding_days_lookup[p.symbol] = days

        # Convert to contracts using actual position date
        return self.position_repo.get_position_data(
            account_id,
            position_date,
            sector_lookup,
            industry_lookup,
            holding_days_lookup
        )

    def _get_consolidated_positions(
        self,
        accounts: list,
        as_of_date: date
    ) -> List[PositionData]:
        """Get all positions across accounts."""
        all_positions = []
        for account in accounts:
            positions = self._get_account_positions(account.id, as_of_date)
            all_positions.extend(positions)
        return all_positions

    def _get_consolidated_positions_with_contribution(
        self,
        accounts: list,
        start_date: date,
        end_date: date,
        consolidated_history: AccountHistory
    ) -> List[PositionData]:
        """Get all positions with YTD contribution calculated."""
        all_positions = []
        for account in accounts:
            history = self.snapshot_repo.get_account_history(
                account.id, account.account_id,
                start_date,
                end_date
            )
            positions = self._get_account_positions_with_contribution(
                account.id, start_date, end_date, history
            )
            all_positions.extend(positions)
        return all_positions

    def _calculate_sector_allocation(
        self,
        positions: List[PositionData]
    ) -> Dict[str, Decimal]:
        """Calculate sector allocation from positions."""
        allocation: Dict[str, Decimal] = {}
        for p in positions:
            if p.asset_class == 'CASH':
                continue
            sector = p.sector or 'Unknown'
            allocation[sector] = allocation.get(sector, Decimal('0')) + p.weight_pct
        return dict(sorted(allocation.items(), key=lambda x: -x[1]))

    def _calculate_asset_allocation(
        self,
        positions: List[PositionData]
    ) -> Dict[str, Decimal]:
        """Calculate asset class allocation."""
        allocation: Dict[str, Decimal] = {}
        for p in positions:
            asset = p.asset_class or 'STK'
            allocation[asset] = allocation.get(asset, Decimal('0')) + p.weight_pct
        return dict(sorted(allocation.items(), key=lambda x: -x[1]))

    def _calculate_account_trading_stats(
        self,
        account_id: int,
        start_date: date,
        end_date: date,
        positions: List[PositionData],
        history: AccountHistory
    ) -> TradingStats:
        """Calculate trading stats using closed trade cycles for accurate win/loss."""
        # Use TradeCycleService for accurate win/loss based on closed positions
        cycle_stats = self.cycle_svc.calculate_trading_stats(account_id, start_date, end_date)

        # Calculate unrealized P/L from positions
        total_unrealized = sum(float(p.unrealized_pnl) for p in positions)

        # Calculate turnover as % of NAV
        nav = float(history.navs[-1]) if history.navs else 1.0
        turnover_value = sum(
            abs(float(t.quantity or 0) * float(t.price or 0))
            for t in self.trade_repo.get_trades(account_id, start_date, end_date)
        ) if nav > 0 else 0
        turnover_pct = Decimal(str(turnover_value / nav * 100)) if nav > 0 else None

        return TradingStats(
            total_trades=cycle_stats.total_trades,
            winning_trades=cycle_stats.winning_trades,
            losing_trades=cycle_stats.losing_trades,
            win_rate=cycle_stats.win_rate,
            avg_win_pct=cycle_stats.avg_win_pct,
            avg_loss_pct=cycle_stats.avg_loss_pct,
            profit_factor=cycle_stats.profit_factor,
            total_realized_pnl=cycle_stats.total_realized_pnl,
            total_unrealized_pnl=Decimal(str(total_unrealized)),
            total_commissions=cycle_stats.total_commissions,
            turnover_pct=turnover_pct,
            trades_by_class=cycle_stats.trades_by_class,
            pnl_by_class=cycle_stats.pnl_by_class,
            closed_cycles=cycle_stats.closed_cycles,
            opening_trades=cycle_stats.opening_trades,
            closing_trades=cycle_stats.closing_trades,
            trim_trades=cycle_stats.trim_trades,
            fractional_trades=cycle_stats.fractional_trades,
            closed_pnl=cycle_stats.closed_pnl,
            trim_pnl=cycle_stats.trim_pnl,
        )

    def _calculate_consolidated_trading_stats(
        self,
        accounts: list,
        start_date: date,
        end_date: date
    ) -> TradingStats:
        """Calculate trading stats across all accounts using closed cycles."""
        # Aggregate stats from TradeCycleService
        total_trades = 0
        total_winners = 0
        total_losers = 0
        total_realized = Decimal('0')
        total_unrealized = Decimal('0')
        total_commissions = Decimal('0')
        trades_by_class: Dict[str, int] = {}
        pnl_by_class: Dict[str, Decimal] = {}
        all_cycles = []
        all_win_pcts = []
        all_loss_pcts = []
        # Trade type breakdown
        total_opening = 0
        total_closing = 0
        total_trims = 0
        total_fractional = 0
        total_closed_pnl = Decimal('0')
        total_trim_pnl = Decimal('0')

        for account in accounts:
            stats = self.cycle_svc.calculate_trading_stats(
                account.id, start_date, end_date
            )
            total_trades += stats.total_trades
            total_winners += stats.winning_trades
            total_losers += stats.losing_trades
            total_realized += stats.total_realized_pnl
            total_commissions += stats.total_commissions
            all_cycles.extend(stats.closed_cycles)
            # Trade type breakdown
            total_opening += stats.opening_trades
            total_closing += stats.closing_trades
            total_trims += stats.trim_trades
            total_fractional += stats.fractional_trades
            total_closed_pnl += stats.closed_pnl
            total_trim_pnl += stats.trim_pnl

            # Collect win/loss percentages for averaging
            for c in stats.closed_cycles:
                if c.is_winner:
                    all_win_pcts.append(float(c.realized_pnl_pct))
                else:
                    all_loss_pcts.append(float(c.realized_pnl_pct))

            for cls, count in stats.trades_by_class.items():
                trades_by_class[cls] = trades_by_class.get(cls, 0) + count
            for cls, pnl in stats.pnl_by_class.items():
                pnl_by_class[cls] = pnl_by_class.get(cls, Decimal('0')) + pnl

        # Calculate derived stats
        closing_trades = total_winners + total_losers
        win_rate = Decimal(str(total_winners / closing_trades)) if closing_trades > 0 else None

        avg_win_pct = Decimal(str(sum(all_win_pcts) / len(all_win_pcts))) if all_win_pcts else None
        avg_loss_pct = Decimal(str(sum(all_loss_pcts) / len(all_loss_pcts))) if all_loss_pcts else None

        # Profit factor from all cycles
        gross_profit = sum(float(c.realized_pnl) for c in all_cycles if c.is_winner)
        gross_loss = abs(sum(float(c.realized_pnl) for c in all_cycles if not c.is_winner))
        profit_factor = Decimal(str(gross_profit / gross_loss)) if gross_loss > 0 else None

        return TradingStats(
            total_trades=total_trades,
            winning_trades=total_winners,
            losing_trades=total_losers,
            win_rate=win_rate,
            avg_win_pct=avg_win_pct,
            avg_loss_pct=avg_loss_pct,
            profit_factor=profit_factor,
            total_realized_pnl=total_realized,
            total_unrealized_pnl=total_unrealized,
            total_commissions=total_commissions,
            turnover_pct=None,
            trades_by_class=trades_by_class,
            pnl_by_class=pnl_by_class,
            closed_cycles=tuple(all_cycles),
            opening_trades=total_opening,
            closing_trades=total_closing,
            trim_trades=total_trims,
            fractional_trades=total_fractional,
            closed_pnl=total_closed_pnl,
            trim_pnl=total_trim_pnl,
        )

    def _calculate_pnl_breakdown(
        self,
        trading_stats: TradingStats,
        positions: List[PositionData],
        history: AccountHistory,
        account_id: int = None,
        end_date: date = None,
        start_date: date = None
    ) -> Tuple[Decimal, Decimal, Decimal]:
        """
        Calculate realized, unrealized, and total P/L for the PERIOD (YTD).

        HYBRID APPROACH (intuitive for investors):
        - Unrealized: Sum of position value changes (end - start) for open positions
        - Realized: From trades (closed_pnl + trim_pnl - commissions)
        - Total: NAV change adjusted for cash flows

        Note: Realized + Unrealized may not exactly equal Total because:
        - Dividends, interest, fees are in Total but not in Realized/Unrealized
        - This trade-off gives more intuitive individual numbers

        For accounts with no cash flows, Total P/L % ≈ TWR.
        """
        nav_start = float(history.navs[0]) if history.navs else 1.0
        nav_end = float(history.navs[-1]) if history.navs else 1.0

        # Calculate total period P/L from NAV change (adjusted for cash flows)
        if history.all_cash_flows:
            total_cash_flows = sum(amt for _, amt in history.all_cash_flows)
        else:
            total_cash_flows = sum(float(cf) for cf in history.cash_flows)
        period_pnl = (nav_end - nav_start) - total_cash_flows
        total_pct = Decimal(str(period_pnl / nav_start * 100)) if nav_start > 0 else Decimal('0')

        # Unrealized = sum of YTD P/L from positions still held
        unrealized = sum(
            float(p.unrealized_pnl)
            for p in positions
            if p.asset_class != 'CASH'
        )

        # HYBRID: Realized from trades (not Total - Unrealized)
        # This makes trim gains show up in realized immediately
        realized = (
            float(trading_stats.closed_pnl) +
            float(trading_stats.trim_pnl) -
            float(trading_stats.total_commissions)
        )

        realized_pct = Decimal(str(realized / nav_start * 100)) if nav_start > 0 else Decimal('0')
        unrealized_pct = Decimal(str(unrealized / nav_start * 100)) if nav_start > 0 else Decimal('0')

        logger.debug(f"P/L Breakdown (YTD HYBRID): Realized=${realized:,.2f} ({realized_pct:.2f}%), "
                   f"Unrealized=${unrealized:,.2f} ({unrealized_pct:.2f}%), "
                   f"Total=${period_pnl:,.2f} ({total_pct:.2f}%)")

        return realized_pct, unrealized_pct, total_pct

    def _get_fifo_pnl_summary(self, account_id: int, report_date: date) -> Optional[Dict]:
        """
        Get FIFO P/L totals from database (from Activity Statement import).

        Returns dict with 'realized' and 'unrealized' totals, or None if not available.
        """
        summaries = self.session.query(FifoPnlSummary).filter(
            FifoPnlSummary.account_id == account_id,
            FifoPnlSummary.report_date == report_date
        ).all()

        if not summaries:
            return None

        return {
            'realized': sum(float(s.realized_total or 0) for s in summaries),
            'unrealized': sum(float(s.unrealized_total or 0) for s in summaries),
        }

    def _get_daily_pnl_breakdown(self, account_id: int, report_date: date) -> Optional[Dict]:
        """
        Get complete P/L breakdown from database (from Activity Statement import).

        Returns dict with all P/L components matching IBKR's "Change in NAV" section.
        """
        breakdown = self.session.query(DailyPnlBreakdown).filter(
            DailyPnlBreakdown.account_id == account_id,
            DailyPnlBreakdown.report_date == report_date
        ).first()

        if not breakdown:
            return None

        return {
            'starting_value': float(breakdown.starting_value or 0),
            'ending_value': float(breakdown.ending_value or 0),
            'mtm_pnl': float(breakdown.mtm_pnl or 0),
            'dividends': float(breakdown.dividends or 0),
            'dividend_accrual_change': float(breakdown.dividend_accrual_change or 0),
            'withholding_tax': float(breakdown.withholding_tax or 0),
            'interest': float(breakdown.interest or 0),
            'interest_accrual_change': float(breakdown.interest_accrual_change or 0),
            'commissions': float(breakdown.commissions or 0),
            'other_fees': float(breakdown.other_fees or 0),
            'deposits_withdrawals': float(breakdown.deposits_withdrawals or 0),
            'twr_pct': float(breakdown.twr_pct or 0),
        }

    def _calculate_exposure_breakdown(
        self,
        positions: List[PositionData]
    ) -> Tuple[Decimal, Decimal, Decimal]:
        """Calculate long, short exposure and cash as % of NAV."""
        long_exposure = Decimal('0')
        short_exposure = Decimal('0')

        for p in positions:
            if float(p.quantity) >= 0:
                long_exposure += p.weight_pct
            else:
                short_exposure += abs(p.weight_pct)

        # Cash is 100% - total exposure
        total_exposure = long_exposure + short_exposure
        cash_pct = Decimal('100') - total_exposure
        if cash_pct < Decimal('0'):
            cash_pct = Decimal('0')

        return long_exposure, short_exposure, cash_pct

    def _calculate_portfolio_exposure(
        self,
        account_reports: List[AccountReportData],
        account_nav_end: Dict[str, Decimal]
    ) -> Tuple[Decimal, Decimal, Decimal]:
        """
        Calculate portfolio-level exposure from actual $ values.

        Uses position_value sums and total NAV for true exposure calculation.
        """
        total_nav = sum(account_nav_end.values())
        if total_nav == 0:
            return Decimal('0'), Decimal('0'), Decimal('100')

        # Sum actual position values across all accounts
        total_long = Decimal('0')
        total_short = Decimal('0')

        for acct in account_reports:
            for p in acct.positions:
                val = p.position_value
                if float(p.quantity) >= 0:
                    total_long += abs(val)
                else:
                    total_short += abs(val)

        # Calculate as % of total NAV
        long_pct = (total_long / total_nav) * 100
        short_pct = (total_short / total_nav) * 100
        cash_pct = Decimal('100') - long_pct - short_pct

        if cash_pct < Decimal('0'):
            cash_pct = Decimal('0')

        return long_pct, short_pct, cash_pct

    def _calculate_top_contributors(
        self,
        positions: List[PositionData]
    ) -> Tuple[List[ContributorData], List[ContributorData]]:
        """Calculate top 5 winners and losers by contribution."""
        # Sort by contribution
        sorted_by_contribution = sorted(
            [p for p in positions if p.contribution_pct is not None],
            key=lambda p: float(p.contribution_pct),
            reverse=True
        )

        # Top 5 winners (positive contribution)
        winners = [
            ContributorData(symbol=p.symbol, contribution_pct=p.contribution_pct)
            for p in sorted_by_contribution
            if float(p.contribution_pct) > 0
        ][:5]

        # Top 5 losers (negative contribution) - reverse order
        losers = [
            ContributorData(symbol=p.symbol, contribution_pct=p.contribution_pct)
            for p in reversed(sorted_by_contribution)
            if float(p.contribution_pct) < 0
        ][:5]

        return winners, losers

    def _build_equity_curve(
        self,
        history: AccountHistory
    ) -> Tuple[Tuple[date, Decimal], ...]:
        """Build equity curve using TWR-adjusted values (accounts for cash flows).

        Uses cumulative TWR rebased to 100 so withdrawals/deposits don't
        distort the performance visualization.
        """
        dates = list(history.dates)
        navs = [float(n) for n in history.navs]
        cash_flows = [float(cf) for cf in history.cash_flows]
        all_cash_flows = list(history.all_cash_flows) if history.all_cash_flows else None

        # Get cumulative TWR series
        _, cumulative_twr = self.perf_svc.calculate_twr(
            dates, navs, cash_flows, all_cash_flows
        )

        # Convert cumulative returns to rebased values (start at 100)
        # cumulative_twr is a list of cumulative returns (0.0, 0.01, 0.02, ...)
        return tuple(
            (d, Decimal(str(100 * (1 + cum_ret))))
            for d, cum_ret in zip(dates, cumulative_twr)
        )

    def _build_drawdown_curve(
        self,
        history: AccountHistory
    ) -> Tuple[Tuple[date, Decimal], ...]:
        """Build drawdown curve using TWR-adjusted values (accounts for cash flows)."""
        dates = list(history.dates)
        navs = [float(n) for n in history.navs]
        cash_flows = [float(cf) for cf in history.cash_flows]
        all_cash_flows = list(history.all_cash_flows) if history.all_cash_flows else None

        # Get cumulative TWR series and use it for drawdown calculation
        _, cumulative_twr = self.perf_svc.calculate_twr(
            dates, navs, cash_flows, all_cash_flows
        )

        # Convert to rebased values for drawdown calc
        twr_rebased = [100 * (1 + cum_ret) for cum_ret in cumulative_twr]
        drawdowns, _, _, _ = self.perf_svc.calculate_drawdown_series(twr_rebased)

        return tuple(
            (d, Decimal(str(dd)))
            for d, dd in zip(dates, drawdowns)
        )

    def _position_to_dict(self, p: PositionData) -> Dict:
        """Convert PositionData to dict for service calls."""
        return {
            'symbol': p.symbol,
            'underlying_symbol': p.underlying,
            'asset_class': p.asset_class,
            'quantity': float(p.quantity),
            'strike': float(p.strike) if p.strike else None,
            'expiry': p.expiry,
            'put_call': p.put_call,
            'multiplier': p.multiplier,
            'position_value': float(p.position_value),
        }

    def _calculate_weekly_activity(
        self,
        account_id: int,
        start_date: date,
        end_date: date
    ) -> WeeklyActivity:
        """Calculate weekly position activity (new, closed, rebalanced).

        Uses daily_position_snapshot for start/end state and trades for activity.
        Excludes DRIP trades (trade_code contains 'R') and fractional trades (qty < 1).

        Args:
            account_id: Account to calculate activity for
            start_date: Period start date
            end_date: Period end date

        Returns:
            WeeklyActivity with categorized position changes
        """
        from collections import defaultdict

        # Get positions at start and end of period
        start_positions = self.session.query(DailyPositionSnapshot).filter(
            DailyPositionSnapshot.account_id == account_id,
            DailyPositionSnapshot.snapshot_date == start_date
        ).all()

        end_positions = self.session.query(DailyPositionSnapshot).filter(
            DailyPositionSnapshot.account_id == account_id,
            DailyPositionSnapshot.snapshot_date == end_date
        ).all()

        start_lookup = {p.symbol: p for p in start_positions}
        end_lookup = {p.symbol: p for p in end_positions}

        # Get non-DRIP, non-fractional trades in period
        trades = self.session.query(Trade).filter(
            Trade.account_id == account_id,
            Trade.trade_date >= start_date,
            Trade.trade_date <= end_date
        ).all()

        # Filter out DRIP and fractional trades
        filtered_trades = [
            t for t in trades
            if (not t.trade_code or 'R' not in t.trade_code)  # Exclude DRIP
            and abs(float(t.quantity or 0)) >= 1  # Exclude fractional
        ]

        # Aggregate buys/sells by symbol
        buys = defaultdict(lambda: {'qty': Decimal('0'), 'value': Decimal('0')})
        sells = defaultdict(lambda: {'qty': Decimal('0'), 'value': Decimal('0')})

        for t in filtered_trades:
            qty = abs(Decimal(str(t.quantity or 0)))
            value = qty * Decimal(str(t.price or 0))
            if t.side == 'BUY':
                buys[t.symbol]['qty'] += qty
                buys[t.symbol]['value'] += value
            else:
                sells[t.symbol]['qty'] += qty
                sells[t.symbol]['value'] += value

        # Get all symbols with activity
        all_symbols = set(buys.keys()) | set(sells.keys())

        # Get position details for options (strike, expiry, put_call)
        position_details = {}
        positions = self.session.query(Position).filter(
            Position.account_id == account_id,
            Position.report_date == end_date
        ).all()
        for p in positions:
            position_details[p.symbol] = {
                'asset_class': p.asset_class,
                'strike': Decimal(str(p.strike)) if p.strike else None,
                'expiry': p.expiry,
                'put_call': p.put_call,
            }

        # Also check start positions for closed positions
        start_pos_objs = self.session.query(Position).filter(
            Position.account_id == account_id,
            Position.report_date == start_date
        ).all()
        for p in start_pos_objs:
            if p.symbol not in position_details:
                position_details[p.symbol] = {
                    'asset_class': p.asset_class,
                    'strike': Decimal(str(p.strike)) if p.strike else None,
                    'expiry': p.expiry,
                    'put_call': p.put_call,
                }

        # Categorize each symbol
        new_positions = []
        closed_positions = []
        round_trips = []
        rebalanced_positions = []

        for symbol in all_symbols:
            if symbol == 'USD':  # Skip cash
                continue

            start_snap = start_lookup.get(symbol)
            end_snap = end_lookup.get(symbol)

            start_qty = Decimal(str(start_snap.closing_qty or 0)) if start_snap else Decimal('0')
            end_qty = Decimal(str(end_snap.closing_qty or 0)) if end_snap else Decimal('0')
            end_value = Decimal(str(end_snap.closing_value or 0)) if end_snap else None

            bought = buys[symbol]['qty']
            sold = sells[symbol]['qty']

            # Get position details
            details = position_details.get(symbol, {})
            asset_class = details.get('asset_class', 'STK')
            strike = details.get('strike')
            expiry = details.get('expiry')
            put_call = details.get('put_call')

            # Calculate realized P/L for closed positions from trades
            realized_pnl = None
            if sold > 0:
                # Get realized P/L from trades for this symbol
                symbol_trades = [t for t in filtered_trades if t.symbol == symbol]
                realized_pnl = sum(
                    Decimal(str(t.realized_pnl or 0))
                    for t in symbol_trades
                    if t.realized_pnl
                )
                if realized_pnl == 0:
                    realized_pnl = None

            # Determine activity type
            activity = PositionActivity(
                symbol=symbol,
                asset_class=asset_class,
                start_qty=start_qty,
                end_qty=end_qty,
                bought_qty=bought,
                sold_qty=sold,
                end_value=end_value if end_qty > 0 else None,
                realized_pnl=realized_pnl,
                activity_type='',  # Set below
                strike=strike,
                expiry=expiry,
                put_call=put_call,
            )

            # Categorize
            if start_qty == 0 and end_qty == 0 and bought > 0 and sold > 0:
                # Round-trip: opened and closed within period
                round_trips.append(PositionActivity(
                    **{**activity.__dict__, 'activity_type': 'ROUND-TRIP'}
                ))
            elif start_qty == 0 and bought > 0:
                # New position
                new_positions.append(PositionActivity(
                    **{**activity.__dict__, 'activity_type': 'NEW'}
                ))
            elif start_qty > 0 and end_qty == 0:
                # Closed position
                closed_positions.append(PositionActivity(
                    **{**activity.__dict__, 'activity_type': 'CLOSED'}
                ))
            elif start_qty > 0 and end_qty > 0 and (bought > 0 or sold > 0):
                # Rebalanced
                rebalanced_positions.append(PositionActivity(
                    **{**activity.__dict__, 'activity_type': 'REBALANCED'}
                ))

        # Sort: new/closed by value, rebalanced by absolute delta
        new_positions.sort(key=lambda x: float(x.end_value or 0), reverse=True)
        closed_positions.sort(key=lambda x: float(x.start_qty), reverse=True)
        round_trips.sort(key=lambda x: float(x.bought_qty), reverse=True)
        rebalanced_positions.sort(
            key=lambda x: abs(float(x.end_qty - x.start_qty)),
            reverse=True
        )

        return WeeklyActivity(
            new_positions=tuple(new_positions),
            closed_positions=tuple(closed_positions),
            round_trips=tuple(round_trips),
            rebalanced_positions=tuple(rebalanced_positions),
        )
