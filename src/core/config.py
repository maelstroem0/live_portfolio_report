"""
Configuration management for portfolio tracker.
"""
from pathlib import Path
from dataclasses import dataclass, field
from typing import List, Optional
import json

# ═══════════════════════════════════════════════════════════════════════════════
# Version Metadata
# ═══════════════════════════════════════════════════════════════════════════════

REPORT_VERSION = "2.0.0"  # Report schema version
CALC_VERSION = "2.0.0"    # Calculation logic version

# Changelog:
# v2.0.0 - Modular architecture refactor
# v0.2.0 - Sortino MAR=0%, tail metrics, period gating, confidence levels
# v0.1.0 - Initial release


# ═══════════════════════════════════════════════════════════════════════════════
# Feature Flags
# ═══════════════════════════════════════════════════════════════════════════════

ENABLE_GREEKS = True        # Options Greeks calculation
ENABLE_FACTORS = False      # Multi-factor analysis (requires 6+ months data)
ENABLE_COMPOSITE = True     # Composite benchmark (SPY + PUTW)
ENABLE_STRESS = True        # Stress test scenarios
ENABLE_ENRICHMENT = True    # Sector/industry enrichment


# ═══════════════════════════════════════════════════════════════════════════════
# Project Paths
# ═══════════════════════════════════════════════════════════════════════════════

# src/core/config.py -> src/core -> src -> project root
PROJECT_ROOT = Path(__file__).parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"
REPORTS_DIR = PROJECT_ROOT / "reports"
CACHE_DIR = DATA_DIR / "cache"
ENRICHMENT_DIR = DATA_DIR / "enrichment"
STYLES_DIR = PROJECT_ROOT / "styles"

# Ensure directories exist
for dir_path in [DATA_DIR, REPORTS_DIR, CACHE_DIR, ENRICHMENT_DIR]:
    dir_path.mkdir(exist_ok=True)


# ═══════════════════════════════════════════════════════════════════════════════
# Configuration Classes
# ═══════════════════════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════════════════════
# Account Constants - Use these instead of hardcoded IDs
# ═══════════════════════════════════════════════════════════════════════════════

# IBKR Account IDs
ALGO_ACCOUNT_ID = "UXXXXXXX"      # Strategy A strategy
OPTIONS_ACCOUNT_ID = "UYYYYYYYY"  # Options strategy

# Account name mapping (IBKR ID -> Display name)
ACCOUNT_NAMES = {
    ALGO_ACCOUNT_ID: "Strategy A",
    OPTIONS_ACCOUNT_ID: "Strategy B",
}


@dataclass
class AccountConfig:
    """Configuration for a single IBKR account."""
    account_id: str  # IBKR account ID (e.g., "U1234567")
    name: str        # Display name (e.g., "Algo", "Options")
    flex_token: Optional[str] = None
    flex_query_id: Optional[str] = None


@dataclass
class Config:
    """Main configuration."""
    # Database - at project root level
    db_path: str = str(PROJECT_ROOT / "portfolio.db")

    # Accounts
    accounts: List[AccountConfig] = field(default_factory=list)

    # Benchmarks to track
    benchmarks: List[str] = field(default_factory=lambda: ["SPY", "QQQ", "ACWI"])

    # Risk-free rate for Sharpe calculation (annual, decimal)
    risk_free_rate: float = 0.05  # 5% - update based on current T-bill rate

    # Performance calculation settings
    trading_days_per_year: int = 252

    # External reporting settings
    external_report_base_value: float = 100.0  # Rebased starting value
    hide_dollar_amounts: bool = True

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Config":
        """Load config from JSON file."""
        if path is None:
            path = DATA_DIR / "config.json"
        if path.exists():
            with open(path) as f:
                data = json.load(f)
                accounts = [AccountConfig(**acc) for acc in data.pop("accounts", [])]
                return cls(accounts=accounts, **data)
        return cls()

    def save(self, path: Optional[Path] = None):
        """Save config to JSON file."""
        if path is None:
            path = DATA_DIR / "config.json"
        data = {
            "db_path": self.db_path,
            "accounts": [
                {"account_id": a.account_id, "name": a.name,
                 "flex_token": a.flex_token, "flex_query_id": a.flex_query_id}
                for a in self.accounts
            ],
            "benchmarks": self.benchmarks,
            "risk_free_rate": self.risk_free_rate,
            "trading_days_per_year": self.trading_days_per_year,
            "external_report_base_value": self.external_report_base_value,
            "hide_dollar_amounts": self.hide_dollar_amounts,
        }
        with open(path, 'w') as f:
            json.dump(data, f, indent=2)


# Default config instance (lazy loaded)
_config: Optional[Config] = None


def get_config() -> Config:
    """Get or create the global config instance."""
    global _config
    if _config is None:
        _config = Config.load()
    return _config


def get_account_name(ibkr_account_id: str) -> str:
    """Get display name for an IBKR account ID.

    Args:
        ibkr_account_id: IBKR account ID (e.g., "UXXXXXXX")

    Returns:
        Human-readable account name (e.g., "Strategy A")
    """
    return ACCOUNT_NAMES.get(ibkr_account_id, ibkr_account_id)


def is_algo_account(account_id_or_name: str) -> bool:
    """Check if account is the Strategy A account."""
    return (
        account_id_or_name == ALGO_ACCOUNT_ID or
        account_id_or_name == "Strategy A" or
        "Algo" in account_id_or_name
    )


def is_options_account(account_id_or_name: str) -> bool:
    """Check if account is the Options account."""
    return (
        account_id_or_name == OPTIONS_ACCOUNT_ID or
        account_id_or_name == "Strategy B" or
        "Option" in account_id_or_name
    )
