"""Symbol utilities for parsing and normalizing."""
import re
from typing import Optional, Dict


def normalize_option_symbol(symbol: str) -> str:
    """
    Normalize option symbol for matching.

    Handles IBKR format mismatch:
    - Positions: 8-digit strike (OCC standard: strike * 1000)
    - Trades: 7-digit strike (older format: strike * 100)

    Returns canonical format: TICKER|YYMMDD|C/P|strike_dollars
    """
    if not symbol:
        return symbol

    symbol = symbol.strip()
    pattern = r'^([A-Z]+\s*)(\d{6})([CP])(\d+)'
    match = re.match(pattern, symbol)

    if not match:
        return symbol

    ticker = match.group(1).strip().upper()
    date_part = match.group(2)
    opt_type = match.group(3)
    strike_str = match.group(4)

    # Convert strike to dollar value based on length
    strike_int = int(strike_str)
    if len(strike_str) == 8:
        # OCC format: divide by 1000
        strike_val = strike_int / 1000
    elif len(strike_str) == 7:
        # IBKR trade format: divide by 100
        strike_val = strike_int / 100
    else:
        # Unknown format - assume OCC
        strike_val = strike_int / 1000

    return f"{ticker}|{date_part}|{opt_type}|{strike_val:.2f}"


def extract_underlying(symbol: str, asset_class: str = 'STK') -> str:
    """
    Extract underlying symbol from various formats.

    For options: Returns underlying ticker
    For futures: Returns root symbol
    For stocks/ETFs: Returns symbol as-is
    """
    if not symbol:
        return symbol

    symbol = symbol.strip()

    # Options (OCC format)
    if asset_class == 'OPT':
        # AAPL251017C00150000 -> AAPL
        match = re.match(r'^([A-Z]{1,6})\d{6}[CP]\d+', symbol.replace(' ', ''))
        if match:
            return match.group(1)

    # Futures (root + month + year)
    if asset_class in ('FUT', 'FOP'):
        # ESH6 -> ES, GCM25 -> GC
        match = re.match(r'^([A-Z]{1,3})[FGHJKMNQUVXZ]\d{1,2}', symbol)
        if match:
            return match.group(1)

    return symbol


def parse_occ_symbol(symbol: str) -> Optional[Dict]:
    """
    Parse OCC option symbol format.

    Format: SYMBOL(1-6) + YYMMDD(6) + P/C(1) + Strike*1000(8)
    Example: AAPL251017C00150000 = AAPL Oct 17 2025 $150 Call

    Returns dict with underlying, expiry, put_call, strike or None.
    """
    from datetime import datetime

    if not symbol or len(symbol) < 15:
        return None

    symbol = symbol.replace(' ', '')
    pattern = r'^([A-Z]{1,6})(\d{6})([CP])(\d{8})$'
    match = re.match(pattern, symbol)

    if not match:
        return None

    try:
        return {
            'underlying': match.group(1),
            'expiry': datetime.strptime('20' + match.group(2), '%Y%m%d').date(),
            'put_call': match.group(3),
            'strike': int(match.group(4)) / 1000.0
        }
    except (ValueError, AttributeError):
        return None


def is_option_symbol(symbol: str) -> bool:
    """Check if symbol looks like an option."""
    if not symbol:
        return False
    symbol = symbol.replace(' ', '')
    return bool(re.match(r'^[A-Z]{1,6}\d{6}[CP]\d+$', symbol))


def is_futures_symbol(symbol: str) -> bool:
    """Check if symbol looks like a futures contract."""
    if not symbol:
        return False
    return bool(re.match(r'^[A-Z]{1,3}[FGHJKMNQUVXZ]\d{1,2}$', symbol))
