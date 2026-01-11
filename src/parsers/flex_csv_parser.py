#!/usr/bin/env python3
"""
IBKR Flex Query CSV Parser.
Parses the multi-section CSV format from IBKR Flex Activity queries.
Handles multi-account CSV files with repeating sections per account.
"""
from datetime import datetime, date
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import pandas as pd
import logging
from io import StringIO

logger = logging.getLogger(__name__)


class FlexCSVParser:
    """
    Parse IBKR Flex Query CSV files.

    The CSV has multiple sections with different headers, separated by header rows.
    Sections repeat for each account in multi-account exports.

    Key sections:
    - NAV in Base: Daily portfolio values (Total column = NAV)
    - Change in NAV: Daily changes including TWR, deposits/withdrawals
    - Cash Report: Cash balances
    - Trades: Executed trades with P/L
    - Open Positions: Current holdings
    - MTM P/L: Mark-to-market daily P/L
    """

    # Section detection patterns - order matters (more specific first)
    SECTION_PATTERNS = {
        'account_info': ('"ClientAccountID","AccountAlias","MasterName"', 'DateOpened'),
        'nav': ('"ReportDate"', '"Total"', '"TotalLong"'),
        'change_in_nav': ('"FromDate","ToDate","StartingValue"', '"TWR"'),
        'fifo_pnl': ('"TotalRealizedPnl"', '"TotalUnrealizedPnl"', '"TotalFifoPnl"'),
        'mtm': ('"PreviousCloseQuantity"', '"TransactionMtmPnl"', '"Total"'),
        'cash_report': ('"LevelOfDetail"', '"StartingCash"', '"EndingCash"'),
        'asset_summary': ('"Prior Period Value"', '"EndOfPeriodValue"'),
        'positions': ('"Quantity"', '"MarkPrice"', '"PositionValue"', '"FifoPnlUnrealized"'),
        'shares_held': ('"SharesAtIB"', '"SharesBorrowed"', '"SharesLent"'),
        'trades': ('"TradeID"', '"Buy/Sell"', '"FifoPnlRealized"'),
        'transaction_taxes': ('"TaxDescription"', '"TaxAmount"'),
        'realized_summary': ('"Transaction Type"', '"RealizedPnl"', '"Basis"'),
        'prior_period': ('"PriorMtmPnl"',),
        'cash_transactions': ('"Date/Time","SettleDate","Amount","Type"',),
    }

    def __init__(self, csv_path: Path):
        self.csv_path = Path(csv_path)
        self.raw_lines = []

    def parse(self) -> Dict[str, pd.DataFrame]:
        """
        Parse the CSV file into separate DataFrames by section.
        Handles multi-account files by collecting all rows per section type.

        Returns dict with keys like 'nav', 'trades', 'positions', etc.
        """
        with open(self.csv_path, 'r') as f:
            self.raw_lines = f.readlines()

        # Collect section data
        section_lines = self._collect_sections()

        result = {}

        # Parse each section
        if section_lines.get('nav'):
            result['nav'] = self._parse_nav_section(section_lines['nav'])
            logger.info(f"Parsed {len(result['nav'])} NAV records")

        if section_lines.get('change_in_nav'):
            result['change_in_nav'] = self._parse_change_nav_section(section_lines['change_in_nav'])
            logger.info(f"Parsed {len(result['change_in_nav'])} change-in-NAV records")

        if section_lines.get('trades'):
            result['trades'] = self._parse_trades_section(section_lines['trades'])
            logger.info(f"Parsed {len(result['trades'])} trade records")
            # Warn if P/L data is missing
            if 'FifoPnlRealized' in result['trades'].columns:
                pnl_sum = result['trades']['FifoPnlRealized'].fillna(0).abs().sum()
                if pnl_sum == 0:
                    logger.warning("WARNING: All FifoPnlRealized values are 0 - check if positions are closed")

        if section_lines.get('positions'):
            result['positions'] = self._parse_positions_section(section_lines['positions'])
            logger.info(f"Parsed {len(result['positions'])} position records")

        if section_lines.get('mtm'):
            result['mtm'] = self._parse_mtm_section(section_lines['mtm'])
            logger.info(f"Parsed {len(result['mtm'])} MTM records")

        if section_lines.get('fifo_pnl'):
            result['fifo_pnl'] = self._parse_fifo_pnl_section(section_lines['fifo_pnl'])
            logger.info(f"Parsed {len(result['fifo_pnl'])} FIFO P/L records")

        if section_lines.get('cash_report'):
            result['cash_report'] = self._parse_cash_report_section(section_lines['cash_report'])

        if section_lines.get('cash_transactions'):
            result['cash_transactions'] = self._parse_cash_transactions_section(section_lines['cash_transactions'])

        if section_lines.get('realized_summary'):
            result['realized_summary'] = self._parse_realized_summary_section(section_lines['realized_summary'])
            logger.info(f"Parsed {len(result['realized_summary'])} realized summary records")

        return result

    def _detect_section(self, line: str) -> Optional[str]:
        """Detect which section a header line belongs to."""
        for section_name, patterns in self.SECTION_PATTERNS.items():
            if all(p in line for p in patterns):
                return section_name
        return None

    def _collect_sections(self) -> Dict[str, List[str]]:
        """
        Split CSV into sections, collecting all rows per section type.
        Handles multiple accounts by appending rows (not overwriting).
        """
        section_lines = {name: [] for name in self.SECTION_PATTERNS.keys()}
        current_section = None
        current_header = None

        for line in self.raw_lines:
            line = line.strip()
            if not line:
                continue

            # Check if this is a header line
            if line.startswith('"ClientAccountID"') or line.startswith('"Date/Time"'):
                detected = self._detect_section(line)
                if detected:
                    current_section = detected
                    current_header = line
                    # Add header only if this section doesn't have it yet
                    if not section_lines[current_section] or section_lines[current_section][0] != line:
                        if not section_lines[current_section]:
                            section_lines[current_section].append(line)
                    continue
                else:
                    # Unknown header - stop current section
                    current_section = None
                    continue

            # Add data rows to current section
            if current_section and not line.startswith('"ClientAccountID"'):
                section_lines[current_section].append(line)

        # Log what we found
        for name, lines in section_lines.items():
            if lines:
                logger.debug(f"Section {name}: {len(lines)} lines (including header)")

        return section_lines

    def _parse_nav_section(self, lines: List[str]) -> pd.DataFrame:
        """Parse NAV section into DataFrame."""
        if not lines:
            return pd.DataFrame()

        csv_text = '\n'.join(lines)
        df = pd.read_csv(StringIO(csv_text), on_bad_lines='skip')

        # Filter to relevant columns
        cols_to_keep = ['ClientAccountID', 'AccountAlias', 'CurrencyPrimary', 'ReportDate',
                        'Cash', 'Stock', 'Options', 'Bonds', 'Funds', 'Total']
        cols_available = [c for c in cols_to_keep if c in df.columns]
        df = df[cols_available].copy()

        # Remove header repeats
        if 'ReportDate' in df.columns:
            df = df[df['ReportDate'] != 'ReportDate'].copy()
            df['ReportDate'] = pd.to_datetime(df['ReportDate'], format='%Y%m%d', errors='coerce').dt.date

        # Convert numeric columns
        for col in ['Cash', 'Stock', 'Options', 'Bonds', 'Funds', 'Total']:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')

        return df

    def _parse_change_nav_section(self, lines: List[str]) -> pd.DataFrame:
        """Parse Change in NAV section into DataFrame."""
        if not lines:
            return pd.DataFrame()

        csv_text = '\n'.join(lines)
        df = pd.read_csv(StringIO(csv_text), on_bad_lines='skip')

        # Filter to relevant columns
        cols_to_keep = ['ClientAccountID', 'AccountAlias', 'CurrencyPrimary',
                        'FromDate', 'ToDate', 'StartingValue', 'EndingValue',
                        'DepositsWithdrawals', 'Dividends', 'Interest',
                        'Commissions', 'OtherFees', 'TWR', 'Mtm', 'Realized']
        cols_available = [c for c in cols_to_keep if c in df.columns]
        df = df[cols_available].copy()

        # Remove header repeats
        if 'FromDate' in df.columns:
            df = df[df['FromDate'] != 'FromDate'].copy()

        # Parse dates
        for col in ['FromDate', 'ToDate']:
            if col in df.columns:
                df[col] = pd.to_datetime(df[col], format='%Y%m%d', errors='coerce').dt.date

        # Convert numeric columns
        numeric_cols = ['StartingValue', 'EndingValue', 'DepositsWithdrawals',
                       'Dividends', 'Interest', 'Commissions', 'OtherFees', 'TWR', 'Mtm', 'Realized']
        for col in numeric_cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')

        return df

    def _parse_trades_section(self, lines: List[str]) -> pd.DataFrame:
        """Parse Trades section into DataFrame."""
        if not lines:
            return pd.DataFrame()

        csv_text = '\n'.join(lines)

        try:
            df = pd.read_csv(StringIO(csv_text), on_bad_lines='skip')
        except Exception as e:
            logger.warning(f"Error parsing trades: {e}")
            return pd.DataFrame()

        # Filter to EXECUTION level only (not SUMMARY/ASSET_SUMMARY rows)
        if 'LevelOfDetail' in df.columns:
            df = df[df['LevelOfDetail'] == 'EXECUTION'].copy()

        # Filter to relevant columns - include all P/L columns
        cols_to_keep = [
            'ClientAccountID', 'AccountAlias', 'CurrencyPrimary',
            'AssetClass', 'SubCategory', 'Symbol', 'Description',
            'ISIN', 'ListingExchange', 'UnderlyingSymbol',
            'TradeID', 'Multiplier', 'Strike', 'Expiry', 'Put/Call',
            'TradeDate', 'DateTime', 'SettleDateTarget',
            'Quantity', 'TradePrice', 'TradeMoney', 'Proceeds',
            'IBCommission', 'NetCash', 'Open/CloseIndicator',
            'CostBasis', 'FifoPnlRealized', 'MtmPnl', 'Buy/Sell',
            'IBOrderID', 'TransactionID', 'LevelOfDetail',
        ]
        cols_available = [c for c in cols_to_keep if c in df.columns]
        df = df[cols_available].copy()

        # Parse dates
        if 'TradeDate' in df.columns:
            df = df[df['TradeDate'] != 'TradeDate'].copy()
            df['TradeDate'] = pd.to_datetime(df['TradeDate'], format='%Y%m%d', errors='coerce').dt.date

        if 'Expiry' in df.columns:
            df['Expiry'] = pd.to_datetime(df['Expiry'], format='%Y%m%d', errors='coerce').dt.date

        # Convert numeric columns
        numeric_cols = ['Quantity', 'TradePrice', 'TradeMoney', 'Proceeds',
                       'IBCommission', 'NetCash', 'CostBasis', 'FifoPnlRealized',
                       'MtmPnl', 'Multiplier', 'Strike']
        for col in numeric_cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')

        return df

    def _parse_positions_section(self, lines: List[str]) -> pd.DataFrame:
        """Parse Open Positions section into DataFrame."""
        if not lines:
            return pd.DataFrame()

        csv_text = '\n'.join(lines)

        try:
            df = pd.read_csv(StringIO(csv_text), on_bad_lines='skip')
        except Exception as e:
            logger.warning(f"Error parsing positions: {e}")
            return pd.DataFrame()

        # Filter to SUMMARY level (not LOT details)
        if 'LevelOfDetail' in df.columns:
            df = df[df['LevelOfDetail'] == 'SUMMARY'].copy()

        # Filter to relevant columns
        cols_to_keep = [
            'ClientAccountID', 'AccountAlias', 'CurrencyPrimary',
            'AssetClass', 'SubCategory', 'Symbol', 'Description',
            'ISIN', 'ListingExchange', 'UnderlyingSymbol',
            'Multiplier', 'Strike', 'Expiry', 'Put/Call',
            'ReportDate', 'Quantity', 'MarkPrice', 'PositionValue',
            'OpenPrice', 'CostBasisPrice', 'CostBasisMoney',
            'PercentOfNAV', 'FifoPnlUnrealized', 'Side',
        ]
        cols_available = [c for c in cols_to_keep if c in df.columns]
        df = df[cols_available].copy()

        # Parse dates
        if 'ReportDate' in df.columns:
            df = df[df['ReportDate'] != 'ReportDate'].copy()
            df['ReportDate'] = pd.to_datetime(df['ReportDate'], format='%Y%m%d', errors='coerce').dt.date

        if 'Expiry' in df.columns:
            df['Expiry'] = pd.to_datetime(df['Expiry'], format='%Y%m%d', errors='coerce').dt.date

        # Convert numeric columns
        numeric_cols = ['Quantity', 'MarkPrice', 'PositionValue', 'OpenPrice',
                       'CostBasisPrice', 'CostBasisMoney', 'PercentOfNAV',
                       'FifoPnlUnrealized', 'Multiplier', 'Strike']
        for col in numeric_cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')

        return df

    def _parse_mtm_section(self, lines: List[str]) -> pd.DataFrame:
        """Parse MTM (Mark-to-Market) P/L section into DataFrame."""
        if not lines:
            return pd.DataFrame()

        csv_text = '\n'.join(lines)

        try:
            df = pd.read_csv(StringIO(csv_text), on_bad_lines='skip')
        except Exception as e:
            logger.warning(f"Error parsing MTM section: {e}")
            return pd.DataFrame()

        # Filter to relevant columns
        cols_to_keep = [
            'ClientAccountID', 'AccountAlias', 'CurrencyPrimary',
            'AssetClass', 'SubCategory', 'Symbol', 'Description',
            'UnderlyingSymbol', 'Multiplier', 'Strike', 'Expiry', 'Put/Call',
            'ReportDate', 'PreviousCloseQuantity', 'PrevClosePrice',
            'CloseQuantity', 'ClosePrice', 'TransactionMtmPnl',
            'PriorOpenMtmPnl', 'Commissions', 'Total', 'TotalWithAccruals',
        ]
        cols_available = [c for c in cols_to_keep if c in df.columns]
        df = df[cols_available].copy()

        # Remove header repeats
        if 'ReportDate' in df.columns:
            df = df[df['ReportDate'] != 'ReportDate'].copy()
            df = df[~df['ReportDate'].isna()].copy()
            df['ReportDate'] = pd.to_datetime(df['ReportDate'], format='%Y%m%d', errors='coerce').dt.date

        if 'Expiry' in df.columns:
            df['Expiry'] = pd.to_datetime(df['Expiry'], format='%Y%m%d', errors='coerce').dt.date

        # Convert numeric columns
        numeric_cols = ['PreviousCloseQuantity', 'PrevClosePrice', 'CloseQuantity',
                       'ClosePrice', 'TransactionMtmPnl', 'PriorOpenMtmPnl',
                       'Commissions', 'Total', 'TotalWithAccruals',
                       'Multiplier', 'Strike']
        for col in numeric_cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')

        return df

    def _parse_fifo_pnl_section(self, lines: List[str]) -> pd.DataFrame:
        """Parse FIFO P/L summary section."""
        if not lines:
            return pd.DataFrame()

        csv_text = '\n'.join(lines)

        try:
            df = pd.read_csv(StringIO(csv_text), on_bad_lines='skip')
        except Exception as e:
            logger.warning(f"Error parsing FIFO P/L: {e}")
            return pd.DataFrame()

        # Filter to relevant columns
        cols_to_keep = [
            'ClientAccountID', 'AccountAlias', 'AssetClass', 'Symbol',
            'ReportDate', 'TotalRealizedPnl', 'TotalUnrealizedPnl', 'TotalFifoPnl',
            'RealizedShortTermProfit', 'RealizedShortTermLoss',
            'RealizedLongTermProfit', 'RealizedLongTermLoss',
        ]
        cols_available = [c for c in cols_to_keep if c in df.columns]
        df = df[cols_available].copy()

        if 'ReportDate' in df.columns:
            df = df[df['ReportDate'] != 'ReportDate'].copy()
            df['ReportDate'] = pd.to_datetime(df['ReportDate'], format='%Y%m%d', errors='coerce').dt.date

        # Convert numeric columns
        for col in ['TotalRealizedPnl', 'TotalUnrealizedPnl', 'TotalFifoPnl']:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')

        return df

    def _parse_realized_summary_section(self, lines: List[str]) -> pd.DataFrame:
        """Parse the Realized P/L Summary section (has RealizedPnl column)."""
        if not lines:
            return pd.DataFrame()

        csv_text = '\n'.join(lines)

        try:
            df = pd.read_csv(StringIO(csv_text), on_bad_lines='skip')
        except Exception as e:
            logger.warning(f"Error parsing realized summary: {e}")
            return pd.DataFrame()

        # Filter to relevant columns
        cols_to_keep = [
            'ClientAccountID', 'AccountAlias', 'AssetClass', 'Symbol',
            'Date', 'Transaction Type', 'Quantity', 'Trade Price',
            'Close Price', 'Proceeds', 'Comm/Tax', 'Basis',
            'RealizedPnl', 'FxPnl', 'MtmPnl', 'TradeID',
        ]
        cols_available = [c for c in cols_to_keep if c in df.columns]
        df = df[cols_available].copy()

        # Parse date
        if 'Date' in df.columns:
            df = df[df['Date'] != 'Date'].copy()
            df['Date'] = pd.to_datetime(df['Date'], errors='coerce').dt.date

        # Convert numeric columns
        for col in ['Quantity', 'Trade Price', 'Close Price', 'Proceeds',
                    'Comm/Tax', 'Basis', 'RealizedPnl', 'FxPnl', 'MtmPnl']:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')

        return df

    def _parse_cash_report_section(self, lines: List[str]) -> pd.DataFrame:
        """Parse Cash Report section into DataFrame."""
        if not lines:
            return pd.DataFrame()

        csv_text = '\n'.join(lines)

        try:
            df = pd.read_csv(StringIO(csv_text), on_bad_lines='skip')
        except Exception as e:
            logger.warning(f"Error parsing cash report: {e}")
            return pd.DataFrame()

        # Filter to relevant columns
        cols_to_keep = ['ClientAccountID', 'CurrencyPrimary', 'LevelOfDetail',
                        'FromDate', 'ToDate', 'StartingCash', 'EndingCash',
                        'Deposits', 'Withdrawals', 'Deposit/Withdrawals',
                        'Dividends', 'BrokerInterest', 'Commissions']
        cols_available = [c for c in cols_to_keep if c in df.columns]
        df = df[cols_available].copy()

        # Remove header rows
        if 'FromDate' in df.columns:
            df = df[df['FromDate'] != 'FromDate'].copy()

        # Parse dates
        for col in ['FromDate', 'ToDate']:
            if col in df.columns:
                try:
                    df[col] = pd.to_datetime(df[col], format='%Y%m%d', errors='coerce').dt.date
                except Exception:
                    pass

        return df

    def _parse_cash_transactions_section(self, lines: List[str]) -> pd.DataFrame:
        """Parse Cash Transactions section into DataFrame."""
        if not lines:
            return pd.DataFrame()

        csv_text = '\n'.join(lines)

        try:
            df = pd.read_csv(StringIO(csv_text), on_bad_lines='skip')
        except Exception as e:
            logger.warning(f"Error parsing cash transactions: {e}")
            return pd.DataFrame()

        # Filter to relevant columns
        cols_to_keep = ['ClientAccountID', 'CurrencyPrimary', 'AssetClass',
                        'Symbol', 'Description', 'Date/Time', 'SettleDate',
                        'Amount', 'Type', 'TransactionID', 'ReportDate']
        cols_available = [c for c in cols_to_keep if c in df.columns]
        df = df[cols_available].copy()

        # Remove header rows
        if 'ReportDate' in df.columns:
            df = df[df['ReportDate'] != 'ReportDate'].copy()
            df['ReportDate'] = pd.to_datetime(df['ReportDate'], format='%Y%m%d', errors='coerce').dt.date

        if 'Amount' in df.columns:
            df['Amount'] = pd.to_numeric(df['Amount'], errors='coerce')

        return df


def extract_cumulative_mtm_pnl(parsed_data: Dict[str, pd.DataFrame],
                                exclude_subaccounts: bool = True) -> pd.DataFrame:
    """
    Extract cumulative MTM P/L per symbol over the report period.

    Sums up daily MTM P/L (Total column) per symbol to get cumulative unrealized P/L.

    Returns DataFrame with columns:
    - account_id, symbol, asset_class, cumulative_pnl
    """
    mtm_df = parsed_data.get('mtm', pd.DataFrame())

    if mtm_df.empty or 'Total' not in mtm_df.columns:
        return pd.DataFrame()

    # Filter out sub-accounts
    if exclude_subaccounts and 'ClientAccountID' in mtm_df.columns:
        mtm_df = mtm_df[~mtm_df['ClientAccountID'].str.match(r'.*[A-Z]$')].copy()

    # Filter out CASH rows (they're FX movements, not position P/L)
    if 'AssetClass' in mtm_df.columns:
        mtm_df = mtm_df[mtm_df['AssetClass'] != 'CASH'].copy()

    if mtm_df.empty:
        return pd.DataFrame()

    # Sum Total P/L per account/symbol
    grouped = mtm_df.groupby(['ClientAccountID', 'Symbol']).agg({
        'Total': 'sum',
        'AssetClass': 'first',
    }).reset_index()

    result = pd.DataFrame({
        'account_id': grouped['ClientAccountID'],
        'symbol': grouped['Symbol'],
        'asset_class': grouped['AssetClass'],
        'cumulative_pnl': grouped['Total'],
    })

    return result


def extract_daily_nav(parsed_data: Dict[str, pd.DataFrame],
                       exclude_subaccounts: bool = True) -> pd.DataFrame:
    """
    Extract daily NAV time series from parsed Flex data.

    Args:
        parsed_data: Dict from FlexCSVParser.parse()
        exclude_subaccounts: If True, filter out accounts ending with letters (e.g., UXXXXXXXF)

    Returns DataFrame with columns: date, account_id, account_name, nav, cash, stock
    """
    nav_df = parsed_data.get('nav', pd.DataFrame())

    if nav_df.empty:
        return pd.DataFrame()

    # Filter out sub-accounts (IDs ending with letters like UXXXXXXXF)
    if exclude_subaccounts and 'ClientAccountID' in nav_df.columns:
        nav_df = nav_df[~nav_df['ClientAccountID'].str.match(r'.*[A-Z]$')].copy()

    result = pd.DataFrame({
        'date': nav_df['ReportDate'],
        'account_id': nav_df['ClientAccountID'],
        'account_name': nav_df.get('AccountAlias', nav_df['ClientAccountID']),
        'nav': nav_df['Total'],
        'cash': nav_df.get('Cash', 0),
        'stock': nav_df.get('Stock', 0),
        'options': nav_df.get('Options', 0),
    })

    # Deduplicate: keep last row for each account/date combo
    result = result.drop_duplicates(subset=['account_id', 'date'], keep='last')

    return result.sort_values(['account_id', 'date']).reset_index(drop=True)


def extract_cash_flows(parsed_data: Dict[str, pd.DataFrame]) -> pd.DataFrame:
    """
    Extract deposits and withdrawals from Change in NAV section.

    Returns DataFrame with columns: date, account_id, cash_flow
    """
    change_df = parsed_data.get('change_in_nav', pd.DataFrame())

    if change_df.empty or 'DepositsWithdrawals' not in change_df.columns:
        return pd.DataFrame()

    # Filter to rows with actual deposits/withdrawals
    cf_df = change_df[change_df['DepositsWithdrawals'] != 0].copy()

    if cf_df.empty:
        return pd.DataFrame()

    result = pd.DataFrame({
        'date': cf_df['ToDate'],  # Use ToDate as the cash flow date
        'account_id': cf_df['ClientAccountID'],
        'cash_flow': cf_df['DepositsWithdrawals'],
    })

    return result.sort_values(['account_id', 'date']).reset_index(drop=True)


def extract_ibkr_twr(parsed_data: Dict[str, pd.DataFrame],
                      exclude_subaccounts: bool = True) -> pd.DataFrame:
    """
    Extract IBKR's TWR calculations from Change in NAV section.

    Args:
        parsed_data: Dict from FlexCSVParser.parse()
        exclude_subaccounts: If True, filter out accounts ending with letters

    Returns DataFrame with columns: date, account_id, daily_twr, cumulative_twr
    """
    change_df = parsed_data.get('change_in_nav', pd.DataFrame())

    if change_df.empty or 'TWR' not in change_df.columns:
        return pd.DataFrame()

    # Filter out sub-accounts
    if exclude_subaccounts and 'ClientAccountID' in change_df.columns:
        change_df = change_df[~change_df['ClientAccountID'].str.match(r'.*[A-Z]$')].copy()

    # Deduplicate
    change_df = change_df.drop_duplicates(subset=['ClientAccountID', 'ToDate'], keep='last')

    result = pd.DataFrame({
        'date': change_df['ToDate'],
        'account_id': change_df['ClientAccountID'],
        'daily_twr': change_df['TWR'] / 100,  # Convert from percentage
        'starting_value': change_df.get('StartingValue', 0),
        'ending_value': change_df.get('EndingValue', 0),
    })

    # Calculate cumulative TWR per account
    result = result.sort_values(['account_id', 'date']).reset_index(drop=True)
    result['cumulative_twr'] = 0.0
    for account_id in result['account_id'].unique():
        mask = result['account_id'] == account_id
        daily_returns = result.loc[mask, 'daily_twr'].values
        cumulative = []
        cum = 0
        for r in daily_returns:
            cum = (1 + cum) * (1 + r) - 1
            cumulative.append(cum)
        result.loc[mask, 'cumulative_twr'] = cumulative

    return result


def load_flex_csv(csv_path: Path) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Convenience function to load Flex CSV and extract key data.

    Returns:
        nav_df: Daily NAV data
        cash_flows_df: Deposits/withdrawals
        twr_df: IBKR's TWR calculations
    """
    parser = FlexCSVParser(csv_path)
    parsed = parser.parse()

    nav_df = extract_daily_nav(parsed)
    cash_flows_df = extract_cash_flows(parsed)
    twr_df = extract_ibkr_twr(parsed)

    return nav_df, cash_flows_df, twr_df


if __name__ == '__main__':
    import sys

    logging.basicConfig(level=logging.INFO)

    if len(sys.argv) < 2:
        print("Usage: python flex_csv_parser.py <csv_file>")
        sys.exit(1)

    csv_path = Path(sys.argv[1])

    parser = FlexCSVParser(csv_path)
    parsed = parser.parse()

    print("\n=== Parsed Sections ===")
    for name, df in parsed.items():
        if not df.empty:
            print(f"{name}: {len(df)} rows")
            print(df.head(2))
            print()

    nav_df, cash_flows_df, twr_df = load_flex_csv(csv_path)

    print("\n=== Daily NAV ===")
    print(nav_df)
    print()

    print("=== Cash Flows ===")
    print(cash_flows_df)
    print()

    print("=== IBKR TWR ===")
    print(twr_df)
