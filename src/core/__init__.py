"""Core domain layer - contracts, config, reference data."""
from .contracts import (
    AccountHistory,
    PerformanceMetrics,
    PositionData,
    TradeData,
    BenchmarkComparison,
    ReportData,
    AccountReportData,
    PeriodReturns,
    TradingStats,
    GreeksData,
    StressTestResult,
)
from .config import Config, AccountConfig, REPORTS_DIR, DATA_DIR, CACHE_DIR
from .reference_data import KNOWN_ETFS, KNOWN_FUTURES, COMPOSITE_WEIGHTS

__all__ = [
    # Contracts
    'AccountHistory',
    'PerformanceMetrics',
    'PositionData',
    'TradeData',
    'BenchmarkComparison',
    'ReportData',
    'AccountReportData',
    'PeriodReturns',
    'TradingStats',
    'GreeksData',
    'StressTestResult',
    # Config
    'Config',
    'AccountConfig',
    'REPORTS_DIR',
    'DATA_DIR',
    'CACHE_DIR',
    # Reference data
    'KNOWN_ETFS',
    'KNOWN_FUTURES',
    'COMPOSITE_WEIGHTS',
]
