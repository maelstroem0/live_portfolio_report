#!/usr/bin/env python3
"""
IBKR Flex Query XML Parser.
Parses raw XML format from IBKR Flex Activity queries.
Produces same output structure as flex_csv_parser for interchangeability.

No external dependencies - uses stdlib xml.etree.ElementTree.
"""
from datetime import datetime, date
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import pandas as pd
import logging
import xml.etree.ElementTree as ET

logger = logging.getLogger(__name__)


class FlexXMLParser:
    """
    Parse IBKR Flex Query XML files.

    Produces identical DataFrame structure to FlexCSVParser for easy swapping.

    Key XML elements:
    - EquitySummaryByReportDateInBase: Daily NAV snapshots
    - ChangeInNAV: Daily changes including TWR, deposits/withdrawals
    - MTMPerformanceSummaryUnderlying: Positions with mark prices
    - Trades: Executed trades with P/L
    - CashTransactions: Deposits, withdrawals, dividends
    """

    # Map masked account IDs to real IDs
    # XML exports mask account numbers (U***XXXX instead of UXXXXXXX)
    ACCOUNT_ID_MAP = {
        'U***XXXX': 'UXXXXXXX',
        'U***YYYY': 'UYYYYYYYY',
        'U***XXXXF': 'UXXXXXXXF',  # Sub-account
    }

    def __init__(self, xml_path: Path):
        self.xml_path = Path(xml_path)
        self.tree = None
        self.root = None

    def _unmask_account_id(self, masked_id: str) -> str:
        """Convert masked account ID to real ID."""
        return self.ACCOUNT_ID_MAP.get(masked_id, masked_id)

    def parse(self) -> Dict[str, pd.DataFrame]:
        """
        Parse the XML file into separate DataFrames by section.
        Returns dict with keys like 'nav', 'trades', 'positions', etc.
        """
        self.tree = ET.parse(self.xml_path)
        self.root = self.tree.getroot()

        result = {}

        # Parse NAV section (EquitySummaryByReportDateInBase)
        nav_data = self._parse_equity_summary()
        if nav_data:
            result['nav'] = pd.DataFrame(nav_data)
            logger.info(f"Parsed {len(result['nav'])} NAV records from XML")

        # Parse Change in NAV section
        change_nav_data = self._parse_change_in_nav()
        if change_nav_data:
            result['change_in_nav'] = pd.DataFrame(change_nav_data)
            logger.info(f"Parsed {len(result['change_in_nav'])} change-in-NAV records from XML")

        # Parse positions (MTMPerformanceSummaryUnderlying)
        positions_data = self._parse_mtm_positions()
        if positions_data:
            result['positions'] = pd.DataFrame(positions_data)
            result['mtm'] = result['positions'].copy()  # Alias for compatibility
            logger.info(f"Parsed {len(result['positions'])} position records from XML")

        # Parse trades
        trades_data = self._parse_trades()
        if trades_data:
            result['trades'] = pd.DataFrame(trades_data)
            logger.info(f"Parsed {len(result['trades'])} trade records from XML")

        # Parse cash transactions
        cash_data = self._parse_cash_transactions()
        if cash_data:
            result['cash_transactions'] = pd.DataFrame(cash_data)
            logger.info(f"Parsed {len(result['cash_transactions'])} cash transaction records from XML")

        # Parse FIFO P/L summary
        fifo_data = self._parse_fifo_summary()
        if fifo_data:
            result['fifo_pnl'] = pd.DataFrame(fifo_data)
            logger.info(f"Parsed {len(result['fifo_pnl'])} FIFO P/L records from XML")

        return result

    def _parse_equity_summary(self) -> List[Dict]:
        """Parse EquitySummaryByReportDateInBase elements into NAV records."""
        records = []

        for elem in self.root.iter('EquitySummaryByReportDateInBase'):
            record = {
                'ClientAccountID': self._unmask_account_id(elem.get('accountId', '')),
                'AccountAlias': elem.get('acctAlias', ''),
                'CurrencyPrimary': elem.get('currency', 'USD'),
                'ReportDate': self._parse_date(elem.get('reportDate')),
                'Cash': self._to_decimal(elem.get('cash')),
                'Stock': self._to_decimal(elem.get('stock')),
                'Options': self._to_decimal(elem.get('options')),
                'Bonds': self._to_decimal(elem.get('bonds')),
                'Funds': self._to_decimal(elem.get('funds')),
                'Total': self._to_decimal(elem.get('total')),
            }
            records.append(record)

        return records

    def _parse_change_in_nav(self) -> List[Dict]:
        """Parse ChangeInNAV elements."""
        records = []

        for elem in self.root.iter('ChangeInNAV'):
            record = {
                'ClientAccountID': self._unmask_account_id(elem.get('accountId', '')),
                'AccountAlias': elem.get('acctAlias', ''),
                'CurrencyPrimary': elem.get('currency', 'USD'),
                'FromDate': self._parse_date(elem.get('fromDate')),
                'ToDate': self._parse_date(elem.get('toDate')),
                'StartingValue': self._to_decimal(elem.get('startingValue')),
                'EndingValue': self._to_decimal(elem.get('endingValue')),
                'DepositsWithdrawals': self._to_decimal(elem.get('depositsWithdrawals')),
                'Dividends': self._to_decimal(elem.get('dividends')),
                'Interest': self._to_decimal(elem.get('interest')),
                'Commissions': self._to_decimal(elem.get('commissions')),
                'OtherFees': self._to_decimal(elem.get('otherFees')),
                'TWR': self._to_decimal(elem.get('twr')),
                'Mtm': self._to_decimal(elem.get('mtm')),
                'Realized': self._to_decimal(elem.get('realized')),
            }
            records.append(record)

        return records

    def _parse_mtm_positions(self) -> List[Dict]:
        """Parse MTMPerformanceSummaryUnderlying elements into position records."""
        records = []

        for elem in self.root.iter('MTMPerformanceSummaryUnderlying'):
            # Skip if no quantity (empty position)
            qty = self._to_decimal(elem.get('closeQuantity'))
            if qty is None or qty == 0:
                continue

            record = {
                'ClientAccountID': self._unmask_account_id(elem.get('accountId', '')),
                'AccountAlias': elem.get('acctAlias', ''),
                'CurrencyPrimary': 'USD',  # Not in MTM elements
                'AssetClass': elem.get('assetCategory', ''),
                'SubCategory': elem.get('subCategory', ''),
                'Symbol': elem.get('symbol', ''),
                'Description': elem.get('description', ''),
                'ISIN': elem.get('isin', ''),
                'ListingExchange': elem.get('listingExchange', ''),
                'UnderlyingSymbol': elem.get('underlyingSymbol', ''),
                'Multiplier': self._to_int(elem.get('multiplier', '1')),
                'Strike': self._to_decimal(elem.get('strike')),
                'Expiry': self._parse_date(elem.get('expiry')),
                'Put/Call': elem.get('putCall', ''),
                'ReportDate': self._parse_date(elem.get('reportDate')),
                'Quantity': qty,
                'MarkPrice': self._to_decimal(elem.get('closePrice')),
                'PositionValue': None,  # Calculate from qty * price
                'PrevClosePrice': self._to_decimal(elem.get('prevClosePrice')),
                'PreviousCloseQuantity': self._to_decimal(elem.get('prevCloseQuantity')),
                'TransactionMtm': self._to_decimal(elem.get('transactionMtm')),
                'PriorOpenMtm': self._to_decimal(elem.get('priorOpenMtm')),
                'Commissions': self._to_decimal(elem.get('commissions')),
                'Total': self._to_decimal(elem.get('total')),
                'TotalWithAccruals': self._to_decimal(elem.get('totalWithAccruals')),
            }

            # Calculate position value if not provided
            if record['PositionValue'] is None and record['Quantity'] and record['MarkPrice']:
                multiplier = record['Multiplier'] or 1
                record['PositionValue'] = float(record['Quantity']) * float(record['MarkPrice']) * multiplier

            records.append(record)

        return records

    def _parse_trades(self) -> List[Dict]:
        """Parse Trade elements."""
        records = []

        for elem in self.root.iter('Trade'):
            record = {
                'ClientAccountID': self._unmask_account_id(elem.get('accountId', '')),
                'AccountAlias': elem.get('acctAlias', ''),
                'CurrencyPrimary': elem.get('currency', 'USD'),
                'AssetClass': elem.get('assetCategory', ''),
                'SubCategory': elem.get('subCategory', ''),
                'Symbol': elem.get('symbol', ''),
                'Description': elem.get('description', ''),
                'ISIN': elem.get('isin', ''),
                'ListingExchange': elem.get('listingExchange', ''),
                'UnderlyingSymbol': elem.get('underlyingSymbol', ''),
                'TradeID': elem.get('tradeID', ''),
                'Multiplier': self._to_int(elem.get('multiplier', '1')),
                'Strike': self._to_decimal(elem.get('strike')),
                'Expiry': self._parse_date(elem.get('expiry')),
                'Put/Call': elem.get('putCall', ''),
                'TradeDate': self._parse_date(elem.get('tradeDate')),
                'DateTime': elem.get('dateTime', ''),
                'SettleDateTarget': self._parse_date(elem.get('settleDateTarget')),
                'Quantity': self._to_decimal(elem.get('quantity')),
                'TradePrice': self._to_decimal(elem.get('tradePrice')),
                'TradeMoney': self._to_decimal(elem.get('tradeMoney')),
                'Proceeds': self._to_decimal(elem.get('proceeds')),
                'IBCommission': self._to_decimal(elem.get('ibCommission')),
                'NetCash': self._to_decimal(elem.get('netCash')),
                'Open/CloseIndicator': elem.get('openCloseIndicator', ''),
                'CostBasis': self._to_decimal(elem.get('costBasis')),
                'Cost': self._to_decimal(elem.get('cost')),  # cost basis for closing trades
                'FifoPnlRealized': self._to_decimal(elem.get('fifoPnlRealized')),
                'MtmPnl': self._to_decimal(elem.get('mtmPnl')),
                'Buy/Sell': elem.get('buySell', ''),
                'IBOrderID': elem.get('ibOrderID', ''),
                'TransactionID': elem.get('transactionID', ''),
                'LevelOfDetail': elem.get('levelOfDetail', 'EXECUTION'),
            }
            records.append(record)

        return records

    def _parse_cash_transactions(self) -> List[Dict]:
        """Parse CashTransaction elements."""
        records = []

        for elem in self.root.iter('CashTransaction'):
            record = {
                'ClientAccountID': self._unmask_account_id(elem.get('accountId', '')),
                'CurrencyPrimary': elem.get('currency', 'USD'),
                'AssetClass': elem.get('assetCategory', ''),
                'Symbol': elem.get('symbol', ''),
                'Description': elem.get('description', ''),
                'Date/Time': elem.get('dateTime', ''),
                'SettleDate': self._parse_date(elem.get('settleDate')),
                'Amount': self._to_decimal(elem.get('amount')),
                'Type': elem.get('type', ''),
                'TransactionID': elem.get('transactionID', ''),
                'ReportDate': self._parse_date(elem.get('reportDate')),
            }
            records.append(record)

        return records

    def _parse_fifo_summary(self) -> List[Dict]:
        """Parse FIFOPerformanceSummary elements."""
        records = []

        for elem in self.root.iter('FIFOPerformanceSummaryUnderlying'):
            record = {
                'ClientAccountID': self._unmask_account_id(elem.get('accountId', '')),
                'AccountAlias': elem.get('acctAlias', ''),
                'AssetClass': elem.get('assetCategory', ''),
                'Symbol': elem.get('symbol', ''),
                'ReportDate': self._parse_date(elem.get('reportDate')),
                'TotalRealizedPnl': self._to_decimal(elem.get('totalFifoPnl')),
                'TotalUnrealizedPnl': self._to_decimal(elem.get('unrealizedPnl')),
                'TotalFifoPnl': self._to_decimal(elem.get('totalFifoPnl')),
            }
            if record['Symbol']:  # Only add if symbol present
                records.append(record)

        return records

    def _parse_date(self, date_str: Optional[str]) -> Optional[date]:
        """Parse YYYYMMDD date string to date object."""
        if not date_str or date_str.strip() == '':
            return None
        try:
            return datetime.strptime(date_str[:8], '%Y%m%d').date()
        except (ValueError, TypeError):
            return None

    def _to_decimal(self, value: Optional[str]) -> Optional[float]:
        """Convert string to float, handling empty strings."""
        if value is None or value.strip() == '':
            return None
        try:
            return float(value)
        except (ValueError, TypeError):
            return None

    def _to_int(self, value: Optional[str]) -> Optional[int]:
        """Convert string to int, handling empty strings."""
        if value is None or value.strip() == '':
            return None
        try:
            return int(float(value))
        except (ValueError, TypeError):
            return None


def extract_daily_nav(parsed_data: Dict[str, pd.DataFrame],
                       exclude_subaccounts: bool = True) -> pd.DataFrame:
    """
    Extract daily NAV time series from parsed Flex data.
    Same interface as flex_csv_parser.extract_daily_nav().
    """
    nav_df = parsed_data.get('nav', pd.DataFrame())

    if nav_df.empty:
        return pd.DataFrame()

    # Filter out sub-accounts (IDs ending with letters like UXXXXXXXF)
    if exclude_subaccounts and 'ClientAccountID' in nav_df.columns:
        nav_df = nav_df[~nav_df['ClientAccountID'].str.match(r'.*[A-Z]$', na=False)].copy()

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
    Same interface as flex_csv_parser.extract_cash_flows().
    """
    change_df = parsed_data.get('change_in_nav', pd.DataFrame())

    if change_df.empty or 'DepositsWithdrawals' not in change_df.columns:
        return pd.DataFrame()

    # Filter to rows with actual deposits/withdrawals
    cf_df = change_df[change_df['DepositsWithdrawals'] != 0].copy()

    if cf_df.empty:
        return pd.DataFrame()

    result = pd.DataFrame({
        'date': cf_df['ToDate'],
        'account_id': cf_df['ClientAccountID'],
        'cash_flow': cf_df['DepositsWithdrawals'],
    })

    return result.sort_values(['account_id', 'date']).reset_index(drop=True)


def extract_ibkr_twr(parsed_data: Dict[str, pd.DataFrame],
                      exclude_subaccounts: bool = True) -> pd.DataFrame:
    """
    Extract IBKR's TWR calculations from Change in NAV section.
    Same interface as flex_csv_parser.extract_ibkr_twr().
    """
    change_df = parsed_data.get('change_in_nav', pd.DataFrame())

    if change_df.empty or 'TWR' not in change_df.columns:
        return pd.DataFrame()

    # Filter out sub-accounts
    if exclude_subaccounts and 'ClientAccountID' in change_df.columns:
        change_df = change_df[~change_df['ClientAccountID'].str.match(r'.*[A-Z]$', na=False)].copy()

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
            if pd.notna(r):
                cum = (1 + cum) * (1 + r) - 1
            cumulative.append(cum)
        result.loc[mask, 'cumulative_twr'] = cumulative

    return result


def extract_positions(parsed_data: Dict[str, pd.DataFrame],
                       exclude_subaccounts: bool = True) -> pd.DataFrame:
    """
    Extract position data from MTM section.
    """
    pos_df = parsed_data.get('positions', pd.DataFrame())

    if pos_df.empty:
        return pd.DataFrame()

    # Filter out sub-accounts
    if exclude_subaccounts and 'ClientAccountID' in pos_df.columns:
        pos_df = pos_df[~pos_df['ClientAccountID'].str.match(r'.*[A-Z]$', na=False)].copy()

    return pos_df


def load_flex_xml(xml_path: Path) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Convenience function to load Flex XML and extract key data.
    Same interface as flex_csv_parser.load_flex_csv().
    """
    parser = FlexXMLParser(xml_path)
    parsed = parser.parse()

    nav_df = extract_daily_nav(parsed)
    cash_flows_df = extract_cash_flows(parsed)
    twr_df = extract_ibkr_twr(parsed)

    return nav_df, cash_flows_df, twr_df


if __name__ == '__main__':
    import sys

    logging.basicConfig(level=logging.INFO)

    if len(sys.argv) < 2:
        print("Usage: python flex_xml_parser.py <xml_file>")
        sys.exit(1)

    xml_path = Path(sys.argv[1])

    parser = FlexXMLParser(xml_path)
    parsed = parser.parse()

    print("\n=== Parsed Sections ===")
    for name, df in parsed.items():
        if not df.empty:
            print(f"{name}: {len(df)} rows")
            print(df.head(2))
            print()

    nav_df, cash_flows_df, twr_df = load_flex_xml(xml_path)

    print("\n=== Daily NAV ===")
    print(nav_df)
    print()

    print("=== Cash Flows ===")
    print(cash_flows_df)
    print()

    print("=== IBKR TWR ===")
    print(twr_df)
