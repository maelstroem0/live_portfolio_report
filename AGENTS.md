# IBKR Portfolio Report Generator

## Purpose
Generate professional PDF performance reports from IBKR Flex Query exports.

---

## Quick Start

```bash
# 1. Wipe existing data (if reimporting)
python -m src.presentation.cli.commands import-wipe

# 2. Import daily files IN ORDER (critical for TWR accuracy)
for f in $(ls -1 data/daily/MULTI_*.csv | sort); do
    python -m src.presentation.cli.commands import-multi "$f"
done

# 3. Validate data
python -m src.presentation.cli.commands validate --start YYYY-MM-DD --end YYYY-MM-DD

# 4. Generate report
python -m src.presentation.cli.commands pdf-report --start YYYY-MM-DD --end YYYY-MM-DD \
    --report-type <weekly|monthly|quarterly|adhoc> \
    --period-label <W01|M01|Q1|etc> \
    --output reports/<type>
```

---

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                        CLI Layer                                │
│  src/presentation/cli/commands.py (Click commands)              │
└─────────────────────────┬───────────────────────────────────────┘
                          │
┌─────────────────────────▼───────────────────────────────────────┐
│                     Services Layer                              │
│  report_service.py  │ performance.py │ benchmarks.py │ greeks   │
└─────────────────────────┬───────────────────────────────────────┘
                          │
┌─────────────────────────▼───────────────────────────────────────┐
│                   Repository Layer                              │
│  position_repo.py │ snapshot_repo.py │ trade_repo.py            │
└─────────────────────────┬───────────────────────────────────────┘
                          │
┌─────────────────────────▼───────────────────────────────────────┐
│                      Data Layer                                 │
│  models.py (SQLAlchemy ORM) │ database.py │ portfolio.db        │
└─────────────────────────────────────────────────────────────────┘
```

---

## Report Types & CLI Options

| Type | --report-type | --period-label | --output |
|------|---------------|----------------|----------|
| Weekly | `weekly` | `W01`, `W02`... | `reports/weekly` |
| Monthly | `monthly` | `M01`, `M02`... | `reports/monthly` |
| Quarterly | `quarterly` | `Q1`, `Q2`... | `reports/quarterly` |
| Ad-hoc | `adhoc` | (optional) | `reports/adhoc` |

---

## Configuration

**Account IDs** - Edit `src/core/config.py`:
```python
ALGO_ACCOUNT_ID = "UXXXXXXX"      # Replace with your account ID
OPTIONS_ACCOUNT_ID = "UYYYYYYYY"  # Replace with your account ID
```

**Account Display Order** - Edit `src/core/reference_data.py`:
```python
ACCOUNT_DISPLAY_ORDER = [
    'UXXXXXXX',   # First in reports
    'UYYYYYYYY',  # Second in reports
]
```

**Fund Name** - Use `--fund-name` option or edit default in `src/presentation/cli/commands.py`

---

## P/L Calculations

### Hybrid P/L Approach
| Metric | Formula |
|--------|---------|
| **Total P/L** | `(NAV_end - NAV_start) - cash_flows` |
| **Unrealized P/L** | `Σ(pos_value_end - pos_value_start)` |
| **Realized P/L** | `closed_pnl + trim_pnl - commissions` |

### Position P/L % and CTRB
Both use **price return** (not value change):
- P/L % = `(end_price / start_price) - 1`
- CTRB = `weight_at_start × price_return`

---

## Data Import - CRITICAL

**Must import daily files sequentially for accurate TWR:**
```bash
# CORRECT - import each day in order (sorted!)
for f in $(ls -1 data/daily/MULTI_*.csv | sort); do
    python -m src.presentation.cli.commands import-multi "$f"
done
```

**Why sequential imports matter:**
- TWR chains daily returns: (1+r1)×(1+r2)×...×(1+rn) - 1
- With only period endpoints, falls back to Modified Dietz (approximation)
- Daily snapshots give exact TWR even with cash flows

---

## All Commands

```bash
# Wipe all data (before reimporting)
python -m src.presentation.cli.commands import-wipe

# Import multi-account daily file
python -m src.presentation.cli.commands import-multi data/daily/MULTI_YYYYMMDD.csv

# Validate data before report generation
python -m src.presentation.cli.commands validate --start DATE --end DATE

# Generate PDF report
python -m src.presentation.cli.commands pdf-report --start DATE --end DATE [options]

# Quick performance check (console output)
python -m src.presentation.cli.commands calculate --start DATE --end DATE

# Show current positions
python -m src.presentation.cli.commands positions

# Show benchmark comparison
python -m src.presentation.cli.commands benchmarks --start DATE --end DATE
```

---

## Project Structure

```
live_portfolio_report/
├── CLAUDE.md              # This file
├── portfolio.db           # SQLite database (NAV, positions, trades)
│
├── src/
│   ├── core/             # contracts.py, config.py, reference_data.py
│   ├── data/             # models.py, database.py, repositories/
│   ├── parsers/          # flex_csv_parser.py, multi_account_parser.py
│   ├── services/         # report_service.py, performance.py, benchmarks.py
│   └── presentation/
│       ├── cli/commands.py     # CLI commands
│       ├── pdf/generator.py    # HTML/PDF generation
│       └── charts/visualizer.py # Matplotlib charts
│
├── data/
│   ├── daily/            # Daily IBKR exports (MULTI_YYYYMMDD.csv)
│   ├── benchmarks/       # Cached benchmark prices (SPY.csv, QQQ.csv)
│   └── enrichment/       # Cached sector/industry lookups
│
├── styles/
│   └── report.css        # PDF styling
│
└── reports/              # Generated PDF reports
```

---

## Key Files Reference

| File | Purpose |
|------|---------|
| `src/core/contracts.py` | Frozen dataclass contracts (ReportData, PositionData, etc) |
| `src/data/models.py` | SQLAlchemy ORM models |
| `src/services/report_service.py` | Main orchestration, P/L calculations |
| `src/services/performance.py` | TWR, metrics (Sharpe, Sortino, Calmar) |
| `src/presentation/pdf/generator.py` | HTML/PDF generation |

---

## Troubleshooting

**Empty benchmark returns?**
- Delete `data/benchmarks/*.csv` and regenerate report

**P/L numbers wrong?**
- Check sequential daily import order
- Run `validate` command

**Charts not rendering?**
- WeasyPrint deps: `brew install pango` (macOS)

**Options missing Greeks?**
- Check positions have strike/expiry/put_call fields populated
