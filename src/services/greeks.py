"""
Greeks service - Options Greeks calculation.
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass
import math
import logging
import re

import numpy as np

try:
    import yfinance as yf
    YFINANCE_AVAILABLE = True
except ImportError:
    YFINANCE_AVAILABLE = False

try:
    from scipy.stats import norm
    SCIPY_AVAILABLE = True
except ImportError:
    SCIPY_AVAILABLE = False

from ..core.contracts import GreeksData, StressTestResult

logger = logging.getLogger(__name__)

# Symbol -> Yahoo Finance ticker mapping
# Index options use ^SYMBOL, futures use XX=F format
YAHOO_SYMBOL_MAP = {
    # Index options (SPX, NDX, etc.) -> Yahoo index tickers
    'SPX': '^GSPC',   # S&P 500 Index
    'SPXW': '^GSPC',  # S&P 500 Weekly options -> same underlying
    'NDX': '^NDX',    # Nasdaq 100 Index
    'RUT': '^RUT',    # Russell 2000 Index
    'VIX': '^VIX',    # VIX Index
    'DJX': '^DJI',    # Dow Jones Index

    # Index futures -> Yahoo continuous contracts
    'ES': 'ES=F',     # S&P 500 E-mini
    'NQ': 'NQ=F',     # Nasdaq 100 E-mini
    'RTY': 'RTY=F',   # Russell 2000 E-mini
    'YM': 'YM=F',     # Dow E-mini

    # Currency futures -> Yahoo continuous contracts
    '6J': '6J=F',     # Japanese Yen
    '6E': '6E=F',     # Euro FX
    '6B': '6B=F',     # British Pound
    '6A': '6A=F',     # Australian Dollar
    '6C': '6C=F',     # Canadian Dollar
    '6S': '6S=F',     # Swiss Franc

    # Commodity futures
    'GC': 'GC=F',     # Gold
    'SI': 'SI=F',     # Silver
    'CL': 'CL=F',     # Crude Oil WTI
    'NG': 'NG=F',     # Natural Gas
    'ZB': 'ZB=F',     # 30yr Treasury
    'ZN': 'ZN=F',     # 10yr Treasury
    'ZC': 'ZC=F',     # Corn
    'ZS': 'ZS=F',     # Soybeans
    'ZW': 'ZW=F',     # Wheat
    'HG': 'HG=F',     # Copper
}

# Legacy alias
FUTURES_YAHOO_SYMBOL = YAHOO_SYMBOL_MAP


@dataclass
class OptionPosition:
    """Single option position with Greeks."""
    symbol: str
    underlying: str
    strike: float
    expiry: date
    put_call: str
    quantity: int
    multiplier: int
    underlying_price: float
    iv: float
    delta: float
    gamma: float
    theta: float
    vega: float
    position_delta: float
    position_gamma: float
    position_theta: float
    position_vega: float


class GreeksService:
    """Calculate options Greeks and stress tests."""

    def __init__(self, risk_free_rate: float = 0.05):
        self.risk_free_rate = risk_free_rate
        self._iv_cache: Dict[str, Tuple[datetime, Dict]] = {}
        self._cache_ttl = 15  # minutes

    def calculate_portfolio_greeks(
        self,
        positions: List[Dict],
        nav: Decimal
    ) -> Tuple[Optional[GreeksData], List[OptionPosition]]:
        """
        Calculate Greeks for all option positions.

        Args:
            positions: List of position dicts with option data
            nav: Portfolio NAV for % calculations

        Returns:
            Tuple of (GreeksData aggregate, list of OptionPosition details)
        """
        option_positions = []
        total_delta = 0.0
        total_gamma = 0.0
        total_theta = 0.0
        total_vega = 0.0
        total_notional = 0.0

        for pos in positions:
            if pos.get('asset_class') not in ('OPT', 'FOP'):
                continue

            # Extract option details
            underlying = pos.get('underlying_symbol') or pos.get('underlying', '')
            strike = pos.get('strike')
            expiry = pos.get('expiry')
            put_call = pos.get('put_call', 'C')
            quantity = pos.get('quantity', 0)
            multiplier = pos.get('multiplier', 100)
            symbol = pos.get('symbol', '')

            # Try OCC parsing if needed
            if not all([underlying, strike, expiry]):
                parsed = self._parse_occ_symbol(symbol)
                if parsed:
                    underlying = underlying or parsed['underlying']
                    strike = strike or parsed['strike']
                    expiry = expiry or parsed['expiry']
                    put_call = put_call or parsed['put_call']

            if not all([underlying, strike, expiry]):
                continue

            # Convert expiry
            if isinstance(expiry, str):
                try:
                    expiry = datetime.strptime(expiry, '%Y-%m-%d').date()
                except:
                    continue

            # Get underlying price
            price = self._get_underlying_price(underlying)
            if not price:
                continue

            # Get IV
            iv = self._get_iv(underlying, strike, expiry, put_call)
            if iv is None:
                iv = 0.30  # Default

            # Time to expiry
            days = (expiry - date.today()).days
            T = max(days, 1) / 365.0

            # Calculate Greeks
            greeks = self._black_scholes_greeks(price, strike, T, self.risk_free_rate, iv, put_call)

            # Position Greeks
            pos_mult = quantity * multiplier
            pos_delta = greeks['delta'] * pos_mult * price / 100
            pos_gamma = greeks['gamma'] * pos_mult * price / 100
            pos_theta = greeks['theta'] * pos_mult
            pos_vega = greeks['vega'] * pos_mult

            option_positions.append(OptionPosition(
                symbol=symbol,
                underlying=underlying,
                strike=strike,
                expiry=expiry,
                put_call=put_call,
                quantity=quantity,
                multiplier=multiplier,
                underlying_price=price,
                iv=iv,
                delta=greeks['delta'],
                gamma=greeks['gamma'],
                theta=greeks['theta'],
                vega=greeks['vega'],
                position_delta=pos_delta,
                position_gamma=pos_gamma,
                position_theta=pos_theta,
                position_vega=pos_vega
            ))

            total_delta += pos_delta
            total_gamma += pos_gamma
            total_theta += pos_theta
            total_vega += pos_vega
            total_notional += abs(quantity * multiplier * price)

        if not option_positions:
            return None, []

        nav_float = float(nav)
        greeks_data = GreeksData(
            delta=Decimal(str(total_delta)),
            gamma=Decimal(str(total_gamma)),
            theta=Decimal(str(total_theta)),
            vega=Decimal(str(total_vega)),
            delta_pct=Decimal(str(total_delta / nav_float * 100)) if nav_float else Decimal('0'),
            gamma_pct=Decimal(str(total_gamma / nav_float * 100)) if nav_float else Decimal('0'),
            theta_pct=Decimal(str(total_theta / nav_float * 100)) if nav_float else Decimal('0'),
            vega_pct=Decimal(str(total_vega / nav_float * 100)) if nav_float else Decimal('0'),
            options_count=len(option_positions),
            options_notional=Decimal(str(total_notional))
        )

        return greeks_data, option_positions

    def calculate_stress_tests(
        self,
        greeks: GreeksData,
        equity_positions: List[Dict],
        nav: Decimal,
        options_value: Decimal = None
    ) -> Tuple[StressTestResult, ...]:
        """Calculate stress test scenarios."""
        delta = float(greeks.delta)
        gamma = float(greeks.gamma)
        vega = float(greeks.vega)
        nav_float = float(nav)

        # Equity value
        equity_value = sum(
            float(p.get('position_value', 0) or 0)
            for p in equity_positions
            if p.get('asset_class') == 'STK'
        )

        max_option_loss = float(options_value) if options_value else 0
        max_equity_loss = equity_value

        def calc_pnl(move_pct: float, vix_change: float = 0) -> float:
            # Delta-gamma for options
            opt_pnl = -delta * move_pct - 0.5 * gamma * (move_pct ** 2)
            if opt_pnl < 0 and max_option_loss > 0:
                opt_pnl = max(-max_option_loss, opt_pnl)

            # Linear for equities
            eq_pnl = -equity_value * (move_pct / 100)
            if eq_pnl < 0:
                eq_pnl = max(-max_equity_loss, eq_pnl)

            # Vega
            vega_pnl = vega * vix_change if vix_change else 0

            return opt_pnl + eq_pnl + vega_pnl

        scenarios = []

        # SPY -10%
        pnl = calc_pnl(10)
        scenarios.append(StressTestResult(
            scenario_name='SPY -10%',
            description='Market crash scenario',
            spy_shock_pct=Decimal('-10'),
            vix_shock_pct=Decimal('0'),
            estimated_pnl_pct=Decimal(str(pnl / nav_float * 100)) if nav_float else Decimal('0'),
            confidence='MEDIUM'
        ))

        # SPY +10%
        pnl = calc_pnl(-10)
        scenarios.append(StressTestResult(
            scenario_name='SPY +10%',
            description='Market rally scenario',
            spy_shock_pct=Decimal('10'),
            vix_shock_pct=Decimal('0'),
            estimated_pnl_pct=Decimal(str(pnl / nav_float * 100)) if nav_float else Decimal('0'),
            confidence='MEDIUM'
        ))

        # VIX +15
        pnl = vega * 15
        scenarios.append(StressTestResult(
            scenario_name='VIX +15pts',
            description='Volatility spike',
            spy_shock_pct=Decimal('0'),
            vix_shock_pct=Decimal('15'),
            estimated_pnl_pct=Decimal(str(pnl / nav_float * 100)) if nav_float else Decimal('0'),
            confidence='MEDIUM'
        ))

        # VIX -5
        pnl = vega * -5
        scenarios.append(StressTestResult(
            scenario_name='VIX -5pts',
            description='Volatility crush',
            spy_shock_pct=Decimal('0'),
            vix_shock_pct=Decimal('-5'),
            estimated_pnl_pct=Decimal(str(pnl / nav_float * 100)) if nav_float else Decimal('0'),
            confidence='MEDIUM'
        ))

        # Combined crash
        pnl = calc_pnl(10, 15)
        scenarios.append(StressTestResult(
            scenario_name='Crash',
            description='SPY -10%, VIX +15',
            spy_shock_pct=Decimal('-10'),
            vix_shock_pct=Decimal('15'),
            estimated_pnl_pct=Decimal(str(pnl / nav_float * 100)) if nav_float else Decimal('0'),
            confidence='LOW'
        ))

        # Combined rally
        pnl = calc_pnl(-10, -5)
        scenarios.append(StressTestResult(
            scenario_name='Rally',
            description='SPY +10%, VIX -5',
            spy_shock_pct=Decimal('10'),
            vix_shock_pct=Decimal('-5'),
            estimated_pnl_pct=Decimal(str(pnl / nav_float * 100)) if nav_float else Decimal('0'),
            confidence='LOW'
        ))

        return tuple(scenarios)

    def _parse_occ_symbol(self, symbol: str) -> Optional[Dict]:
        """Parse OCC option symbol."""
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
        except:
            return None

    def _get_underlying_price(self, symbol: str) -> Optional[float]:
        """Get underlying price, with index and futures support."""
        if not YFINANCE_AVAILABLE:
            return None

        # 1. Direct symbol lookup (SPX, NDX, VIX, etc.)
        lookup_symbol = symbol.upper()
        if lookup_symbol in YAHOO_SYMBOL_MAP:
            lookup_symbol = YAHOO_SYMBOL_MAP[lookup_symbol]
        else:
            # 2. For futures contracts (ESH6, 6JH6), extract root and map
            futures_root = self._extract_futures_root(symbol)
            if futures_root and futures_root in YAHOO_SYMBOL_MAP:
                lookup_symbol = YAHOO_SYMBOL_MAP[futures_root]

        try:
            ticker = yf.Ticker(lookup_symbol)
            info = ticker.info
            price = info.get('regularMarketPrice') or info.get('previousClose')
            if not price:
                hist = ticker.history(period='1d')
                price = hist['Close'].iloc[-1] if not hist.empty else None
            return price
        except:
            return None

    def _extract_futures_root(self, symbol: str) -> Optional[str]:
        """Extract futures root from contract symbol (ESH6 -> ES, 6JH6 -> 6J)."""
        # Futures format: root + month code + year digit(s)
        # Standard: ESH6, NQM25, GCZ4 (2-3 letter root)
        # Currency: 6JH6, 6EH6 (digit + letter root)
        symbol = symbol.upper()

        # Try standard format first (2-3 letters)
        match = re.match(r'^([A-Z]{2,3})[FGHJKMNQUVXZ]\d{1,2}$', symbol)
        if match:
            return match.group(1)

        # Try currency futures format (digit + letter)
        match = re.match(r'^(\d[A-Z])[FGHJKMNQUVXZ]\d{1,2}$', symbol)
        if match:
            return match.group(1)

        return None

    def _get_iv(self, underlying: str, strike: float, expiry: date, put_call: str) -> Optional[float]:
        if not YFINANCE_AVAILABLE:
            return None

        cache_key = f"{underlying}_{expiry}"
        if cache_key in self._iv_cache:
            cached_time, data = self._iv_cache[cache_key]
            if (datetime.now() - cached_time).total_seconds() / 60 < self._cache_ttl:
                iv_dict = data['calls'] if put_call == 'C' else data['puts']
                if strike in iv_dict:
                    return iv_dict[strike]

        try:
            ticker = yf.Ticker(underlying)
            expiry_str = expiry.strftime('%Y-%m-%d')
            if expiry_str not in ticker.options:
                available = ticker.options
                if not available:
                    return None
                expiry_str = min(available, key=lambda x: abs((datetime.strptime(x, '%Y-%m-%d').date() - expiry).days))

            chain = ticker.option_chain(expiry_str)
            data = {
                'calls': chain.calls.set_index('strike')['impliedVolatility'].to_dict(),
                'puts': chain.puts.set_index('strike')['impliedVolatility'].to_dict()
            }
            self._iv_cache[cache_key] = (datetime.now(), data)

            iv_dict = data['calls'] if put_call == 'C' else data['puts']
            return iv_dict.get(strike)
        except:
            return None

    def _black_scholes_greeks(
        self,
        S: float,
        K: float,
        T: float,
        r: float,
        sigma: float,
        opt_type: str
    ) -> Dict[str, float]:
        if not SCIPY_AVAILABLE or T <= 0 or sigma <= 0 or S <= 0 or K <= 0:
            return {'delta': 0, 'gamma': 0, 'theta': 0, 'vega': 0}

        sqrt_T = math.sqrt(T)
        d1 = (math.log(S / K) + (r + 0.5 * sigma**2) * T) / (sigma * sqrt_T)
        d2 = d1 - sigma * sqrt_T

        N = norm.cdf
        n = norm.pdf
        exp_neg_rT = math.exp(-r * T)
        n_d1 = n(d1)

        if opt_type.upper() == 'C':
            delta = N(d1)
            theta = (-S * n_d1 * sigma / (2 * sqrt_T) - r * K * exp_neg_rT * N(d2)) / 365
        else:
            delta = N(d1) - 1
            theta = (-S * n_d1 * sigma / (2 * sqrt_T) + r * K * exp_neg_rT * N(-d2)) / 365

        gamma = n_d1 / (S * sigma * sqrt_T)
        vega = S * n_d1 * sqrt_T / 100

        return {'delta': delta, 'gamma': gamma, 'theta': theta, 'vega': vega}
