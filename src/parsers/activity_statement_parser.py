#!/usr/bin/env python3
"""
IBKR Activity Statement CSV Parser.

Parses the section-based CSV format from IBKR Activity Statements.
Format: SectionName,Header/Data,Field1,Field2,...

Key sections:
- Net Asset Value: NAV breakdown by asset class
- Change in NAV: P/L breakdown (MTM, dividends, interest, fees, etc.)
- Trades: Executed trades with FIFO Basis and Realized P/L
- Open Positions: Current holdings with Cost Price, Cost Basis, Unrealized P/L
- Realized & Unrealized Performance Summary: Per-symbol FIFO P/L
- Dividends: Dividend income
- Interest: Interest charges/credits
- Fees: Data fees, other fees
- Withholding Tax: Tax withheld
- Cash Report: Cash movements summary
"""
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, List, Optional, Any
import logging
import re

logger = logging.getLogger(__name__)


class ActivityStatementParser:
    """
    Parse IBKR Activity Statement CSV files.

    Format: Each row starts with section name, then Header/Data indicator.
    Example:
        Trades,Header,DataDiscriminator,Asset Category,Currency,Symbol,...
        Trades,Data,Order,Stocks,USD,AAPL,"2026-01-02, 09:30:00",QTY,PRICE,...
    """

    def __init__(self, csv_path: Path):
        self.csv_path = Path(csv_path)
        self.raw_lines = []
        self.account_id = None

    def parse(self) -> Dict[str, Any]:
        """
        Parse Activity Statement into structured data.

        Returns dict with:
            - account_id: str
            - period_start: date
            - period_end: date
            - nav: dict with start/end values
            - change_in_nav: dict with P/L breakdown
            - positions: list of position dicts
            - trades: list of trade dicts
            - fifo_pnl_summary: list of per-symbol P/L dicts
            - dividends: list of dividend dicts
            - interest: list of interest dicts
            - fees: list of fee dicts
            - withholding_tax: list of tax dicts
        """
        with open(self.csv_path, 'r', encoding='utf-8') as f:
            self.raw_lines = f.readlines()

        # Extract account ID from filename or content
        self._extract_account_id()

        result = {
            'account_id': self.account_id,
            'period_start': None,
            'period_end': None,
        }

        # Parse each section
        result['nav'] = self._parse_nav_section()
        result['change_in_nav'] = self._parse_change_in_nav_section()
        result['positions'] = self._parse_positions_section()
        result['trades'] = self._parse_trades_section()
        result['fifo_pnl_summary'] = self._parse_fifo_pnl_summary_section()
        result['dividends'] = self._parse_dividends_section()
        result['interest'] = self._parse_interest_section()
        result['fees'] = self._parse_fees_section()
        result['withholding_tax'] = self._parse_withholding_tax_section()
        result['cash_report'] = self._parse_cash_report_section()

        # Extract period from filename or data
        self._extract_period(result)

        logger.info(f"Parsed Activity Statement for {self.account_id}")
        logger.info(f"  Positions: {len(result['positions'])}")
        logger.info(f"  Trades: {len(result['trades'])}")
        logger.info(f"  Dividends: {len(result['dividends'])}")

        return result

    def _extract_account_id(self):
        """Extract account ID from filename (UXXXXXXX_20260101_20260109.csv)."""
        match = re.search(r'(U\d+)', self.csv_path.name)
        if match:
            self.account_id = match.group(1)
        else:
            # Try to find in Account Information section
            for line in self.raw_lines:
                if line.startswith('Account Information,Data,'):
                    parts = self._parse_csv_line(line)
                    if len(parts) > 3:
                        self.account_id = parts[3]  # Account ID field
                        break

    def _extract_period(self, result: Dict):
        """Extract period start/end from filename or data."""
        # Try filename: UXXXXXXX_20260101_20260109.csv
        match = re.search(r'_(\d{8})_(\d{8})', self.csv_path.name)
        if match:
            result['period_start'] = datetime.strptime(match.group(1), '%Y%m%d').date()
            result['period_end'] = datetime.strptime(match.group(2), '%Y%m%d').date()

    def _parse_csv_line(self, line: str) -> List[str]:
        """Parse a CSV line handling quoted fields with commas."""
        result = []
        current = ''
        in_quotes = False

        for char in line.strip():
            if char == '"':
                in_quotes = not in_quotes
            elif char == ',' and not in_quotes:
                result.append(current.strip())
                current = ''
            else:
                current += char
        result.append(current.strip())

        return result

    def _get_section_data(self, section_name: str) -> tuple:
        """
        Get header and data rows for a section.

        Returns (header_fields, data_rows)
        """
        header = []
        data_rows = []

        for line in self.raw_lines:
            if not line.startswith(f'{section_name},'):
                continue

            parts = self._parse_csv_line(line)
            if len(parts) < 3:
                continue

            row_type = parts[1]  # Header, Data, SubTotal, Total, Notes

            if row_type == 'Header':
                header = parts[2:]  # Skip section name and row type
            elif row_type == 'Data':
                data_rows.append(parts[2:])  # Skip section name and row type

        return header, data_rows

    def _to_decimal(self, value: Any) -> Optional[Decimal]:
        """Convert value to Decimal, handling empty/invalid values."""
        if value is None or value == '' or value == '-':
            return None
        try:
            # Remove commas from numbers
            clean = str(value).replace(',', '')
            return Decimal(clean)
        except (InvalidOperation, ValueError):
            return None

    def _to_date(self, value: str, fmt: str = '%Y-%m-%d') -> Optional[date]:
        """Convert string to date."""
        if not value or value == '-':
            return None
        try:
            # Handle various formats
            value = value.strip().split(',')[0]  # "2026-01-02, 09:30:00" -> "2026-01-02"
            if len(value) == 8 and value.isdigit():
                return datetime.strptime(value, '%Y%m%d').date()
            return datetime.strptime(value, fmt).date()
        except ValueError:
            try:
                return datetime.strptime(value, '%Y%m%d').date()
            except ValueError:
                return None

    def _parse_nav_section(self) -> Dict[str, Decimal]:
        """
        Parse Net Asset Value section.

        Format: NAV,Data,Category,Prior Total,Current Long,Current Short,Current Total,Change
        Columns: [0]=NAV, [1]=Data, [2]=Category, [3]=Prior Total, [4]=Current Long,
                 [5]=Current Short, [6]=Current Total, [7]=Change
        """
        result = {}

        for line in self.raw_lines:
            if not line.startswith('Net Asset Value,Data,'):
                continue

            parts = self._parse_csv_line(line)
            if len(parts) < 5:
                continue

            category = parts[2]  # Cash, Stock, Options, Total, etc.
            prior_value = self._to_decimal(parts[3])  # Prior Total

            # Current Total is at index 6 if available (includes shorts), else use index 4
            if len(parts) >= 7 and parts[6]:
                current_value = self._to_decimal(parts[6])  # Current Total (Long - Short)
            else:
                current_value = self._to_decimal(parts[4])  # Current Long only

            if category == 'Total':
                result['prior_total'] = prior_value
                result['current_total'] = current_value
            else:
                result[f'prior_{category.lower().replace(" ", "_")}'] = prior_value
                result[f'current_{category.lower().replace(" ", "_")}'] = current_value

        return result

    def _parse_change_in_nav_section(self) -> Dict[str, Decimal]:
        """Parse Change in NAV section - the P/L breakdown."""
        result = {}

        for line in self.raw_lines:
            if not line.startswith('Change in NAV,Data,'):
                continue

            parts = self._parse_csv_line(line)
            if len(parts) < 4:
                continue

            # Format: Change in NAV,Data,Field Name,Field Value
            field_name = parts[2]
            field_value = self._to_decimal(parts[3])

            # Normalize field names
            key = field_name.lower().replace(' ', '_').replace('-', '_')
            result[key] = field_value

        return result

    def _parse_positions_section(self) -> List[Dict]:
        """Parse Open Positions section."""
        header, data_rows = self._get_section_data('Open Positions')

        if not header:
            return []

        positions = []

        for row in data_rows:
            if len(row) < len(header):
                row.extend([''] * (len(header) - len(row)))

            row_dict = dict(zip(header, row))

            # Only include Summary rows (not Detail/Lot rows)
            if row_dict.get('DataDiscriminator') != 'Summary':
                continue

            position = {
                'symbol': row_dict.get('Symbol', ''),
                'asset_class': row_dict.get('Asset Category', 'STK'),
                'currency': row_dict.get('Currency', 'USD'),
                'quantity': self._to_decimal(row_dict.get('Quantity')),
                'multiplier': self._to_decimal(row_dict.get('Mult')) or Decimal('1'),
                'cost_price': self._to_decimal(row_dict.get('Cost Price')),
                'cost_basis': self._to_decimal(row_dict.get('Cost Basis')),
                'close_price': self._to_decimal(row_dict.get('Close Price')),
                'position_value': self._to_decimal(row_dict.get('Value')),
                'unrealized_pnl': self._to_decimal(row_dict.get('Unrealized P/L')),
            }

            if position['symbol']:
                positions.append(position)

        return positions

    def _parse_trades_section(self) -> List[Dict]:
        """Parse Trades section with FIFO Basis and Realized P/L."""
        header, data_rows = self._get_section_data('Trades')

        if not header:
            return []

        trades = []

        for row in data_rows:
            if len(row) < len(header):
                row.extend([''] * (len(header) - len(row)))

            row_dict = dict(zip(header, row))

            # Only include Order rows (not SubTotal)
            discriminator = row_dict.get('DataDiscriminator', '')
            if discriminator != 'Order':
                continue

            # Parse date/time
            date_str = row_dict.get('Date/Time', '')
            trade_date = self._to_date(date_str)

            # Determine side from quantity sign
            quantity = self._to_decimal(row_dict.get('Quantity'))
            if quantity is None:
                continue

            side = 'SELL' if quantity < 0 else 'BUY'
            quantity = abs(quantity)

            # Parse code for O=Open, C=Close, R=Reinvestment
            code = row_dict.get('Code', '')
            open_close = None
            if 'O' in code:
                open_close = 'O'
            elif 'C' in code:
                open_close = 'C'

            trade = {
                'symbol': row_dict.get('Symbol', ''),
                'asset_class': row_dict.get('Asset Category', 'STK'),
                'currency': row_dict.get('Currency', 'USD'),
                'trade_date': trade_date,
                'side': side,
                'quantity': quantity,
                'price': self._to_decimal(row_dict.get('T. Price')),
                'proceeds': self._to_decimal(row_dict.get('Proceeds')),
                'commission': self._to_decimal(row_dict.get('Comm/Fee')),
                'basis': self._to_decimal(row_dict.get('Basis')),
                'realized_pnl': self._to_decimal(row_dict.get('Realized P/L')),
                'mtm_pnl': self._to_decimal(row_dict.get('MTM P/L')),
                'code': code,
                'open_close': open_close,
            }

            if trade['symbol']:
                trades.append(trade)

        return trades

    def _parse_fifo_pnl_summary_section(self) -> List[Dict]:
        """Parse Realized & Unrealized Performance Summary section."""
        header, data_rows = self._get_section_data('Realized & Unrealized Performance Summary')

        if not header:
            return []

        summaries = []

        for row in data_rows:
            if len(row) < len(header):
                row.extend([''] * (len(header) - len(row)))

            row_dict = dict(zip(header, row))

            summary = {
                'symbol': row_dict.get('Symbol', ''),
                'asset_class': row_dict.get('Asset Category', 'STK'),
                'cost_adjustment': self._to_decimal(row_dict.get('Cost Adj.')),
                'realized_st_profit': self._to_decimal(row_dict.get('Realized S/T Profit')),
                'realized_st_loss': self._to_decimal(row_dict.get('Realized S/T Loss')),
                'realized_lt_profit': self._to_decimal(row_dict.get('Realized L/T Profit')),
                'realized_lt_loss': self._to_decimal(row_dict.get('Realized L/T Loss')),
                'realized_total': self._to_decimal(row_dict.get('Realized Total')),
                'unrealized_st_profit': self._to_decimal(row_dict.get('Unrealized S/T Profit')),
                'unrealized_st_loss': self._to_decimal(row_dict.get('Unrealized S/T Loss')),
                'unrealized_lt_profit': self._to_decimal(row_dict.get('Unrealized L/T Profit')),
                'unrealized_lt_loss': self._to_decimal(row_dict.get('Unrealized L/T Loss')),
                'unrealized_total': self._to_decimal(row_dict.get('Unrealized Total')),
                'total': self._to_decimal(row_dict.get('Total')),
            }

            if summary['symbol']:
                summaries.append(summary)

        return summaries

    def _parse_dividends_section(self) -> List[Dict]:
        """Parse Dividends section."""
        header, data_rows = self._get_section_data('Dividends')

        if not header:
            return []

        dividends = []

        for row in data_rows:
            if len(row) < len(header):
                row.extend([''] * (len(header) - len(row)))

            row_dict = dict(zip(header, row))

            # Extract symbol from description: "XYZ(US0000000000) Cash Dividend..."
            description = row_dict.get('Description', '')
            symbol_match = re.match(r'^(\w+)\(', description)
            symbol = symbol_match.group(1) if symbol_match else ''

            dividend = {
                'currency': row_dict.get('Currency', 'USD'),
                'date': self._to_date(row_dict.get('Date')),
                'symbol': symbol,
                'description': description,
                'amount': self._to_decimal(row_dict.get('Amount')),
            }

            if dividend['date'] and dividend['amount']:
                dividends.append(dividend)

        return dividends

    def _parse_interest_section(self) -> List[Dict]:
        """Parse Interest section."""
        header, data_rows = self._get_section_data('Interest')

        if not header:
            return []

        interests = []

        for row in data_rows:
            if len(row) < len(header):
                row.extend([''] * (len(header) - len(row)))

            row_dict = dict(zip(header, row))

            # Skip Total rows
            if row_dict.get('Currency') == 'Total':
                continue

            interest = {
                'currency': row_dict.get('Currency', 'USD'),
                'date': self._to_date(row_dict.get('Date')),
                'description': row_dict.get('Description', ''),
                'amount': self._to_decimal(row_dict.get('Amount')),
            }

            if interest['amount']:
                interests.append(interest)

        return interests

    def _parse_fees_section(self) -> List[Dict]:
        """Parse Fees section."""
        header, data_rows = self._get_section_data('Fees')

        if not header:
            return []

        fees = []

        for row in data_rows:
            if len(row) < len(header):
                row.extend([''] * (len(header) - len(row)))

            row_dict = dict(zip(header, row))

            # Skip Total rows
            if row_dict.get('Subtitle') == 'Total':
                continue

            fee = {
                'type': row_dict.get('Subtitle', 'Other Fees'),
                'currency': row_dict.get('Currency', 'USD'),
                'date': self._to_date(row_dict.get('Date')),
                'description': row_dict.get('Description', ''),
                'amount': self._to_decimal(row_dict.get('Amount')),
            }

            if fee['amount']:
                fees.append(fee)

        return fees

    def _parse_withholding_tax_section(self) -> List[Dict]:
        """Parse Withholding Tax section."""
        header, data_rows = self._get_section_data('Withholding Tax')

        if not header:
            return []

        taxes = []

        for row in data_rows:
            if len(row) < len(header):
                row.extend([''] * (len(header) - len(row)))

            row_dict = dict(zip(header, row))

            # Extract symbol from description
            description = row_dict.get('Description', '')
            symbol_match = re.match(r'^(\w+)\(', description)
            symbol = symbol_match.group(1) if symbol_match else ''

            tax = {
                'currency': row_dict.get('Currency', 'USD'),
                'date': self._to_date(row_dict.get('Date')),
                'symbol': symbol,
                'description': description,
                'amount': self._to_decimal(row_dict.get('Amount')),
            }

            if tax['amount']:
                taxes.append(tax)

        return taxes

    def _parse_cash_report_section(self) -> Dict[str, Decimal]:
        """Parse Cash Report section for cash flow summary."""
        result = {}

        for line in self.raw_lines:
            if not line.startswith('Cash Report,Data,'):
                continue

            parts = self._parse_csv_line(line)
            if len(parts) < 5:
                continue

            # Format: Cash Report,Data,Category,Currency Summary,Total,Securities,Futures
            category = parts[2]
            total = self._to_decimal(parts[4]) if len(parts) > 4 else None

            if total is not None:
                key = category.lower().replace(' ', '_').replace('(', '').replace(')', '')
                result[key] = total

        return result


def test_parser(csv_path: str):
    """Test the parser with a file."""
    parser = ActivityStatementParser(Path(csv_path))
    result = parser.parse()

    print(f"\n=== Account: {result['account_id']} ===")
    print(f"Period: {result['period_start']} to {result['period_end']}")

    print(f"\n=== Change in NAV ===")
    for k, v in result['change_in_nav'].items():
        print(f"  {k}: {v}")

    print(f"\n=== Positions ({len(result['positions'])}) ===")
    for p in result['positions'][:5]:
        print(f"  {p['symbol']}: qty={p['quantity']}, cost={p['cost_basis']}, unrealized={p['unrealized_pnl']}")

    print(f"\n=== Trades ({len(result['trades'])}) ===")
    for t in result['trades'][:5]:
        print(f"  {t['trade_date']} {t['side']} {t['quantity']} {t['symbol']}: basis={t['basis']}, realized={t['realized_pnl']}")

    print(f"\n=== FIFO P/L Summary ({len(result['fifo_pnl_summary'])}) ===")
    total_realized = sum(float(s['realized_total'] or 0) for s in result['fifo_pnl_summary'])
    total_unrealized = sum(float(s['unrealized_total'] or 0) for s in result['fifo_pnl_summary'])
    print(f"  Total Realized: ${total_realized:,.2f}")
    print(f"  Total Unrealized: ${total_unrealized:,.2f}")

    print(f"\n=== Dividends ({len(result['dividends'])}) ===")
    total_div = sum(float(d['amount'] or 0) for d in result['dividends'])
    print(f"  Total: ${total_div:,.2f}")

    print(f"\n=== Interest ({len(result['interest'])}) ===")
    total_int = sum(float(i['amount'] or 0) for i in result['interest'])
    print(f"  Total: ${total_int:,.2f}")


if __name__ == '__main__':
    import sys

    logging.basicConfig(level=logging.INFO)

    if len(sys.argv) < 2:
        print("Usage: python activity_statement_parser.py <csv_file>")
        sys.exit(1)

    test_parser(sys.argv[1])
