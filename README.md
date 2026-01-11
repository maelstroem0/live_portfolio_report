# IBKR Portfolio Report Generator

Generate professional PDF performance reports from Interactive Brokers (IBKR) Flex Query exports.

## Features

- **Institutional-quality PDF reports** with cover page, KPIs, charts
- **Multi-account consolidation** with per-strategy breakdown
- **TWR performance calculation** (Time-Weighted Return)
- **Benchmark comparison** (SPY, QQQ, ACWI)
- **Risk metrics**: Sharpe, Sortino, Calmar, Max Drawdown
- **Options support**: Greeks aggregation, stress tests
- **Weekly activity tracking**: Opened/Closed/Rebalanced positions

## Prerequisites

- Python 3.10+
- Interactive Brokers account with API access
- Flex Query configured (see below)

## Installation

```bash
# Clone the repo
git clone https://github.com/YOUR_USERNAME/live_portfolio_report.git
cd live_portfolio_report

# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

## IBKR Flex Query Setup

### Step 1: Create Flex Query

1. Log into **IBKR Account Management** (Portal)
2. Go to **Reports > Flex Queries**
3. Click **Create** under "Activity Flex Query"
4. Configure the query:

**Query Name**: `Daily_Portfolio_Export`

**Sections to Include** (check all):
- Account Information
- Cash Report
- Open Positions (include: Summary, Lots)
- Trades (include: Trades, Orders, ClosedLots)
- Change in Dividend Accruals
- Financial Instrument Information
- Net Asset Value
- Change in NAV
- MTM Performance Summary
- Mark-to-Market P&L
- Realized & Unrealized Performance Summary

**Date Period**: Previous Day (or specific date range)

**Format**: CSV

**Include Column Headers**: Yes

### Step 2: Configure Multi-Account Export

If you have multiple accounts:

1. Select **All accounts** in the query configuration
2. The export will contain all accounts in a single file
3. File naming: `MULTI_YYYYMMDD.csv`

### Step 3: Download Daily Exports

**Option A: Manual Download**
1. Go to Reports > Flex Queries
2. Run your query for each day
3. Save files as `data/daily/MULTI_YYYYMMDD.csv`

**Option B: Automated Download (API)**
```python
# Coming soon - IBKR Flex Web Service integration
```

## Configuration

Edit `src/core/config.py` to set your account IDs:

```python
# Replace with your actual IBKR account IDs
ALGO_ACCOUNT_ID = "UXXXXXXX"      # Your first strategy account
OPTIONS_ACCOUNT_ID = "UYYYYYYYY"  # Your second strategy account (optional)
```

Edit `src/core/reference_data.py` for account ordering:

```python
ACCOUNT_DISPLAY_ORDER = [
    'UXXXXXXX',   # First account in reports
    'UYYYYYYYY',  # Second account in reports
]
```

## Usage

### 1. Import Daily Data

Import each daily file **in chronological order** (critical for accurate TWR):

```bash
# Wipe existing data (if reimporting)
python -m src.presentation.cli.commands import-wipe

# Import daily files in order
for f in $(ls -1 data/daily/MULTI_*.csv | sort); do
    python -m src.presentation.cli.commands import-multi "$f"
done
```

### 2. Validate Data

```bash
python -m src.presentation.cli.commands validate --start 2026-01-01 --end 2026-01-09
```

### 3. Generate Report

```bash
# Weekly report
python -m src.presentation.cli.commands pdf-report \
    --start 2026-01-01 --end 2026-01-09 \
    --report-type weekly --period-label W02 \
    --output reports/weekly

# Monthly report
python -m src.presentation.cli.commands pdf-report \
    --start 2026-01-01 --end 2026-01-31 \
    --report-type monthly --period-label M01 \
    --output reports/monthly

# Ad-hoc report (any date range)
python -m src.presentation.cli.commands pdf-report \
    --start 2026-01-01 --end 2026-01-15 \
    --report-type adhoc \
    --output reports/adhoc
```

### 4. View Report

```bash
open reports/weekly/My_Fund_Report_2026-01-01_2026-01-09.pdf
```

## Report Types

| Type | Use Case | Period Label |
|------|----------|--------------|
| `weekly` | Weekly performance | W01, W02, ... |
| `monthly` | Monthly performance | M01, M02, ... |
| `quarterly` | Quarterly performance | Q1, Q2, Q3, Q4 |
| `adhoc` | Any custom date range | (optional) |

## Directory Structure

```
live_portfolio_report/
├── README.md              # This file
├── CLAUDE.md              # AI assistant instructions
├── requirements.txt       # Python dependencies
├── portfolio.db           # SQLite database (auto-created)
│
├── src/
│   ├── core/              # Config, contracts, reference data
│   ├── data/              # Database models, repositories
│   ├── parsers/           # IBKR file parsers
│   ├── services/          # Business logic
│   └── presentation/      # CLI, PDF generation, charts
│
├── data/
│   ├── daily/             # Daily IBKR exports (MULTI_YYYYMMDD.csv)
│   ├── benchmarks/        # Cached benchmark prices
│   └── enrichment/        # Cached sector/industry data
│
├── styles/
│   └── report.css         # PDF styling
│
└── reports/
    ├── weekly/            # Generated weekly reports
    ├── monthly/           # Generated monthly reports
    ├── quarterly/         # Generated quarterly reports
    └── adhoc/             # Generated ad-hoc reports
```

## Key Concepts

### TWR (Time-Weighted Return)
- Chains daily returns to eliminate cash flow distortion
- Requires daily imports for accuracy
- Falls back to Modified Dietz if only period endpoints

### P/L Calculation
- **Total P/L**: NAV change adjusted for cash flows
- **Realized P/L**: From closed trades
- **Unrealized P/L**: Current position value vs cost basis

### Position Activity
- **Opened**: New positions during period
- **Closed**: Positions fully closed during period
- **Rebalanced**: Positions with quantity changes

## Troubleshooting

**Empty benchmark data?**
- Delete `data/benchmarks/*.csv` and regenerate report

**Missing positions?**
- Check import date matches report end date
- Run `validate` command to check data

**Charts not rendering?**
- Install WeasyPrint dependencies: `brew install pango` (macOS)

## License

MIT License - See LICENSE file

## Contributing

Pull requests welcome. Please follow existing code style.
