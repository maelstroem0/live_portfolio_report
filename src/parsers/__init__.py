"""Parsers for external data formats."""
from .flex_csv_parser import (
    FlexCSVParser,
    extract_daily_nav,
    extract_cash_flows,
    extract_ibkr_twr,
    extract_cumulative_mtm_pnl,
    load_flex_csv,
)
from .flex_xml_parser import (
    FlexXMLParser,
    extract_daily_nav as extract_daily_nav_xml,
    extract_cash_flows as extract_cash_flows_xml,
    extract_ibkr_twr as extract_ibkr_twr_xml,
    extract_positions as extract_positions_xml,
    load_flex_xml,
)
from .activity_statement_parser import ActivityStatementParser
from .multi_account_parser import MultiAccountParser, load_multi_account_report, AccountData, MultiAccountReport

__all__ = [
    # CSV parser
    'FlexCSVParser',
    'extract_daily_nav',
    'extract_cash_flows',
    'extract_ibkr_twr',
    'extract_cumulative_mtm_pnl',
    'load_flex_csv',
    # XML parser
    'FlexXMLParser',
    'extract_daily_nav_xml',
    'extract_cash_flows_xml',
    'extract_ibkr_twr_xml',
    'extract_positions_xml',
    'load_flex_xml',
    # Activity Statement parser
    'ActivityStatementParser',
    # Multi-account parser
    'MultiAccountParser',
    'load_multi_account_report',
    'AccountData',
    'MultiAccountReport',
]
