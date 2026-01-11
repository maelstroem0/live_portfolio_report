"""
Benchmark service - Fetch and compare portfolio vs benchmarks.
"""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import List, Dict, Optional, Tuple
import logging

import pandas as pd
import numpy as np

try:
    import yfinance as yf
    YFINANCE_AVAILABLE = True
except ImportError:
    YFINANCE_AVAILABLE = False

from ..core.config import DATA_DIR, ENABLE_COMPOSITE
from ..core.contracts import BenchmarkComparison, AccountHistory
from ..core.reference_data import COMPOSITE_WEIGHTS

logger = logging.getLogger(__name__)

BENCHMARK_CACHE_DIR = DATA_DIR / "benchmarks"
BENCHMARK_CACHE_DIR.mkdir(exist_ok=True)


class BenchmarkService:
    """Fetch and compare benchmarks."""

    DEFAULT_BENCHMARKS = ["SPY", "QQQ", "ACWI"]

    def __init__(self, cache_dir: Path = BENCHMARK_CACHE_DIR):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(exist_ok=True)

    def fetch_benchmark(
        self,
        symbol: str,
        start_date: date,
        end_date: date = None,
        use_cache: bool = True
    ) -> Optional[pd.DataFrame]:
        """Fetch benchmark price data with caching."""
        end_date = end_date or date.today()
        cache_path = self.cache_dir / f"{symbol}.csv"

        # Try cache first
        if use_cache and cache_path.exists():
            try:
                cached_df = pd.read_csv(cache_path)
                if len(cached_df) > 0 and 'date' in cached_df.columns:
                    cached_df['date'] = pd.to_datetime(cached_df['date']).dt.date
                    cached_start = cached_df['date'].min()
                    cached_end = cached_df['date'].max()

                    if cached_start <= start_date and cached_end >= end_date:
                        mask = (cached_df['date'] >= start_date) & (cached_df['date'] <= end_date)
                        return cached_df[mask].reset_index(drop=True)
            except Exception as e:
                logger.debug(f"Cache read failed for {symbol}: {e}")

        if not YFINANCE_AVAILABLE:
            logger.error("yfinance not installed")
            return None

        try:
            ticker = yf.Ticker(symbol)
            # Fetch extra days before start to compute return for first day
            fetch_start = start_date - timedelta(days=10)
            hist = ticker.history(
                start=fetch_start,
                end=end_date + timedelta(days=1),
                auto_adjust=True
            )

            if hist.empty:
                return None

            df = pd.DataFrame({
                'date': hist.index.date,
                'close': hist['Close'].values,
            })
            df['return'] = df['close'].pct_change()
            # Fill first return as 0 instead of dropping (for edge cases)
            df['return'] = df['return'].fillna(0)

            if use_cache:
                df.to_csv(cache_path, index=False)

            mask = (df['date'] >= start_date) & (df['date'] <= end_date)
            return df[mask].reset_index(drop=True)

        except Exception as e:
            logger.error(f"Failed to fetch {symbol}: {e}")
            return None

    def fetch_all_benchmarks(
        self,
        start_date: date,
        end_date: date = None,
        symbols: List[str] = None
    ) -> Dict[str, pd.DataFrame]:
        """Fetch multiple benchmarks."""
        symbols = symbols or self.DEFAULT_BENCHMARKS
        end_date = end_date or date.today()

        results = {}
        for symbol in symbols:
            df = self.fetch_benchmark(symbol, start_date, end_date)
            if df is not None:
                results[symbol] = df

        # Add composite if enabled
        if ENABLE_COMPOSITE:
            composite = self._build_composite(start_date, end_date)
            if composite is not None:
                results['COMP'] = composite

        return results

    def compare_to_portfolio(
        self,
        history: AccountHistory,
        benchmarks: Dict[str, pd.DataFrame]
    ) -> Dict[str, BenchmarkComparison]:
        """
        Compare portfolio to benchmarks.

        Returns BenchmarkComparison contracts for each benchmark.
        """
        from .performance import PerformanceService

        perf_svc = PerformanceService()
        dates = list(history.dates)
        navs = [float(n) for n in history.navs]
        cash_flows = [float(cf) for cf in history.cash_flows]

        # Portfolio returns
        port_returns = []
        for i in range(1, len(navs)):
            adj = navs[i - 1] + cash_flows[i]
            if adj > 0:
                port_returns.append((navs[i] / adj) - 1)
            else:
                port_returns.append(0.0)

        port_twr, _ = perf_svc.calculate_twr(dates, navs, cash_flows)

        results = {}

        for symbol, bench_df in benchmarks.items():
            # Align benchmark to portfolio dates
            bench_returns = {}
            for _, row in bench_df.iterrows():
                bench_returns[row['date']] = row['return']

            aligned_returns = []
            for i, d in enumerate(dates[1:], 1):
                aligned_returns.append(bench_returns.get(d, 0.0))

            # Ensure same length
            min_len = min(len(port_returns), len(aligned_returns))
            p_ret = port_returns[:min_len]
            b_ret = aligned_returns[:min_len]

            # Benchmark TWR
            bench_twr = 1.0
            for r in b_ret:
                bench_twr *= (1 + r)
            bench_twr -= 1

            # Years for annualization
            years = (dates[-1] - dates[0]).days / 365.0

            # Annualized return
            bench_ann = None
            if years > 0.5:
                bench_ann = (1 + bench_twr) ** (1 / years) - 1

            # Volatility - calculate with any data >= 2 days (same as portfolio)
            bench_vol = None
            if len(b_ret) >= 2:
                bench_vol = float(np.std(b_ret, ddof=1) * np.sqrt(252))

            # Sharpe - calculate with any data >= 2 days (same as portfolio)
            bench_sharpe = None
            if bench_vol and bench_vol > 0 and len(b_ret) >= 2:
                daily_rf = (1.05) ** (1/252) - 1
                excess = np.mean(b_ret) - daily_rf
                bench_sharpe = float(excess / np.std(b_ret, ddof=1) * np.sqrt(252))

            # Max drawdown
            bench_prices = [100.0]
            for r in b_ret:
                bench_prices.append(bench_prices[-1] * (1 + r))
            _, bench_max_dd, _, _ = perf_svc.calculate_drawdown_series(bench_prices)

            # Correlation - calculate with any data >= 2 days
            correlation = None
            if len(p_ret) >= 2:
                correlation = float(np.corrcoef(p_ret[:min_len], b_ret[:min_len])[0, 1])

            # Beta - calculate with any data >= 2 days
            beta = None
            if len(p_ret) >= 2:
                cov = np.cov(p_ret[:min_len], b_ret[:min_len])[0, 1]
                var = np.var(b_ret[:min_len], ddof=1)
                if var > 0:
                    beta = float(cov / var)

            # Alpha (excess return)
            alpha = port_twr - bench_twr

            # Check if composite
            is_composite = symbol == 'COMP'

            results[symbol] = BenchmarkComparison(
                ticker=symbol,
                name=self._get_benchmark_name(symbol),
                return_pct=Decimal(str(bench_twr)),
                return_annualized=Decimal(str(bench_ann)) if bench_ann else None,
                volatility=Decimal(str(bench_vol)) if bench_vol else None,
                sharpe=Decimal(str(bench_sharpe)) if bench_sharpe else None,
                max_drawdown=Decimal(str(bench_max_dd)),
                correlation=Decimal(str(correlation)) if correlation else None,
                beta=Decimal(str(beta)) if beta else None,
                alpha=Decimal(str(alpha)),
                is_composite=is_composite,
                weights={k: Decimal(str(v)) for k, v in COMPOSITE_WEIGHTS.items()} if is_composite else None
            )

        return results

    def _build_composite(self, start_date: date, end_date: date) -> Optional[pd.DataFrame]:
        """Build composite benchmark from weighted components."""
        components = {}
        for symbol in COMPOSITE_WEIGHTS.keys():
            df = self.fetch_benchmark(symbol, start_date, end_date)
            if df is None or df.empty:
                return None
            components[symbol] = df

        # Find common dates
        date_sets = [set(df['date'].tolist()) for df in components.values()]
        common_dates = sorted(set.intersection(*date_sets))

        if len(common_dates) < 2:
            return None

        composite_returns = []
        for d in common_dates:
            weighted_ret = 0.0
            for symbol, weight in COMPOSITE_WEIGHTS.items():
                df = components[symbol]
                row = df[df['date'] == d]
                if not row.empty:
                    ret = row['return'].values[0]
                    weighted_ret += float(weight) * ret if pd.notna(ret) else 0
            composite_returns.append(weighted_ret)

        composite_close = [100.0]
        for ret in composite_returns[1:]:
            composite_close.append(composite_close[-1] * (1 + ret))

        return pd.DataFrame({
            'date': common_dates,
            'close': composite_close,
            'return': composite_returns
        })

    def _get_benchmark_name(self, symbol: str) -> str:
        names = {
            'SPY': 'S&P 500',
            'QQQ': 'Nasdaq 100',
            'ACWI': 'MSCI ACWI',
            'COMP': '85% SPY + 15% PUTW'
        }
        return names.get(symbol, symbol)
