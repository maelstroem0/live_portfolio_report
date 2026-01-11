"""
Reference data - Constants, known instruments, mappings.

Centralized location for all static reference data used across the system.
"""
from decimal import Decimal
from typing import Dict, FrozenSet, Tuple

# ═══════════════════════════════════════════════════════════════════════════════
# Known ETFs
# ═══════════════════════════════════════════════════════════════════════════════

KNOWN_ETFS: FrozenSet[str] = frozenset({
    # Major US indices
    'SPY', 'QQQ', 'IWM', 'DIA', 'VTI', 'VOO', 'VEA', 'VWO', 'EFA', 'EEM',
    # Bonds
    'AGG', 'BND', 'LQD', 'HYG', 'TLT', 'IEF', 'SHY', 'GLD', 'SLV', 'USO',
    # Sector SPDRs
    'XLF', 'XLK', 'XLE', 'XLV', 'XLI', 'XLP', 'XLY', 'XLU', 'XLB', 'XLRE',
    # ARK funds
    'ARKK', 'ARKG', 'ARKW', 'ARKF', 'ARKQ',
    # Clean energy
    'ICLN', 'TAN', 'QCLN', 'PBW',
    # Country ETFs
    'EWJ', 'EWZ', 'EWY', 'EWT', 'EWG', 'EWU', 'EWA', 'EWC', 'EWH', 'EWS',
    # China
    'FXI', 'MCHI', 'ASHR', 'KWEB', 'CQQQ', 'GXC',
    # Real estate
    'VNQ', 'IYR', 'XLRE', 'REM', 'MORT',
    # Emerging markets
    'IEMG', 'VWO', 'EEM', 'SCHE', 'SPEM',
    # Global
    'ACWI', 'VT', 'VXUS', 'IXUS',
    # Additional regional/specialty
    'AFK', 'AIA', 'AIS', 'AVDV', 'EUAD', 'EUFN', 'EWK', 'EWN', 'EWW', 'EZA',
    'EZU', 'FEZ', 'IEV', 'IDRV', 'ILF',
    # Put-write strategy
    'PUTW',
})


# ═══════════════════════════════════════════════════════════════════════════════
# Known Futures/Index Roots - Maps root symbol to category for sector allocation
# Used by get_derivative_sector() to classify options and futures
# ═══════════════════════════════════════════════════════════════════════════════

# Index symbols (for OPT asset_class -> "Options Index")
INDEX_SYMBOLS: FrozenSet[str] = frozenset({
    'SPX', 'SPXW', 'NDX', 'RUT', 'VIX', 'DJX', 'OEX', 'XSP',
})

# Futures root symbols -> category
FUTURES_CATEGORIES: Dict[str, str] = {
    # Index futures -> "Options Index" when FOP
    'ES': 'Index', 'SP': 'Index', 'NQ': 'Index', 'RTY': 'Index', 'YM': 'Index',
    'MES': 'Index', 'MNQ': 'Index', 'M2K': 'Index', 'MYM': 'Index',
    'VX': 'Index', 'VXM': 'Index',

    # Currency futures -> "Options Currency" when FOP
    '6E': 'Currency', '6B': 'Currency', '6J': 'Currency',
    '6A': 'Currency', '6C': 'Currency', '6S': 'Currency', 'DX': 'Currency',

    # Commodity futures -> "Options Commodity" when FOP
    'GC': 'Commodity', 'SI': 'Commodity', 'PL': 'Commodity', 'PA': 'Commodity',
    'MGC': 'Commodity', 'SIL': 'Commodity',
    'CL': 'Commodity', 'BZ': 'Commodity', 'NG': 'Commodity',
    'RB': 'Commodity', 'HO': 'Commodity', 'MCL': 'Commodity',
    'ZC': 'Commodity', 'ZW': 'Commodity', 'ZS': 'Commodity',
    'ZM': 'Commodity', 'ZL': 'Commodity', 'CT': 'Commodity',
    'KC': 'Commodity', 'SB': 'Commodity', 'CC': 'Commodity',

    # Bond futures -> "Options Fixed Income" when FOP
    'ZN': 'Fixed Income', 'ZB': 'Fixed Income', 'ZF': 'Fixed Income',
    'ZT': 'Fixed Income', 'GE': 'Fixed Income',
}

# Legacy mapping for backward compatibility (used by get_futures_sector)
KNOWN_FUTURES: Dict[str, Tuple[str, str]] = {
    # Index futures
    'ES': ('Options Index', 'S&P 500 E-mini'),
    'SP': ('Options Index', 'S&P 500 Full'),
    'SPX': ('Options Index', 'S&P 500 Index'),
    'SPXW': ('Options Index', 'S&P 500 Weekly'),
    'NQ': ('Options Index', 'Nasdaq 100 E-mini'),
    'NDX': ('Options Index', 'Nasdaq 100 Index'),
    'RTY': ('Options Index', 'Russell 2000 E-mini'),
    'RUT': ('Options Index', 'Russell 2000 Index'),
    'YM': ('Options Index', 'Dow E-mini'),
    'MES': ('Options Index', 'S&P 500 Micro'),
    'MNQ': ('Options Index', 'Nasdaq 100 Micro'),
    'M2K': ('Options Index', 'Russell 2000 Micro'),
    'MYM': ('Options Index', 'Dow Micro'),
    'VX': ('Options Index', 'VIX Futures'),
    'VXM': ('Options Index', 'VIX Mini'),
    'VIX': ('Options Index', 'VIX Index'),

    # Precious metals
    'GC': ('Options Commodity', 'Gold'),
    'SI': ('Options Commodity', 'Silver'),
    'PL': ('Options Commodity', 'Platinum'),
    'PA': ('Options Commodity', 'Palladium'),
    'MGC': ('Options Commodity', 'Gold Micro'),
    'SIL': ('Options Commodity', 'Silver Micro'),

    # Energy
    'CL': ('Options Commodity', 'Crude Oil WTI'),
    'BZ': ('Options Commodity', 'Crude Oil Brent'),
    'NG': ('Options Commodity', 'Natural Gas'),
    'RB': ('Options Commodity', 'Gasoline RBOB'),
    'HO': ('Options Commodity', 'Heating Oil'),
    'MCL': ('Options Commodity', 'Crude Oil Micro'),

    # Agriculture
    'ZC': ('Options Commodity', 'Corn'),
    'ZW': ('Options Commodity', 'Wheat'),
    'ZS': ('Options Commodity', 'Soybeans'),
    'ZM': ('Options Commodity', 'Soybean Meal'),
    'ZL': ('Options Commodity', 'Soybean Oil'),
    'CT': ('Options Commodity', 'Cotton'),
    'KC': ('Options Commodity', 'Coffee'),
    'SB': ('Options Commodity', 'Sugar'),
    'CC': ('Options Commodity', 'Cocoa'),

    # Rates/Bonds
    'ZN': ('Options Fixed Income', '10-Year Treasury'),
    'ZB': ('Options Fixed Income', '30-Year Treasury'),
    'ZF': ('Options Fixed Income', '5-Year Treasury'),
    'ZT': ('Options Fixed Income', '2-Year Treasury'),
    'GE': ('Options Fixed Income', 'Eurodollar'),

    # Currencies
    '6E': ('Options Currency', 'Euro FX'),
    '6B': ('Options Currency', 'British Pound'),
    '6J': ('Options Currency', 'Japanese Yen'),
    '6A': ('Options Currency', 'Australian Dollar'),
    '6C': ('Options Currency', 'Canadian Dollar'),
    '6S': ('Options Currency', 'Swiss Franc'),
    'DX': ('Options Currency', 'US Dollar Index'),
}

# Backward compatibility alias
KNOWN_INDEX_FUTURES = KNOWN_FUTURES


# ═══════════════════════════════════════════════════════════════════════════════
# Composite Benchmark Weights
# ═══════════════════════════════════════════════════════════════════════════════

COMPOSITE_WEIGHTS: Dict[str, Decimal] = {
    'SPY': Decimal('0.85'),
    'PUTW': Decimal('0.15'),
}


# ═══════════════════════════════════════════════════════════════════════════════
# Sector Mappings (for normalization)
# ═══════════════════════════════════════════════════════════════════════════════

# yfinance sector names -> canonical names
SECTOR_ALIASES: Dict[str, str] = {
    'Communication Services': 'Communication',
    'Consumer Cyclical': 'Consumer Discretionary',
    'Consumer Defensive': 'Consumer Staples',
    'Financial Services': 'Financials',
    'Basic Materials': 'Materials',
    'Real Estate': 'Real Estate',
}


# ═══════════════════════════════════════════════════════════════════════════════
# Month Codes for Futures
# ═══════════════════════════════════════════════════════════════════════════════

FUTURES_MONTH_CODES: Dict[str, int] = {
    'F': 1,   # January
    'G': 2,   # February
    'H': 3,   # March
    'J': 4,   # April
    'K': 5,   # May
    'M': 6,   # June
    'N': 7,   # July
    'Q': 8,   # August
    'U': 9,   # September
    'V': 10,  # October
    'X': 11,  # November
    'Z': 12,  # December
}


# ═══════════════════════════════════════════════════════════════════════════════
# Asset Class Mappings
# ═══════════════════════════════════════════════════════════════════════════════

ASSET_CLASS_DISPLAY: Dict[str, str] = {
    'STK': 'Equity',
    'OPT': 'Options',
    'FUT': 'Futures',
    'FOP': 'Futures Options',
    'ETF': 'ETF',
    'CASH': 'Cash',
    'BOND': 'Fixed Income',
}


# ═══════════════════════════════════════════════════════════════════════════════
# Account Ordering
# ═══════════════════════════════════════════════════════════════════════════════

# Accounts appear in this order in reports (by account_id)
ACCOUNT_ORDER = [
    'UXXXXXXX',   # Strategy A (Systematic) - first
    'UYYYYYYYY',  # Strategy B (Active) - second
]


def get_account_sort_key(account_id: str) -> int:
    """Get sort key for account ordering."""
    try:
        return ACCOUNT_ORDER.index(account_id)
    except ValueError:
        return 999  # Unknown accounts at end


def get_futures_sector(symbol: str) -> Tuple[str, str]:
    """
    Extract sector/industry for a futures symbol.

    Args:
        symbol: Futures symbol - can be:
            - Full format: "ESH6", "GCM25", "CLZ4"
            - Root only: "ES", "GC", "CL"

    Returns:
        Tuple of (sector, industry) or ("Unknown", "Unknown")
    """
    import re

    # First check if it's a direct root symbol (e.g., "ES", "NQ")
    if symbol.upper() in KNOWN_FUTURES:
        return KNOWN_FUTURES[symbol.upper()]

    # Match: ROOT + MONTH_CODE + YEAR
    # Root: 1-3 letters OR digit+letter (currency futures like 6J, 6E, 6B)
    # Month codes: F G H J K M N Q U V X Z
    match = re.match(r'^([A-Z]{1,3}|[0-9][A-Z])([FGHJKMNQUVXZ])(\d{1,2})', symbol.upper())
    if match:
        root = match.group(1)
        if root in KNOWN_FUTURES:
            return KNOWN_FUTURES[root]

    return ('Unknown', 'Unknown')


def is_etf(symbol: str) -> bool:
    """Check if symbol is a known ETF."""
    return symbol.upper() in KNOWN_ETFS
