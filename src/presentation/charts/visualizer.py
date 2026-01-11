"""
Chart visualizations using matplotlib.

Generates charts for portfolio performance reports:
1. Equity curve (rebased to 100)
2. Drawdown chart
3. Sector allocation pie
4. TWR comparison (if benchmarks available)
"""
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import List, Tuple, Dict, Optional
import logging

try:
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    from matplotlib.ticker import FuncFormatter
    import numpy as np
    MATPLOTLIB_AVAILABLE = True
except ImportError:
    MATPLOTLIB_AVAILABLE = False

from ...core.contracts import ReportData, AccountReportData

logger = logging.getLogger(__name__)

# Color palette
COLORS = {
    'portfolio': '#2E86AB',  # Blue
    'SPY': '#A23B72',        # Magenta
    'QQQ': '#F18F01',        # Orange
    'ACWI': '#C73E1D',       # Red
    'positive': '#28A745',   # Green
    'negative': '#DC3545',   # Red
    'neutral': '#6C757D',    # Gray
}


def percent_formatter(x, pos):
    """Format axis as percentage."""
    return f'{x:.1%}'


class ChartGenerator:
    """Generate charts from report data."""

    def __init__(self, style: str = 'seaborn-v0_8-whitegrid'):
        if MATPLOTLIB_AVAILABLE:
            try:
                plt.style.use(style)
            except:
                pass  # Use default
            plt.rcParams.update({
                'figure.figsize': (12, 6),
                'axes.grid': True,
                'grid.alpha': 0.3,
                'lines.linewidth': 1.5,
                'font.size': 10,
            })

    def generate_equity_curve(
        self,
        equity_data: Tuple[Tuple[date, Decimal], ...],
        benchmark_data: Dict[str, Tuple[Tuple[date, Decimal], ...]] = None,
        output_path: Path = None,
        title: str = "Portfolio Performance (Rebased to 100)"
    ) -> Optional[Path]:
        """Generate equity curve chart with optional benchmarks."""
        if not MATPLOTLIB_AVAILABLE or not equity_data:
            return None

        plt.close('all')
        fig, ax = plt.subplots(figsize=(12, 6))

        # Plot portfolio (rebased to 100)
        dates = [d for d, _ in equity_data]
        first_val = float(equity_data[0][1])
        values = [float(v) / first_val * 100 for _, v in equity_data]
        ax.plot(dates, values, label='Portfolio', linewidth=2, color=COLORS['portfolio'])

        # Plot benchmarks (also rebased)
        if benchmark_data:
            for name, data in benchmark_data.items():
                if data and len(data) > 0:
                    b_dates = [d for d, _ in data]
                    first_b = float(data[0][1])
                    if first_b > 0:
                        b_values = [float(v) / first_b * 100 for _, v in data]
                        color = COLORS.get(name, '#333333')
                        ax.plot(b_dates, b_values, label=name, linewidth=1.5,
                               color=color, alpha=0.8)

        ax.set_title(title, fontsize=14, fontweight='bold')
        ax.set_xlabel('Date')
        ax.set_ylabel('Value (Rebased to 100)')
        ax.legend(loc='upper left')
        # Use short date format: Jan01, Jan02, etc.
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%b%d'))
        ax.xaxis.set_major_locator(mdates.DayLocator(interval=max(1, len(dates) // 7)))
        plt.xticks(rotation=45)
        plt.tight_layout()

        if output_path:
            plt.savefig(output_path, dpi=150, bbox_inches='tight')
            plt.close()
            return output_path

        return None

    def generate_drawdown_chart(
        self,
        drawdown_data: Tuple[Tuple[date, Decimal], ...],
        benchmark_drawdowns: Dict[str, Tuple[Tuple[date, Decimal], ...]] = None,
        output_path: Path = None,
        title: str = "Drawdown"
    ) -> Optional[Path]:
        """Generate drawdown chart with optional benchmark comparison."""
        if not MATPLOTLIB_AVAILABLE or not drawdown_data:
            return None

        plt.close('all')
        fig, ax = plt.subplots(figsize=(12, 6))

        dates = [d for d, _ in drawdown_data]
        values = [float(v) for _, v in drawdown_data]

        # Fill and line for portfolio
        ax.fill_between(dates, 0, values, color=COLORS['negative'], alpha=0.3)
        ax.plot(dates, values, linewidth=2, color=COLORS['portfolio'], label='Portfolio')

        # Plot benchmark drawdowns
        if benchmark_drawdowns:
            for name, data in benchmark_drawdowns.items():
                if data:
                    b_dates = [d for d, _ in data]
                    b_values = [float(v) for _, v in data]
                    color = COLORS.get(name, '#333333')
                    ax.plot(b_dates, b_values, linewidth=1.5, color=color,
                           alpha=0.7, label=name)

        # Annotate max drawdown
        if values:
            min_dd = min(values)
            min_idx = values.index(min_dd)
            ax.annotate(f'Max DD: {min_dd:.1%}',
                       xy=(dates[min_idx], min_dd),
                       xytext=(dates[min_idx], min_dd - 0.02),
                       fontsize=9, ha='center')

        ax.set_title(title, fontsize=14, fontweight='bold')
        ax.set_xlabel('Date')
        ax.set_ylabel('Drawdown')
        ax.yaxis.set_major_formatter(FuncFormatter(percent_formatter))
        ax.axhline(y=0, color='gray', linestyle='-', alpha=0.5)
        ax.set_ylim(top=0.01)  # Slight padding above 0

        if benchmark_drawdowns:
            ax.legend(loc='lower left')

        # Use short date format: Jan01, Jan02, etc.
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%b%d'))
        ax.xaxis.set_major_locator(mdates.DayLocator(interval=max(1, len(dates) // 7)))
        plt.xticks(rotation=45)
        plt.tight_layout()

        if output_path:
            plt.savefig(output_path, dpi=150, bbox_inches='tight')
            plt.close()
            return output_path

        return None

    def generate_sector_pie(
        self,
        allocation: Dict[str, Decimal],
        output_path: Path = None,
        title: str = "Sector Allocation"
    ) -> Optional[Path]:
        """Generate sector allocation pie chart."""
        if not MATPLOTLIB_AVAILABLE or not allocation:
            return None

        plt.close('all')
        fig, ax = plt.subplots(figsize=(8, 8))

        labels = list(allocation.keys())
        sizes = [float(v) for v in allocation.values()]

        # Filter small slices and combine into "Other"
        threshold = 2.0
        other = sum(s for s in sizes if s < threshold)
        labels_filtered = [l for l, s in zip(labels, sizes) if s >= threshold]
        sizes_filtered = [s for s in sizes if s >= threshold]
        if other > 0:
            labels_filtered.append('Other')
            sizes_filtered.append(other)

        colors = plt.cm.Set3(range(len(labels_filtered)))

        ax.pie(sizes_filtered, labels=labels_filtered, autopct='%1.0f%%',
               colors=colors, startangle=90)
        ax.set_title(title, fontsize=14, fontweight='bold')

        if output_path:
            plt.savefig(output_path, dpi=150, bbox_inches='tight')
            plt.close()
            return output_path

        return None

    def generate_asset_allocation_bar(
        self,
        allocation: Dict[str, Decimal],
        output_path: Path = None,
        title: str = "Asset Allocation"
    ) -> Optional[Path]:
        """Generate asset allocation horizontal bar chart."""
        if not MATPLOTLIB_AVAILABLE or not allocation:
            return None

        plt.close('all')
        fig, ax = plt.subplots(figsize=(10, 4))

        labels = list(allocation.keys())
        sizes = [float(v) for v in allocation.values()]

        colors = ['#2E86AB', '#F18F01', '#A23B72', '#28A745', '#6C757D']
        bar_colors = [colors[i % len(colors)] for i in range(len(labels))]

        bars = ax.barh(labels, sizes, color=bar_colors)
        ax.set_xlabel('Weight (%)')
        ax.set_title(title, fontsize=14, fontweight='bold')

        # Add value labels
        for bar, size in zip(bars, sizes):
            ax.text(bar.get_width() + 0.5, bar.get_y() + bar.get_height()/2,
                   f'{size:.1f}%', va='center', fontsize=9)

        plt.tight_layout()

        if output_path:
            plt.savefig(output_path, dpi=150, bbox_inches='tight')
            plt.close()
            return output_path

        return None

    def generate_charts_for_entity(
        self,
        name: str,
        equity_curve: Tuple[Tuple[date, Decimal], ...],
        drawdown_curve: Tuple[Tuple[date, Decimal], ...],
        sector_allocation: Dict[str, Decimal],
        asset_allocation: Dict[str, Decimal],
        output_dir: Path
    ) -> List[Path]:
        """Generate all charts for a single entity (portfolio or account)."""
        output_dir.mkdir(parents=True, exist_ok=True)
        safe_name = name.replace(' ', '_').replace('/', '_')
        charts = []

        # 1. Equity curve
        if equity_curve:
            path = output_dir / f'{safe_name}_equity.png'
            result = self.generate_equity_curve(
                equity_curve, output_path=path,
                title=f'{name}: Performance (Rebased to 100)'
            )
            if result:
                charts.append(result)

        # 2. Drawdown
        if drawdown_curve:
            path = output_dir / f'{safe_name}_drawdown.png'
            result = self.generate_drawdown_chart(
                drawdown_curve, output_path=path,
                title=f'{name}: Drawdown'
            )
            if result:
                charts.append(result)

        # 3. Sector allocation
        if sector_allocation:
            path = output_dir / f'{safe_name}_sector.png'
            result = self.generate_sector_pie(
                sector_allocation, output_path=path,
                title=f'{name}: Sector Allocation'
            )
            if result:
                charts.append(result)

        # 4. Asset allocation
        if asset_allocation:
            path = output_dir / f'{safe_name}_asset.png'
            result = self.generate_asset_allocation_bar(
                asset_allocation, output_path=path,
                title=f'{name}: Asset Allocation'
            )
            if result:
                charts.append(result)

        return charts

    def generate_all_charts(
        self,
        data: ReportData,
        output_dir: Path
    ) -> Dict[str, List[Path]]:
        """
        Generate all charts for a report.

        Returns dict:
            'portfolio': [list of portfolio chart paths]
            'account_name': [list of account chart paths]
        """
        output_dir.mkdir(parents=True, exist_ok=True)
        results = {}

        # Portfolio-level charts
        portfolio_charts = self.generate_charts_for_entity(
            name=data.fund_name,
            equity_curve=data.equity_curve,
            drawdown_curve=data.drawdown_curve,
            sector_allocation=data.sector_allocation,
            asset_allocation=data.asset_allocation,
            output_dir=output_dir / 'charts_portfolio'
        )
        results['portfolio'] = portfolio_charts

        # Account-level charts
        for account in data.accounts:
            account_charts = self.generate_charts_for_entity(
                name=account.account_name,
                equity_curve=account.equity_curve,
                drawdown_curve=account.drawdown_curve,
                sector_allocation=account.sector_allocation,
                asset_allocation=account.asset_allocation,
                output_dir=output_dir / f'charts_{account.account_name.replace(" ", "_")}'
            )
            results[account.account_name] = account_charts

        logger.info(f"Generated {sum(len(v) for v in results.values())} charts in {output_dir}")
        return results
