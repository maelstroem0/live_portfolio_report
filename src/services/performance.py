"""
Performance calculation service.

Adapted from original performance.py with typed interfaces.
All calculations operate on domain contracts (AccountHistory -> PerformanceMetrics).
"""
from datetime import date
from decimal import Decimal
from typing import List, Tuple, Optional, Dict
import math
import logging

import numpy as np
import pandas as pd

try:
    from pyxirr import xirr as pyxirr_xirr
    PYXIRR_AVAILABLE = True
except ImportError:
    PYXIRR_AVAILABLE = False
    from scipy.optimize import brentq

from ..core.contracts import AccountHistory, PerformanceMetrics, PeriodReturns

logger = logging.getLogger(__name__)


class PerformanceService:
    """Calculate portfolio performance metrics."""

    def __init__(self, risk_free_rate: float = 0.05, trading_days: int = 252):
        self.risk_free_rate = risk_free_rate
        self.trading_days = trading_days
        self.daily_rf = (1 + risk_free_rate) ** (1 / trading_days) - 1

    def calculate_metrics(self, history: AccountHistory) -> PerformanceMetrics:
        """
        Calculate all performance metrics from account history.

        Args:
            history: AccountHistory contract with dates, navs, cash_flows

        Returns:
            PerformanceMetrics contract
        """
        dates = list(history.dates)
        navs = [float(n) for n in history.navs]
        cash_flows = [float(cf) for cf in history.cash_flows]
        all_cash_flows = list(history.all_cash_flows) if history.all_cash_flows else None

        if len(dates) < 2:
            return self._empty_metrics()

        # TWR (passes all_cash_flows for Modified Dietz when only 2 data points)
        total_twr, _ = self.calculate_twr(dates, navs, cash_flows, all_cash_flows)

        # Daily returns for risk metrics
        daily_returns = []
        for i in range(1, len(navs)):
            adjusted_begin = navs[i - 1] + cash_flows[i]
            if adjusted_begin > 0:
                daily_returns.append((navs[i] / adjusted_begin) - 1)
            else:
                daily_returns.append(0.0)

        # Drawdown
        drawdowns, max_dd, max_dd_duration, _ = self.calculate_drawdown_series(navs)

        # Time period
        years = (dates[-1] - dates[0]).days / 365.0
        trading_days_count = len(dates) - 1

        # Annualized TWR
        twr_ann = None
        if years > 0.5:  # Only annualize with sufficient data
            twr_ann = (1 + total_twr) ** (1 / years) - 1

        # Volatility (annualized) - calculate with any data >= 2 days
        volatility = None
        if len(daily_returns) >= 2:
            volatility = float(np.std(daily_returns, ddof=1) * np.sqrt(self.trading_days))

        # Risk-adjusted metrics - calculate with any data >= 2 days
        # Note: Values with few days should be interpreted with caution (shown via confidence_level)
        sharpe = self._calculate_sharpe(daily_returns) if trading_days_count >= 2 else None
        sortino = self._calculate_sortino(daily_returns) if trading_days_count >= 2 else None
        calmar = self._calculate_calmar(total_twr, max_dd, years) if trading_days_count >= 126 else None

        # Tail metrics
        tail_ratio = self._calculate_tail_ratio(daily_returns)
        ulcer_index = self._calculate_ulcer_index(navs)

        # Gain-to-Pain ratio - works well for short timeframes
        gain_to_pain = self._calculate_gain_to_pain(daily_returns)

        # Confidence level
        confidence = self._get_confidence_level(trading_days_count)

        return PerformanceMetrics(
            twr=Decimal(str(total_twr)),
            twr_annualized=Decimal(str(twr_ann)) if twr_ann is not None else None,
            sharpe_ratio=Decimal(str(sharpe)) if sharpe is not None else None,
            sortino_ratio=Decimal(str(sortino)) if sortino is not None else None,
            calmar_ratio=Decimal(str(calmar)) if calmar is not None else None,
            volatility=Decimal(str(volatility)) if volatility is not None else None,
            max_drawdown=Decimal(str(max_dd)),
            current_drawdown=Decimal(str(drawdowns[-1] if drawdowns else 0)),
            drawdown_days=max_dd_duration,
            tail_ratio=Decimal(str(tail_ratio)) if tail_ratio is not None else None,
            ulcer_index=Decimal(str(ulcer_index)) if ulcer_index is not None else None,
            gain_to_pain=Decimal(str(gain_to_pain)) if gain_to_pain is not None else None,
            confidence_level=confidence,
            trading_days=trading_days_count
        )

    def calculate_period_returns(
        self,
        history: AccountHistory,
        as_of_date: date = None
    ) -> PeriodReturns:
        """Calculate returns for standard periods including daily and week."""
        dates = list(history.dates)
        navs = [float(n) for n in history.navs]
        cash_flows = [float(cf) for cf in history.cash_flows]
        all_cash_flows = list(history.all_cash_flows) if history.all_cash_flows else None

        if len(dates) < 2:
            return self._empty_period_returns()

        as_of = as_of_date or dates[-1]

        # Helper to calc TWR between indices
        def calc_twr_range(start_date: date, end_idx: int) -> Optional[float]:
            start_idx = 0
            for i, d in enumerate(dates):
                if d >= start_date:
                    start_idx = max(0, i - 1)
                    break
            if start_idx >= end_idx:
                return None
            cum = 1.0
            for i in range(start_idx + 1, end_idx + 1):
                adj_begin = navs[i - 1] + cash_flows[i]
                if adj_begin > 0:
                    cum *= (navs[i] / adj_begin)
            return cum - 1

        idx = len(dates) - 1
        n_points = len(dates)

        # Full period TWR (uses Modified Dietz if only 2 data points)
        total_twr, _ = self.calculate_twr(dates, navs, cash_flows, all_cash_flows)

        # For sparse data (only 2 points), we can only report the full period return
        # Daily/Weekly returns require actual daily snapshots
        if n_points <= 2:
            # With only period start/end, all periods get the same Modified Dietz return
            return PeriodReturns(
                daily=None,  # Can't calculate true daily without daily data
                week=None,   # Can't calculate weekly without enough data points
                mtd=Decimal(str(total_twr)),
                qtd=Decimal(str(total_twr)),
                ytd=Decimal(str(total_twr)),
                one_year=None,
                three_year=None,
                five_year=None,
                inception=Decimal(str(total_twr)),
                inception_annualized=None
            )

        # Daily return (last trading day) - requires consecutive days
        daily = None
        if idx >= 1:
            # Check if last two dates are consecutive trading days (within 4 calendar days)
            days_gap = (dates[idx] - dates[idx - 1]).days
            if days_gap <= 4:  # Allow for weekends
                adj_begin = navs[idx - 1] + cash_flows[idx]
                if adj_begin > 0:
                    daily = (navs[idx] / adj_begin) - 1

        # Week (5-day rolling return)
        week = None
        if idx >= 5:
            cum = 1.0
            for i in range(idx - 4, idx + 1):
                adj_begin = navs[i - 1] + cash_flows[i]
                if adj_begin > 0:
                    cum *= (navs[i] / adj_begin)
            week = cum - 1

        # MTD
        month_start = as_of.replace(day=1)
        mtd = calc_twr_range(month_start, idx)

        # QTD
        q_month = ((as_of.month - 1) // 3) * 3 + 1
        quarter_start = as_of.replace(month=q_month, day=1)
        qtd = calc_twr_range(quarter_start, idx)

        # YTD
        year_start = as_of.replace(month=1, day=1)
        ytd = calc_twr_range(year_start, idx)
        years = (dates[-1] - dates[0]).days / 365.0

        inception_ann = None
        if years >= 0.5:
            inception_ann = (1 + total_twr) ** (1 / years) - 1

        return PeriodReturns(
            daily=Decimal(str(daily)) if daily is not None else None,
            week=Decimal(str(week)) if week is not None else None,
            mtd=Decimal(str(mtd)) if mtd is not None else None,
            qtd=Decimal(str(qtd)) if qtd is not None else None,
            ytd=Decimal(str(ytd)) if ytd is not None else None,
            one_year=None,  # Would need 1yr data check
            three_year=None,
            five_year=None,
            inception=Decimal(str(total_twr)),
            inception_annualized=Decimal(str(inception_ann)) if inception_ann else None
        )

    def calculate_twr(
        self,
        dates: List[date],
        navs: List[float],
        cash_flows: List[float],
        all_cash_flows: List[Tuple[date, float]] = None
    ) -> Tuple[float, List[float]]:
        """
        Calculate Time-Weighted Return.

        If we have daily snapshots (>2 data points), use standard daily TWR.
        If we have only 2 data points (start/end), use Modified Dietz with
        timing-weighted cash flows for accurate approximation.

        Args:
            dates: Snapshot dates
            navs: NAV values
            cash_flows: Cash flows aligned with snapshot dates
            all_cash_flows: Optional list of (date, amount) for all cash flows
                           within period (for Modified Dietz calculation)
        """
        if len(dates) < 2:
            return 0.0, [0.0] * len(dates)

        n = len(dates)

        # If only 2 data points and we have all_cash_flows, use Modified Dietz
        if n == 2 and all_cash_flows:
            return self._modified_dietz(
                dates[0], dates[-1], navs[0], navs[-1], all_cash_flows
            )

        # Standard daily TWR for more than 2 points
        daily_returns = [0.0]
        cumulative_twr = [0.0]

        for i in range(1, n):
            adjusted_begin = navs[i - 1] + cash_flows[i]
            if adjusted_begin <= 0:
                daily_returns.append(0.0)
            else:
                daily_ret = (navs[i] / adjusted_begin) - 1
                daily_returns.append(daily_ret)

            cum = (1 + cumulative_twr[-1]) * (1 + daily_ret) - 1
            cumulative_twr.append(cum)

        return cumulative_twr[-1], cumulative_twr

    def _modified_dietz(
        self,
        start_date: date,
        end_date: date,
        start_nav: float,
        end_nav: float,
        cash_flows: List[Tuple[date, float]]
    ) -> Tuple[float, List[float]]:
        """
        Calculate Modified Dietz return.

        This approximates TWR when we don't have daily NAV snapshots.

        Formula: (End - Start - CF) / (Start + Weighted_CF)
        Where weight = (days_remaining / total_days)

        Returns (total_return, [0, total_return] for compatibility)
        """
        total_days = (end_date - start_date).days
        if total_days <= 0:
            return 0.0, [0.0, 0.0]

        # Sum cash flows with time-weighting
        net_cf = 0.0
        weighted_cf = 0.0

        for cf_date, amount in cash_flows:
            if start_date < cf_date <= end_date:
                net_cf += amount
                days_remaining = (end_date - cf_date).days
                weight = days_remaining / total_days
                weighted_cf += amount * weight

        # Modified Dietz formula
        numerator = end_nav - start_nav - net_cf
        denominator = start_nav + weighted_cf

        if denominator <= 0:
            return 0.0, [0.0, 0.0]

        return_pct = numerator / denominator
        return return_pct, [0.0, return_pct]

    def calculate_drawdown_series(
        self,
        navs: List[float]
    ) -> Tuple[List[float], float, int, List[float]]:
        """Calculate drawdown series, max drawdown, duration, and HWM."""
        if not navs:
            return [], 0.0, 0, []

        hwm = [navs[0]]
        drawdowns = [0.0]
        max_dd = 0.0

        for i in range(1, len(navs)):
            hwm.append(max(hwm[-1], navs[i]))
            dd = (navs[i] / hwm[-1]) - 1
            drawdowns.append(dd)
            if dd < max_dd:
                max_dd = dd

        # Duration calculation
        max_duration = 0
        current_duration = 0
        for dd in drawdowns:
            if dd < 0:
                current_duration += 1
            else:
                max_duration = max(max_duration, current_duration)
                current_duration = 0
        max_duration = max(max_duration, current_duration)

        return drawdowns, max_dd, max_duration, hwm

    def consolidate_histories(
        self,
        histories: List[AccountHistory]
    ) -> AccountHistory:
        """Consolidate multiple account histories into one."""
        if not histories:
            return AccountHistory(
                account_id='CONSOLIDATED',
                dates=(),
                navs=(),
                cash_flows=(),
                all_cash_flows=()
            )

        # Get all unique dates
        all_dates = set()
        for h in histories:
            all_dates.update(h.dates)
        all_dates = sorted(all_dates)

        # Build lookup for each account
        lookups = []
        for h in histories:
            nav_lookup = dict(zip(h.dates, h.navs))
            cf_lookup = dict(zip(h.dates, h.cash_flows))
            lookups.append((nav_lookup, cf_lookup, list(h.dates)))

        # Consolidate per-snapshot data
        consolidated_navs = []
        consolidated_cfs = []

        for d in all_dates:
            total_nav = Decimal('0')
            total_cf = Decimal('0')

            for nav_lookup, cf_lookup, dates in lookups:
                if d in nav_lookup:
                    total_nav += nav_lookup[d]
                    total_cf += cf_lookup.get(d, Decimal('0'))
                else:
                    # Use most recent NAV before this date
                    prev_dates = [dt for dt in dates if dt < d]
                    if prev_dates:
                        total_nav += nav_lookup[prev_dates[-1]]

            consolidated_navs.append(total_nav)
            consolidated_cfs.append(total_cf)

        # Consolidate all_cash_flows from all accounts
        all_cash_flows_combined = []
        for h in histories:
            if h.all_cash_flows:
                all_cash_flows_combined.extend(h.all_cash_flows)
        # Sort by date
        all_cash_flows_combined.sort(key=lambda x: x[0])

        return AccountHistory(
            account_id='CONSOLIDATED',
            dates=tuple(all_dates),
            navs=tuple(consolidated_navs),
            cash_flows=tuple(consolidated_cfs),
            all_cash_flows=tuple(all_cash_flows_combined)
        )

    # Private calculation methods
    def _calculate_sharpe(self, returns: List[float]) -> Optional[float]:
        if len(returns) < 2:
            return None
        arr = np.array(returns)
        excess = arr - self.daily_rf
        mean_excess = np.mean(excess)
        std = np.std(arr, ddof=1)
        if std == 0:
            return None
        return float(mean_excess / std * np.sqrt(self.trading_days))

    def _calculate_sortino(self, returns: List[float], mar: float = 0.0) -> Optional[float]:
        if len(returns) < 2:
            return None
        arr = np.array(returns)
        mean_ret = np.mean(arr)
        downside = arr[arr < mar]
        if len(downside) < 2:
            return None
        downside_dev = np.std(downside, ddof=1)
        if downside_dev == 0:
            return None
        return float(mean_ret / downside_dev * np.sqrt(self.trading_days))

    def _calculate_calmar(self, twr: float, max_dd: float, years: float) -> Optional[float]:
        if max_dd == 0 or years <= 0:
            return None
        cagr = (1 + twr) ** (1 / years) - 1
        return float(cagr / abs(max_dd))

    def _calculate_tail_ratio(self, returns: List[float]) -> Optional[float]:
        if len(returns) < 20:
            return None
        arr = np.array(returns)
        gains = arr[arr > 0]
        losses = arr[arr < 0]
        if len(gains) < 5 or len(losses) < 5:
            return None
        p95_gain = np.percentile(gains, 95)
        p95_loss = abs(np.percentile(losses, 5))
        if p95_loss == 0:
            return None
        return float(p95_gain / p95_loss)

    def _calculate_ulcer_index(self, navs: List[float]) -> Optional[float]:
        if len(navs) < 2:
            return None
        drawdowns, _, _, _ = self.calculate_drawdown_series(navs)
        dd_squared = [dd ** 2 for dd in drawdowns]
        return float(np.sqrt(np.mean(dd_squared)))

    def _calculate_gain_to_pain(self, returns: List[float]) -> Optional[float]:
        """Calculate Gain-to-Pain ratio.

        Formula: Sum(returns) / |Sum(negative returns)|

        Works well for short timeframes where Sharpe/Sortino may be noisy.
        A ratio > 1 means gains outweigh pain, < 1 means more pain than gain.
        """
        if len(returns) < 1:
            return None

        total_return = sum(returns)
        pain = abs(sum(r for r in returns if r < 0))

        if pain == 0:
            # No negative returns - infinite gain/pain, cap at reasonable value
            return 10.0 if total_return > 0 else 0.0

        return total_return / pain

    def _get_confidence_level(self, trading_days: int) -> str:
        if trading_days >= 126:
            return 'HIGH'
        elif trading_days >= 63:
            return 'MEDIUM'
        return 'LOW'

    def _empty_metrics(self) -> PerformanceMetrics:
        return PerformanceMetrics(
            twr=Decimal('0'),
            twr_annualized=None,
            sharpe_ratio=None,
            sortino_ratio=None,
            calmar_ratio=None,
            volatility=None,
            max_drawdown=Decimal('0'),
            current_drawdown=Decimal('0'),
            drawdown_days=0,
            tail_ratio=None,
            ulcer_index=None,
            gain_to_pain=None,
            confidence_level='LOW',
            trading_days=0
        )

    def _empty_period_returns(self) -> PeriodReturns:
        return PeriodReturns(
            daily=None,
            week=None,
            mtd=None,
            qtd=None,
            ytd=None,
            one_year=None,
            three_year=None,
            five_year=None,
            inception=Decimal('0'),
            inception_annualized=None
        )
