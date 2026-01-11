"""Date utilities."""
from datetime import date, datetime, timedelta
from typing import Optional, List
import re


def parse_date(date_str: str) -> Optional[date]:
    """
    Parse various date formats into a date object.

    Supports: YYYY-MM-DD, YYYYMMDD, MM/DD/YYYY, DD-MM-YYYY
    """
    if not date_str:
        return None

    date_str = date_str.strip()

    formats = [
        '%Y-%m-%d',
        '%Y%m%d',
        '%m/%d/%Y',
        '%d-%m-%Y',
        '%d/%m/%Y',
    ]

    for fmt in formats:
        try:
            return datetime.strptime(date_str, fmt).date()
        except ValueError:
            continue

    return None


def format_date(d: date, fmt: str = '%Y-%m-%d') -> str:
    """Format date to string."""
    return d.strftime(fmt)


def get_trading_days(start: date, end: date) -> int:
    """
    Estimate number of trading days between dates.

    Uses 252/365 approximation - not exact but close enough for metrics.
    """
    days = (end - start).days
    return int(days * 252 / 365)


def get_ytd_start(ref_date: date = None) -> date:
    """Get start of year for YTD calculations."""
    ref = ref_date or date.today()
    return ref.replace(month=1, day=1)


def get_mtd_start(ref_date: date = None) -> date:
    """Get start of month for MTD calculations."""
    ref = ref_date or date.today()
    return ref.replace(day=1)


def get_qtd_start(ref_date: date = None) -> date:
    """Get start of quarter for QTD calculations."""
    ref = ref_date or date.today()
    q_month = ((ref.month - 1) // 3) * 3 + 1
    return ref.replace(month=q_month, day=1)


def is_weekend(d: date) -> bool:
    """Check if date is a weekend."""
    return d.weekday() >= 5


def get_previous_business_day(d: date) -> date:
    """Get previous business day (skips weekends)."""
    d = d - timedelta(days=1)
    while is_weekend(d):
        d = d - timedelta(days=1)
    return d
