"""CLI output formatters using Rich."""
from typing import List
from rich.table import Table
from rich.text import Text

from ...core.contracts import PerformanceMetrics, PositionData


def format_metrics_table(metrics: PerformanceMetrics) -> Table:
    """Format performance metrics as Rich table."""
    table = Table(show_header=False, box=None)
    table.add_column("Metric", style="dim")
    table.add_column("Value", justify="right")

    # Return
    twr_pct = float(metrics.twr) * 100
    color = "green" if twr_pct >= 0 else "red"
    table.add_row("Total Return", Text(f"{twr_pct:+.2f}%", style=color))

    if metrics.twr_annualized:
        ann_pct = float(metrics.twr_annualized) * 100
        color = "green" if ann_pct >= 0 else "red"
        table.add_row("Annualized", Text(f"{ann_pct:+.2f}%", style=color))

    # Risk
    if metrics.volatility:
        table.add_row("Volatility", f"{float(metrics.volatility)*100:.1f}%")

    if metrics.sharpe_ratio:
        table.add_row("Sharpe", f"{float(metrics.sharpe_ratio):.2f}")

    if metrics.sortino_ratio:
        table.add_row("Sortino", f"{float(metrics.sortino_ratio):.2f}")

    if metrics.calmar_ratio:
        table.add_row("Calmar", f"{float(metrics.calmar_ratio):.2f}")

    # Drawdown
    dd_pct = float(metrics.max_drawdown) * 100
    table.add_row("Max Drawdown", Text(f"{dd_pct:.1f}%", style="red" if dd_pct < 0 else ""))

    curr_dd = float(metrics.current_drawdown) * 100
    if curr_dd < 0:
        table.add_row("Current DD", Text(f"{curr_dd:.1f}%", style="yellow"))

    # Confidence
    conf_style = {
        'HIGH': 'green',
        'MEDIUM': 'yellow',
        'LOW': 'red'
    }.get(metrics.confidence_level, '')
    table.add_row("Confidence", Text(metrics.confidence_level, style=conf_style))

    return table


def format_positions_table(positions: List) -> Table:
    """Format positions as Rich table."""
    table = Table()
    table.add_column("#", style="dim")
    table.add_column("Symbol")
    table.add_column("Type")
    table.add_column("Qty", justify="right")
    table.add_column("Weight", justify="right")
    table.add_column("P/L%", justify="right")
    table.add_column("Sector")

    for i, pos in enumerate(positions, 1):
        # P/L color
        pnl_pct = float(pos.position_pnl_pct or 0)
        pnl_style = "green" if pnl_pct >= 0 else "red"

        table.add_row(
            str(i),
            pos.symbol[:15],
            pos.asset_class,
            f"{float(pos.quantity):.0f}",
            f"{float(pos.weight_pct):.1f}%",
            Text(f"{pnl_pct:+.1f}%", style=pnl_style),
            pos.sector[:20] if pos.sector else ""
        )

    return table
