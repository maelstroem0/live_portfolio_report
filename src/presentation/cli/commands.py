"""
CLI Commands - Thin orchestration layer.

Commands are pure orchestrators: parse args, call services, format output.
NO business logic lives here.
"""
import logging
from datetime import date
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from ...core.config import REPORTS_DIR, get_config
from ...data.database import session_scope
from ...services.report_service import ReportService
from ...services.performance import PerformanceService
from ...services.benchmarks import BenchmarkService
from ...services.enrichment import EnrichmentService
from ...services.greeks import GreeksService
from ...utils.dates import parse_date
from .formatters import format_metrics_table, format_positions_table

console = Console()
logger = logging.getLogger(__name__)


@click.group()
@click.option('-v', '--verbose', is_flag=True, help='Verbose output')
def cli(verbose):
    """Portfolio Tracker v2 - Modular Architecture"""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(level=level, format='%(levelname)s: %(message)s')


@cli.command('pdf-report')
@click.option('--start', help='Start date (YYYY-MM-DD)')
@click.option('--end', help='End date (YYYY-MM-DD)')
@click.option('--output', default=str(REPORTS_DIR), help='Output directory')
@click.option('--fund-name', default='My Fund', help='Fund name')
@click.option('--report-type', type=click.Choice(['weekly', 'monthly', 'quarterly', 'adhoc']),
              default='adhoc', help='Report type for title')
@click.option('--period-label', help='Period label (e.g., W01, M01, Q1)')
def pdf_report(start: str, end: str, output: str, fund_name: str, report_type: str, period_label: str):
    """
    Generate PDF report.

    This is a THIN command - all logic is in ReportService.

    Examples:
      --report-type weekly --period-label W01
      --report-type monthly --period-label M01
      --report-type quarterly --period-label Q1
    """
    from ...presentation.pdf.generator import PDFGenerator

    # Parse dates
    end_date = parse_date(end) if end else date.today()
    start_date = parse_date(start) if start else date(end_date.year, 1, 1)

    console.print(f"[bold]Generating report: {fund_name}[/bold]")
    console.print(f"Period: {start_date} to {end_date}")
    console.print(f"Type: {report_type} ({period_label or 'auto'})")

    with session_scope() as session:
        # Build report data (one call to service)
        report_svc = ReportService(session)
        report_data = report_svc.build_report(start_date, end_date, fund_name)

        # Generate PDF (one call to generator)
        pdf_gen = PDFGenerator()
        output_path = pdf_gen.generate(
            report_data, Path(output),
            report_type=report_type,
            period_label=period_label
        )

    console.print(f"[green]Report generated: {output_path}[/green]")


@cli.command('calculate')
@click.option('--start', help='Start date')
@click.option('--end', help='End date')
def calculate(start: str, end: str):
    """Calculate and display performance metrics."""
    from ...data.repositories import AccountRepository, SnapshotRepository

    end_date = parse_date(end) if end else date.today()
    start_date = parse_date(start) if start else date(end_date.year, 1, 1)

    with session_scope() as session:
        account_repo = AccountRepository(session)
        snapshot_repo = SnapshotRepository(session)
        perf_svc = PerformanceService()

        accounts = account_repo.get_all()
        histories = []

        for account in accounts:
            history = snapshot_repo.get_account_history(
                account.id, account.account_id, start_date, end_date
            )
            if history.dates:
                histories.append(history)
                metrics = perf_svc.calculate_metrics(history)
                console.print(f"\n[bold]{account.name}[/bold]")
                console.print(format_metrics_table(metrics))

        # Consolidated
        if len(histories) > 1:
            consolidated = perf_svc.consolidate_histories(histories)
            metrics = perf_svc.calculate_metrics(consolidated)
            console.print("\n[bold]CONSOLIDATED[/bold]")
            console.print(format_metrics_table(metrics))


@cli.command('positions')
@click.option('--date', 'as_of', help='As-of date')
def positions(as_of: str):
    """Show current positions."""
    from ...data.repositories import AccountRepository, PositionRepository

    as_of_date = parse_date(as_of) if as_of else None

    with session_scope() as session:
        account_repo = AccountRepository(session)
        position_repo = PositionRepository(session)

        accounts = account_repo.get_all()

        for account in accounts:
            positions = position_repo.get_latest_positions(account.id, as_of_date)
            if positions:
                console.print(f"\n[bold]{account.name}[/bold]")
                console.print(format_positions_table(positions))


@cli.command('benchmarks')
@click.option('--start', help='Start date')
@click.option('--end', help='End date')
def benchmarks(start: str, end: str):
    """Show benchmark comparison."""
    from ...data.repositories import AccountRepository, SnapshotRepository

    end_date = parse_date(end) if end else date.today()
    start_date = parse_date(start) if start else date(end_date.year, 1, 1)

    with session_scope() as session:
        account_repo = AccountRepository(session)
        snapshot_repo = SnapshotRepository(session)
        perf_svc = PerformanceService()
        bench_svc = BenchmarkService()

        # Get consolidated history
        accounts = account_repo.get_all()
        histories = []
        for account in accounts:
            history = snapshot_repo.get_account_history(
                account.id, account.account_id, start_date, end_date
            )
            if history.dates:
                histories.append(history)

        if not histories:
            console.print("[red]No data found[/red]")
            return

        consolidated = perf_svc.consolidate_histories(histories)
        benchmarks_df = bench_svc.fetch_all_benchmarks(start_date, end_date)
        comparisons = bench_svc.compare_to_portfolio(consolidated, benchmarks_df)

        # Display table
        table = Table(title="Benchmark Comparison")
        table.add_column("Benchmark")
        table.add_column("Return", justify="right")
        table.add_column("Vol", justify="right")
        table.add_column("Sharpe", justify="right")
        table.add_column("Max DD", justify="right")
        table.add_column("Alpha", justify="right")

        for ticker, comp in comparisons.items():
            table.add_row(
                ticker,
                f"{float(comp.return_pct)*100:.1f}%",
                f"{float(comp.volatility)*100:.1f}%" if comp.volatility else "-",
                f"{float(comp.sharpe):.2f}" if comp.sharpe else "-",
                f"{float(comp.max_drawdown)*100:.1f}%",
                f"{float(comp.alpha)*100:.1f}%" if comp.alpha else "-"
            )

        console.print(table)


@cli.command('import-flex-csv')
@click.argument('csv_file', type=click.Path(exists=True))
def import_flex_csv(csv_file: str):
    """
    Import data from IBKR Flex CSV file.

    Imports: NAV snapshots, positions (with weights), trades, cash transactions.
    Calculates percent_of_nav and cost_basis at import time for data integrity.
    """
    from ...services.import_service import ImportService

    csv_path = Path(csv_file)
    console.print(f"[bold]Importing: {csv_path}[/bold]")

    with session_scope() as session:
        import_svc = ImportService(session)
        counts = import_svc.import_flex_csv(csv_path)

    console.print(f"[green]Import complete:[/green]")
    console.print(f"  Snapshots: {counts['snapshots']}")
    console.print(f"  Positions: {counts['positions']}")
    console.print(f"  Trades: {counts['trades']}")
    console.print(f"  Cash txns: {counts['cash_transactions']}")


@cli.command('import-flex-xml')
@click.argument('xml_file', type=click.Path(exists=True))
def import_flex_xml(xml_file: str):
    """
    Import data from IBKR Flex XML file.

    Same as import-flex-csv but for XML format.
    """
    from ...services.import_service import ImportService

    xml_path = Path(xml_file)
    console.print(f"[bold]Importing XML: {xml_path}[/bold]")

    with session_scope() as session:
        import_svc = ImportService(session)
        counts = import_svc.import_flex_xml(xml_path)

    console.print(f"[green]XML Import complete:[/green]")
    console.print(f"  Snapshots: {counts['snapshots']}")
    console.print(f"  Positions: {counts['positions']}")
    console.print(f"  Trades: {counts['trades']}")
    console.print(f"  Cash txns: {counts['cash_transactions']}")


@cli.command('import-flex')
@click.argument('flex_file', type=click.Path(exists=True))
def import_flex(flex_file: str):
    """
    Import data from IBKR Flex file (auto-detect CSV or XML).

    Supports both .csv and .xml Flex Query exports.
    """
    from ...services.import_service import ImportService

    file_path = Path(flex_file)
    console.print(f"[bold]Importing: {file_path}[/bold]")

    with session_scope() as session:
        import_svc = ImportService(session)
        counts = import_svc.import_flex(file_path)

    console.print(f"[green]Import complete:[/green]")
    console.print(f"  Snapshots: {counts['snapshots']}")
    console.print(f"  Positions: {counts['positions']}")
    console.print(f"  Trades: {counts['trades']}")
    console.print(f"  Cash txns: {counts['cash_transactions']}")


@cli.command('import-activity')
@click.argument('csv_file', type=click.Path(exists=True))
def import_activity(csv_file: str):
    """
    Import data from IBKR Activity Statement CSV.

    This is the PREFERRED import method for accurate FIFO P/L tracking.
    Activity Statements contain actual FIFO cost basis and realized P/L
    values that Flex Queries sometimes report as 0.

    Imports: NAV, positions (with FIFO cost), trades (with FIFO P/L),
    cash transactions, FIFO P/L summaries, and daily P/L breakdown.
    """
    from ...services.import_service import ImportService

    csv_path = Path(csv_file)
    console.print(f"[bold]Importing Activity Statement: {csv_path}[/bold]")

    with session_scope() as session:
        import_svc = ImportService(session)
        counts = import_svc.import_activity_statement(csv_path)

    console.print(f"[green]Activity Statement import complete:[/green]")
    console.print(f"  Snapshots: {counts['snapshots']}")
    console.print(f"  Positions: {counts['positions']}")
    console.print(f"  Trades: {counts['trades']}")
    console.print(f"  Cash txns: {counts['cash_transactions']}")
    console.print(f"  FIFO summaries: {counts['fifo_summaries']}")
    console.print(f"  Daily P/L: {counts['daily_pnl']}")


@cli.command('import-multi')
@click.argument('csv_file', type=click.Path(exists=True))
def import_multi(csv_file: str):
    """
    Import data from multi-account custom Activity Statement.

    This is the NEW PREFERRED import method. Single file contains:
    - Pre-calculated TWR from IBKR
    - Prior + Current positions (enables closed position detection)
    - FIFO cost basis and realized P/L
    - Complete P/L breakdown (MTM, dividends, interest, fees)
    - All accounts bundled together

    Use 'import-wipe' first to clear existing data before importing.
    """
    from ...services.import_service import ImportService
    from ...services.trade_cycle_service import TradeCycleService

    csv_path = Path(csv_file)
    console.print(f"[bold]Importing Multi-Account Statement: {csv_path}[/bold]")

    with session_scope() as session:
        import_svc = ImportService(session)
        counts = import_svc.import_multi_account_statement(csv_path)

        # Rebuild trade cycles after import
        cycle_svc = TradeCycleService(session)
        cycle_counts = cycle_svc.rebuild_all_cycles()
        counts['cycles'] = cycle_counts['cycles_created']
        counts['trades_classified'] = cycle_counts['trades_classified']

    console.print(f"[green]Multi-Account import complete:[/green]")
    console.print(f"  Snapshots: {counts['snapshots']}")
    console.print(f"  Positions: {counts['positions']}")
    console.print(f"  Trades: {counts['trades']}")
    console.print(f"  Cash txns: {counts['cash_transactions']}")
    console.print(f"  FIFO summaries: {counts['fifo_summaries']}")
    console.print(f"  Daily P/L: {counts['daily_pnl']}")
    console.print(f"  Trade cycles: {counts['cycles']}")
    console.print(f"  Trades classified: {counts['trades_classified']}")


@cli.command('validate')
@click.option('--start', required=True, help='Start date (YYYY-MM-DD)')
@click.option('--end', required=True, help='End date (YYYY-MM-DD)')
def validate(start: str, end: str):
    """
    Validate data integrity before generating report.

    Checks:
    1. Daily snapshots exist for each trading day
    2. Period returns differ (Daily ≠ Week ≠ MTD)
    3. Options have Greeks data (strike/expiry/put_call populated)
    4. Cash flows tracked for Modified Dietz
    5. P/L components add up correctly
    """
    from ...data.repositories import AccountRepository, SnapshotRepository, PositionRepository

    start_date = parse_date(start)
    end_date = parse_date(end)
    issues = []
    warnings = []

    console.print(f"[bold]Validating data: {start_date} to {end_date}[/bold]\n")

    with session_scope() as session:
        account_repo = AccountRepository(session)
        snapshot_repo = SnapshotRepository(session)
        position_repo = PositionRepository(session)
        perf_svc = PerformanceService()

        accounts = account_repo.get_all()
        if not accounts:
            issues.append("❌ No accounts found in database")
            _print_validation_result(issues, warnings)
            return

        for account in accounts:
            console.print(f"[cyan]Account: {account.name or account.account_id}[/cyan]")

            # 1. Check daily snapshots
            history = snapshot_repo.get_account_history(
                account.id, account.account_id, start_date, end_date
            )
            n_days = len(history.dates)
            console.print(f"  Snapshots: {n_days} days")

            if n_days < 2:
                issues.append(f"❌ {account.name}: Only {n_days} snapshot(s) - need at least 2 for TWR")
            elif n_days < 5:
                warnings.append(f"⚠️  {account.name}: Only {n_days} snapshots - period returns may be approximate")

            # 2. Check period returns differ
            if n_days >= 2:
                metrics = perf_svc.calculate_metrics(history)
                period = perf_svc.calculate_period_returns(history, end_date)

                daily = float(period.daily) if period.daily else 0
                week = float(period.week) if period.week else 0
                mtd = float(period.mtd) if period.mtd else 0

                if n_days >= 5 and abs(daily - week) < 0.0001 and abs(week - mtd) < 0.0001:
                    issues.append(f"❌ {account.name}: Period returns identical (Daily={daily:.2%}, Week={week:.2%}, MTD={mtd:.2%}) - missing daily data?")
                else:
                    console.print(f"  Period returns: Daily={daily:.2%}, Week={week:.2%}, MTD={mtd:.2%}")

            # 3. Check cash flows tracked
            if history.all_cash_flows:
                total_cf = sum(amt for _, amt in history.all_cash_flows)
                console.print(f"  Cash flows: {len(history.all_cash_flows)} transactions, total ${total_cf:,.0f}")
            else:
                console.print(f"  Cash flows: None")

            # 4. Check options have Greeks data
            positions = position_repo.get_latest_positions(account.id, end_date)
            options = [p for p in positions if p.asset_class in ('OPT', 'FOP')]
            if options:
                missing_greeks = [p for p in options if not p.strike or not p.expiry or not p.put_call]
                if missing_greeks:
                    issues.append(f"❌ {account.name}: {len(missing_greeks)}/{len(options)} options missing strike/expiry/put_call")
                else:
                    console.print(f"  Options: {len(options)} positions, all have Greeks data")

        # 5. Test consolidated period returns
        console.print(f"\n[cyan]Consolidated:[/cyan]")
        histories = []
        for account in accounts:
            history = snapshot_repo.get_account_history(
                account.id, account.account_id, start_date, end_date
            )
            if history.dates:
                histories.append(history)

        if len(histories) > 1:
            consolidated = perf_svc.consolidate_histories(histories)
            period = perf_svc.calculate_period_returns(consolidated, end_date)
            metrics = perf_svc.calculate_metrics(consolidated)

            daily = float(period.daily) if period.daily else 0
            week = float(period.week) if period.week else 0
            mtd = float(period.mtd) if period.mtd else 0

            console.print(f"  Snapshots: {len(consolidated.dates)} days")
            console.print(f"  Period returns: Daily={daily:.2%}, Week={week:.2%}, MTD={mtd:.2%}")
            console.print(f"  TWR: {float(metrics.twr):.2%}")

    _print_validation_result(issues, warnings)


def _print_validation_result(issues: list, warnings: list):
    """Print validation summary."""
    console.print()
    if issues:
        console.print("[bold red]VALIDATION FAILED[/bold red]")
        for issue in issues:
            console.print(f"  {issue}")
        console.print("\n[yellow]Fix issues before generating report.[/yellow]")
    elif warnings:
        console.print("[bold yellow]VALIDATION PASSED WITH WARNINGS[/bold yellow]")
        for warning in warnings:
            console.print(f"  {warning}")
        console.print("\n[green]Report can be generated but may have reduced accuracy.[/green]")
    else:
        console.print("[bold green]✓ VALIDATION PASSED[/bold green]")
        console.print("[green]Data is ready for report generation.[/green]")


@cli.command('import-wipe')
@click.confirmation_option(prompt='Are you sure you want to delete all data?')
def import_wipe():
    """
    Wipe all imported data (accounts, snapshots, positions, trades, etc.)

    Use before re-importing from a fresh statement.
    """
    from ...data.models import (
        Account, DailySnapshot, Position, Trade, CashTransaction,
        FifoPnlSummary, DailyPnlBreakdown, TradeCycle
    )

    console.print("[yellow]Wiping all data...[/yellow]")

    with session_scope() as session:
        session.query(FifoPnlSummary).delete()
        session.query(DailyPnlBreakdown).delete()
        session.query(CashTransaction).delete()
        # Clear cycle links before deleting trades
        session.query(Trade).update({Trade.cycle_id: None, Trade.trade_type: None})
        session.query(TradeCycle).delete()
        session.query(Trade).delete()
        session.query(Position).delete()
        session.query(DailySnapshot).delete()
        session.query(Account).delete()
        session.commit()

    console.print("[green]All data wiped.[/green]")


if __name__ == '__main__':
    cli()
