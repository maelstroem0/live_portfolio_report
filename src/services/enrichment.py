"""
Enrichment service - Sector/industry lookup for positions.
"""
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Optional, Tuple
import json
import logging
import time
import re

try:
    import yfinance as yf
    YFINANCE_AVAILABLE = True
except ImportError:
    YFINANCE_AVAILABLE = False

from ..core.config import ENRICHMENT_DIR
from ..core.reference_data import KNOWN_ETFS, KNOWN_FUTURES, INDEX_SYMBOLS, get_futures_sector

logger = logging.getLogger(__name__)

# Rate limiting
RATE_LIMIT_CALLS = 100
RATE_LIMIT_WINDOW = 60  # seconds
CACHE_EXPIRY_DAYS = 7


class EnrichmentService:
    """Lookup sector/industry data for symbols."""

    def __init__(self, cache_dir: Path = ENRICHMENT_DIR):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._call_times = []
        self._failed_symbols = set()

    def get_sector(self, symbol: str, asset_class: str = 'STK') -> Tuple[str, str]:
        """
        Get sector and industry for a symbol.

        Args:
            symbol: Ticker symbol (underlying for derivatives)
            asset_class: Asset class (STK, OPT, ETF, FUT, FOP)

        Returns:
            Tuple of (sector, industry)
        """
        # Handle derivatives - FOP, FUT, OPT
        if asset_class in ('FOP', 'FUT', 'OPT'):
            # Index options (SPX, NDX, etc)
            if symbol.upper() in INDEX_SYMBOLS:
                return 'Options Index', symbol.upper()

            # Futures and futures options - check KNOWN_FUTURES
            sector, industry = get_futures_sector(symbol)
            if sector != 'Unknown':
                return sector, industry

            # OPT on ETFs -> "Options Equity"
            if asset_class == 'OPT' and symbol in KNOWN_ETFS:
                return 'Options Equity', symbol

            # OPT on regular stocks -> "Options Equity"
            if asset_class == 'OPT':
                return 'Options Equity', symbol

        # Check cache
        cached = self._get_cached(symbol)
        if cached:
            return cached['sector'], cached['industry']

        # Known ETFs
        if symbol in KNOWN_ETFS or asset_class == 'ETF':
            self._set_cached(symbol, 'Index/ETF', 'Exchange Traded Fund', 'inferred')
            return 'Index/ETF', 'Exchange Traded Fund'

        # Skip if previously failed
        if symbol in self._failed_symbols:
            return 'Unknown', 'Unknown'

        # Fetch from yfinance
        if not YFINANCE_AVAILABLE:
            return 'Unknown', 'Unknown'

        try:
            self._rate_limit()
            ticker = yf.Ticker(symbol)
            info = ticker.info

            sector = info.get('sector', 'Unknown')
            industry = info.get('industry', 'Unknown')

            # Check if ETF
            if info.get('quoteType') == 'ETF':
                sector = 'Index/ETF'
                industry = 'Exchange Traded Fund'

            self._set_cached(symbol, sector, industry, 'yfinance')
            return sector, industry

        except Exception as e:
            logger.warning(f"Failed to enrich {symbol}: {e}")
            self._failed_symbols.add(symbol)
            return 'Unknown', 'Unknown'

    def enrich_positions(self, positions: list) -> Dict[str, Dict]:
        """
        Enrich positions with sector/industry data.

        Args:
            positions: List of position dicts

        Returns:
            Dict mapping symbol -> {sector, industry}
        """
        result = {}
        for pos in positions:
            symbol = pos.get('underlying', pos.get('symbol', ''))
            if not symbol or symbol in result:
                continue

            asset_class = pos.get('asset_class', 'STK')
            sector, industry = self.get_sector(symbol, asset_class)
            result[symbol] = {'sector': sector, 'industry': industry}

        return result

    def _cache_path(self, symbol: str) -> Path:
        safe = symbol.replace('/', '_').replace('\\', '_')
        return self.cache_dir / f"{safe}.json"

    def _get_cached(self, symbol: str) -> Optional[Dict]:
        path = self._cache_path(symbol)
        if not path.exists():
            return None

        try:
            with open(path) as f:
                data = json.load(f)
                updated = datetime.fromisoformat(data['updated'])
                if datetime.now() - updated > timedelta(days=CACHE_EXPIRY_DAYS):
                    return None
                return data
        except (json.JSONDecodeError, KeyError):
            return None

    def _set_cached(self, symbol: str, sector: str, industry: str, source: str):
        path = self._cache_path(symbol)
        data = {
            'symbol': symbol,
            'sector': sector,
            'industry': industry,
            'updated': datetime.now().isoformat(),
            'source': source
        }
        with open(path, 'w') as f:
            json.dump(data, f, indent=2)

    def _rate_limit(self):
        now = time.time()
        self._call_times = [t for t in self._call_times if now - t < RATE_LIMIT_WINDOW]

        if len(self._call_times) >= RATE_LIMIT_CALLS:
            sleep_time = RATE_LIMIT_WINDOW - (now - self._call_times[0])
            if sleep_time > 0:
                logger.info(f"Rate limit, sleeping {sleep_time:.1f}s")
                time.sleep(sleep_time)

        self._call_times.append(time.time())
