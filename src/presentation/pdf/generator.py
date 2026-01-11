"""
PDF Report Generator - Institutional-Quality Reports.

Generates professional HTML report from ReportData contract, converts to PDF.
Matches original report_generator.py feature set:
- Cover page with dark gradient, large year display
- KPI cards grid (3x2)
- Executive summary dark box
- Period returns table with benchmarks + YTD Multiple row
- Risk metrics table
- Monthly returns heatmap with benchmark rows
- Performance charts (4 embedded PNGs)
- Strategy contribution table
- Per-account sections with:
  - Holdings grouped by underlying (options sub-rows)
  - P/L breakdown (realized/unrealized/total)
  - Risk metrics table
  - Top winners/losers
  - Period returns with benchmarks
  - Account-specific charts
  - Greeks and stress tests
- Section dividers
- Disclaimer footer
"""
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Optional, List, Dict
import logging
import platform

from ...core.contracts import (
    ReportData, PositionData, GreeksData, StressTestResult,
    AccountReportData, PeriodReturns, ContributorData, MonthlyReturn,
    TradingStats, WeeklyActivity, PositionActivity
)
from ...core.config import STYLES_DIR

logger = logging.getLogger(__name__)


def _setup_weasyprint_libs():
    """Setup library paths for WeasyPrint on macOS (pango/gobject deps).

    WeasyPrint uses cffi which looks for Linux-style lib names (libpango-1.0-0).
    On macOS with Homebrew, libs are named differently (libpango-1.0.dylib).
    We create symlinks in ~/lib with the expected names and pre-load them.
    """
    if platform.system() != 'Darwin':
        return

    import ctypes
    from pathlib import Path

    user_lib = Path.home() / 'lib'
    homebrew_lib = Path('/opt/homebrew/lib')

    # Map Linux-style names (what cffi looks for) to macOS dylib names
    lib_mapping = {
        'libpango-1.0-0': 'libpango-1.0.dylib',
        'libpangocairo-1.0-0': 'libpangocairo-1.0.dylib',
        'libpangoft2-1.0-0': 'libpangoft2-1.0.dylib',
        'libgobject-2.0-0': 'libgobject-2.0.dylib',
        'libglib-2.0-0': 'libglib-2.0.dylib',
        'libgio-2.0-0': 'libgio-2.0.dylib',
        'libharfbuzz-0': 'libharfbuzz.dylib',
        'libfribidi-0': 'libfribidi.dylib',
        'libcairo-2': 'libcairo.dylib',
        'libfontconfig-1': 'libfontconfig.dylib',
    }

    # Create ~/lib and symlinks if needed
    if homebrew_lib.exists():
        user_lib.mkdir(exist_ok=True)
        for linux_name, macos_name in lib_mapping.items():
            symlink = user_lib / linux_name
            target = homebrew_lib / macos_name
            if not symlink.exists() and target.exists():
                try:
                    symlink.symlink_to(target)
                except OSError:
                    pass

    # Pre-load libs from ~/lib (with Linux-style names)
    for linux_name in lib_mapping.keys():
        lib_path = user_lib / linux_name
        if lib_path.exists():
            try:
                ctypes.CDLL(str(lib_path))
            except OSError:
                pass


# =============================================================================
# FORMATTING HELPERS
# =============================================================================

def fmt_pct(value, decimals: int = 2, show_sign: bool = False) -> str:
    """Format value as percentage. Handles both decimal (0.05) and pct (5.0) formats."""
    if value is None:
        return "—"
    try:
        v = float(value)
        # If value is already in percentage form (> 1 or < -1 and not a ratio), don't multiply
        # But for safety, assume values from contracts are always in decimal form
        sign = "+" if show_sign and v > 0 else ""
        return f"{sign}{v * 100:.{decimals}f}%"
    except (TypeError, ValueError):
        return "—"


def fmt_pct_direct(value, decimals: int = 2, show_sign: bool = False) -> str:
    """Format value that's already in percentage form (e.g., 5.0 = 5%)."""
    if value is None:
        return "—"
    try:
        v = float(value)
        sign = "+" if show_sign and v > 0 else ""
        return f"{sign}{v:.{decimals}f}%"
    except (TypeError, ValueError):
        return "—"


def fmt_num(value, decimals: int = 2) -> str:
    """Format number."""
    if value is None:
        return "—"
    try:
        return f"{float(value):.{decimals}f}"
    except (TypeError, ValueError):
        return "—"


def value_class(value) -> str:
    """Return CSS class based on value sign."""
    if value is None:
        return ""
    try:
        v = float(value)
        return "positive" if v > 0 else "negative" if v < 0 else ""
    except (TypeError, ValueError):
        return ""


# =============================================================================
# PDF GENERATOR CLASS
# =============================================================================

class PDFGenerator:
    """Generate PDF reports from ReportData contracts."""

    def __init__(self, styles_dir: Path = STYLES_DIR):
        self.styles_dir = styles_dir

    def generate(
        self, data: ReportData, output_dir: Path,
        report_type: str = 'adhoc', period_label: str = None
    ) -> Path:
        """
        Generate PDF report from ReportData.

        Args:
            data: Complete report data contract
            output_dir: Directory for output files
            report_type: weekly, monthly, quarterly, or adhoc
            period_label: e.g., W01, M01, Q1 (optional)

        Returns:
            Path to generated PDF file
        """
        output_dir.mkdir(parents=True, exist_ok=True)

        # Store report type info for cover page
        self._report_type = report_type
        self._period_label = period_label

        # Generate charts first
        from ..charts.visualizer import ChartGenerator
        chart_gen = ChartGenerator()
        chart_results = chart_gen.generate_all_charts(data, output_dir)
        logger.info(f"Generated charts: {sum(len(v) for v in chart_results.values())} files")

        # Generate filename
        filename = f"{data.fund_name.replace(' ', '_')}_Report_{data.start_date}_{data.end_date}"
        html_path = output_dir / f"{filename}.html"
        pdf_path = output_dir / f"{filename}.pdf"

        # Build HTML with chart paths
        html_content = self._build_html(data, chart_results)

        # Write HTML
        with open(html_path, 'w') as f:
            f.write(html_content)
        logger.info(f"Generated HTML: {html_path}")

        # Convert to PDF using weasyprint
        try:
            _setup_weasyprint_libs()  # Ensure pango libs found on macOS
            from weasyprint import HTML, CSS
            css_path = self.styles_dir / 'report.css'
            css = CSS(filename=str(css_path)) if css_path.exists() else None
            HTML(string=html_content, base_url=str(output_dir)).write_pdf(
                pdf_path, stylesheets=[css] if css else None
            )
            logger.info(f"Generated PDF: {pdf_path}")
            return pdf_path
        except ImportError:
            logger.warning("weasyprint not installed, returning HTML only")
            return html_path
        except OSError as e:
            if 'libpango' in str(e) or 'pango' in str(e).lower():
                logger.error(f"WeasyPrint needs pango: brew install pango")
            logger.warning(f"PDF generation failed: {e}, returning HTML only")
            return html_path

    def _build_html(self, data: ReportData, chart_results: Dict[str, List[Path]] = None) -> str:
        """Build complete HTML report with institutional styling."""
        chart_results = chart_results or {}
        css_path = self.styles_dir / 'report.css'
        css_content = ""
        if css_path.exists():
            with open(css_path) as f:
                css_content = f.read()

        html_parts = []

        # Cover page
        html_parts.append(self._build_cover_page(data))

        # Main content wrapper
        html_parts.append('<div class="main-content">')

        # Performance Summary with KPI cards
        html_parts.append('<h1>Performance Summary</h1>')
        html_parts.append(self._build_kpi_cards(data))

        # Confidence badge
        html_parts.append(self._build_confidence_badge(data))

        # Executive summary
        html_parts.append(self._build_executive_summary(data))

        # Period returns table with benchmarks
        html_parts.append('<h2>Period Returns</h2>')
        html_parts.append(self._build_period_returns_table(data))

        # Risk metrics table
        html_parts.append('<h2>Portfolio Risk Analysis</h2>')
        html_parts.append(self._build_risk_table(data))

        # Monthly returns heatmap with benchmark rows
        if data.monthly_returns:
            html_parts.append('<h2>Monthly Returns</h2>')
            html_parts.append(self._build_monthly_returns_table(data))

        # Portfolio-level trading stats (before charts)
        if data.trading_stats and data.trading_stats.total_trades > 0:
            html_parts.append(self._build_trading_stats(data.trading_stats, "Portfolio"))

        # Benchmark comparison (portfolio-level)
        if data.benchmarks:
            html_parts.append('<h2>Benchmark Comparison</h2>')
            html_parts.append(self._build_benchmarks_table(data))

        # Portfolio-level performance charts
        portfolio_charts = chart_results.get('portfolio', [])
        if portfolio_charts:
            html_parts.append(self._build_charts_section(portfolio_charts, "Performance Charts"))

        # Strategy contribution table
        if data.strategy_contributions and len(data.strategy_contributions) > 1:
            html_parts.append('<h2>Strategy Contribution</h2>')
            html_parts.append(self._build_contribution_table(data))

        html_parts.append('</div>')  # Close main-content

        # Strategy Analysis section divider
        if data.accounts:
            html_parts.append(self._build_section_divider("Strategy Analysis", "Individual Account Performance"))

        # Per-account strategy sections
        for acc in data.accounts:
            html_parts.append('<div class="main-content">')
            account_charts = chart_results.get(acc.account_name, [])
            html_parts.append(self._build_strategy_section(acc, data, account_charts))
            html_parts.append('</div>')
            html_parts.append('<div class="page-break"></div>')

        # Disclaimer
        html_parts.append(self._build_disclaimer(data))

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>{data.fund_name} - Performance Report</title>
    <style>
{css_content}
    </style>
</head>
<body>
{chr(10).join(html_parts)}
</body>
</html>"""

    # =========================================================================
    # COVER PAGE
    # =========================================================================

    def _build_cover_page(self, data: ReportData) -> str:
        """Generate cover page with dark gradient background."""
        start_dt = datetime.strptime(str(data.start_date), '%Y-%m-%d')
        end_dt = datetime.strptime(str(data.end_date), '%Y-%m-%d')
        days = (end_dt - start_dt).days

        year = end_dt.year
        start_fmt = start_dt.strftime('%B %d, %Y')
        end_fmt = end_dt.strftime('%B %d, %Y')
        generated_date = data.generated_at[:10] if data.generated_at else datetime.now().strftime('%Y-%m-%d')

        # Calculate period info
        weeks = days // 7
        months = days // 30

        # Dynamic title based on report type
        report_type = getattr(self, '_report_type', 'adhoc')
        period_label = getattr(self, '_period_label', None)

        if report_type == 'weekly':
            title_line1 = "Weekly"
            title_line2 = f"Performance Report {period_label}" if period_label else "Performance Report"
        elif report_type == 'monthly':
            title_line1 = "Monthly"
            title_line2 = f"Performance Report {period_label}" if period_label else "Performance Report"
        elif report_type == 'quarterly':
            title_line1 = "Quarterly"
            title_line2 = f"Performance Report {period_label}" if period_label else "Performance Report"
        else:  # adhoc
            title_line1 = "Intermediary"
            title_line2 = "Performance Report"

        return f'''<div class="cover-page">
    <div class="cover-logo">{data.fund_name}</div>
    <div class="cover-year">{year}</div>
    <div class="cover-content">
        <div class="cover-title">{title_line1}<br/>{title_line2}</div>
        <div class="cover-period">{start_fmt} — {end_fmt}</div>
    </div>
    <div class="cover-footer">
        <span>Trading Days: {days} · Weeks: {weeks} · Months: {months}</span>
        <span class="date">Generated {generated_date}</span>
    </div>
</div>'''

    # =========================================================================
    # KPI CARDS
    # =========================================================================

    def _build_kpi_cards(self, data: ReportData) -> str:
        """Generate KPI card grid (3x2 layout)."""
        m = data.metrics

        twr = float(m.twr)
        sharpe = float(m.sharpe_ratio) if m.sharpe_ratio else 0
        max_dd = float(m.max_drawdown)
        volatility = float(m.volatility) if m.volatility else 0

        # Get SPY benchmark return if available
        spy_return = 0
        if data.benchmarks and 'SPY' in data.benchmarks:
            spy_return = float(data.benchmarks['SPY'].return_pct)
        relative = twr - spy_return

        # Exposure from ReportData (calculated from actual $ values)
        exposure = float(data.long_exposure_pct) / 100
        cash_pct = float(data.cash_pct) / 100

        return f'''<div class="kpi-grid">
    <div class="kpi-card {value_class(twr)}">
        <div class="kpi-label">Total Return (TWR)</div>
        <div class="kpi-value {value_class(twr)}">{fmt_pct(twr)}</div>
        <div class="kpi-delta">vs SPY: {fmt_pct(relative, 1, True)}</div>
    </div>
    <div class="kpi-card">
        <div class="kpi-label">Sharpe Ratio</div>
        <div class="kpi-value {value_class(sharpe)}">{fmt_num(sharpe)}</div>
        <div class="kpi-delta">Risk-adjusted</div>
    </div>
    <div class="kpi-card negative">
        <div class="kpi-label">Max Drawdown</div>
        <div class="kpi-value negative">{fmt_pct(max_dd)}</div>
        <div class="kpi-delta">Peak to trough</div>
    </div>
    <div class="kpi-card">
        <div class="kpi-label">Volatility</div>
        <div class="kpi-value">{fmt_pct(volatility)}</div>
        <div class="kpi-delta">Annualized</div>
    </div>
    <div class="kpi-card">
        <div class="kpi-label">Exposure</div>
        <div class="kpi-value">{fmt_pct(exposure)}</div>
        <div class="kpi-delta">Cash: {fmt_pct(cash_pct)}</div>
    </div>
    <div class="kpi-card {value_class(spy_return)}">
        <div class="kpi-label">SPY Return</div>
        <div class="kpi-value {value_class(spy_return)}">{fmt_pct(spy_return)}</div>
        <div class="kpi-delta">Benchmark</div>
    </div>
</div>'''

    # =========================================================================
    # CONFIDENCE BADGE
    # =========================================================================

    def _build_confidence_badge(self, data: ReportData) -> str:
        """Generate confidence level badge."""
        level = data.metrics.confidence_level

        if level == 'HIGH':
            css_class = 'confidence-high'
            desc = 'Full metrics available'
        elif level == 'MEDIUM':
            css_class = 'confidence-medium'
            desc = 'Some metrics suppressed'
        else:
            css_class = 'confidence-low'
            desc = 'Limited data, interpret with caution'

        trading_days = data.metrics.trading_days

        return f'''<div class="confidence-badge {css_class}">
    <span class="confidence-level">{level}</span>
    <span class="confidence-desc">{trading_days} trading days · {desc}</span>
</div>'''

    # =========================================================================
    # EXECUTIVE SUMMARY
    # =========================================================================

    def _build_executive_summary(self, data: ReportData) -> str:
        """Generate executive summary narrative box."""
        m = data.metrics
        twr = float(m.twr)
        sharpe = float(m.sharpe_ratio) if m.sharpe_ratio else 0
        max_dd = abs(float(m.max_drawdown))
        volatility = float(m.volatility) if m.volatility else 0

        # Get benchmark return
        spy_return = 0
        if data.benchmarks and 'SPY' in data.benchmarks:
            spy_return = float(data.benchmarks['SPY'].return_pct)
        relative = twr - spy_return

        # Tone
        if twr > 0.15:
            tone = "exceptional"
        elif twr > 0.05:
            tone = "strong"
        elif twr > 0:
            tone = "positive"
        elif twr > -0.10:
            tone = "challenging"
        else:
            tone = "difficult"

        bench_desc = "outperforming" if relative > 0 else "underperforming"

        return f'''<div class="executive-summary">
    <h3>Executive Summary</h3>
    <p>The fund delivered <strong>{tone} performance</strong> during the reporting period,
    generating a time-weighted return of <strong>{fmt_pct(twr)}</strong>,
    {bench_desc} the S&P 500 by <strong>{fmt_pct(abs(relative), 1)}</strong>.</p>
    <p>Risk-adjusted returns measured by Sharpe ratio were <strong>{fmt_num(sharpe)}</strong>
    with annualized volatility of <strong>{fmt_pct(volatility)}</strong>.
    Maximum drawdown was contained to <strong>{fmt_pct(max_dd)}</strong>.</p>
</div>'''

    # =========================================================================
    # SECTION DIVIDER
    # =========================================================================

    def _build_section_divider(self, title: str, subtitle: str = None) -> str:
        """Generate a colored section divider page."""
        subtitle_html = f'<div class="divider-subtitle">{subtitle}</div>' if subtitle else ''
        return f'''<div class="section-divider">
    <div class="divider-content">
        <div class="divider-title">{title}</div>
        {subtitle_html}
    </div>
</div>'''

    # =========================================================================
    # PERIOD RETURNS TABLE WITH BENCHMARKS + YTD MULTIPLE
    # =========================================================================

    def _build_period_returns_table(self, data: ReportData) -> str:
        """Generate period returns comparison table with benchmarks and YTD Multiple."""
        pr = data.period_returns
        benchmarks = data.benchmarks or {}
        bench_period_returns = data.benchmark_period_returns or {}
        bench_names = list(benchmarks.keys())[:3]

        # Header
        header = "<tr><th>Period</th><th>Portfolio</th>"
        for bn in bench_names:
            header += f"<th>{bn}</th>"
        header += "</tr>"

        rows = []

        # Period data mapping - includes Daily and Week
        periods = [
            ('Daily', pr.daily),
            ('Week (5d)', pr.week),
            ('MTD', pr.mtd),
            ('QTD', pr.qtd),
            ('YTD', pr.ytd),
        ]

        for label, val in periods:
            if val is None:
                continue
            v = float(val)
            row = f'<tr><td>{label}</td><td class="num {value_class(v)}">{fmt_pct(v)}</td>'
            for bn in bench_names:
                # Get from benchmark_period_returns if available
                bpr = bench_period_returns.get(bn)
                bval = None
                if bpr:
                    if label == 'Daily':
                        bval = bpr.daily
                    elif label == 'Week (5d)':
                        bval = bpr.week
                    elif label == 'MTD':
                        bval = bpr.mtd
                    elif label == 'QTD':
                        bval = bpr.qtd
                    elif label == 'YTD':
                        bval = bpr.ytd
                if bval is not None:
                    bv = float(bval)
                    row += f'<td class="num {value_class(bv)}">{fmt_pct(bv)}</td>'
                else:
                    row += '<td>—</td>'
            row += '</tr>'
            rows.append(row)

        # YTD Multiple row
        ytd = float(pr.ytd) if pr.ytd else None
        if ytd and ytd != 0:
            mult_row = '<tr class="highlight"><td><strong>YTD Multiple</strong></td><td>—</td>'
            for bn in bench_names:
                bpr = bench_period_returns.get(bn)
                bval = float(bpr.ytd) if bpr and bpr.ytd else None
                if bval and bval != 0:
                    mult = ytd / bval
                    mult_row += f'<td class="num"><strong>{mult:.1f}x</strong></td>'
                else:
                    mult_row += '<td>—</td>'
            mult_row += '</tr>'
            rows.append(mult_row)

        return f'''<table>
    <thead>{header}</thead>
    <tbody>{"".join(rows)}</tbody>
</table>'''

    # =========================================================================
    # RISK TABLE
    # =========================================================================

    def _build_risk_table(self, data: ReportData) -> str:
        """Generate risk metrics table matching OLD report layout."""
        m = data.metrics

        # Get beta from SPY benchmark if available
        beta_spy = None
        if data.benchmarks and 'SPY' in data.benchmarks:
            beta_spy = data.benchmarks['SPY'].beta

        # Risk metrics rows
        rows = [
            ('Sharpe Ratio', fmt_num(m.sharpe_ratio), 'Risk-adjusted return (rf=0)'),
            ('Sortino Ratio', fmt_num(m.sortino_ratio), 'Downside deviation adjusted'),
            ('Gain/Pain', fmt_num(m.gain_to_pain), 'Sum(returns) / |Sum(losses)|'),
            ('Calmar Ratio', fmt_num(m.calmar_ratio), 'Return / Max Drawdown'),
            ('Volatility', fmt_pct(m.volatility), 'Annualized std deviation'),
            ('Max Drawdown', fmt_pct(m.max_drawdown), 'Peak-to-trough decline'),
            ('DD Duration', f"{m.drawdown_days} days", 'Longest drawdown period'),
            ('Beta (SPY)', fmt_num(beta_spy), 'Market sensitivity'),
        ]

        html = '<table class="risk-metrics"><thead><tr><th>Metric</th><th>Value</th><th>Description</th></tr></thead><tbody>'
        for name, val, desc in rows:
            html += f'<tr><td>{name}</td><td>{val}</td><td>{desc}</td></tr>'
        html += '</tbody></table>'
        return html

    # =========================================================================
    # MONTHLY RETURNS HEATMAP WITH BENCHMARK ROWS
    # =========================================================================

    def _build_monthly_returns_table(self, data: ReportData) -> str:
        """Generate monthly returns heatmap table with benchmark rows."""
        if not data.monthly_returns:
            return ""

        # Organize by year
        monthly_by_year: Dict[int, Dict[int, float]] = {}
        for mr in data.monthly_returns:
            if mr.year not in monthly_by_year:
                monthly_by_year[mr.year] = {}
            monthly_by_year[mr.year][mr.month] = float(mr.return_pct)

        # Benchmark monthly returns
        benchmark_monthly = data.benchmark_monthly_returns or {}

        months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

        html = '<table class="monthly-returns"><thead><tr><th>Year</th>'
        for m in months:
            html += f'<th>{m}</th>'
        html += '<th>Total</th></tr></thead><tbody>'

        for year in sorted(monthly_by_year.keys()):
            returns = monthly_by_year[year]

            # Portfolio row
            html += f'<tr><td><strong>{year}</strong></td>'
            yearly = 1.0
            for m in range(1, 13):
                r = returns.get(m)
                if r is not None:
                    yearly *= (1 + r)
                    css_class = ""
                    if r > 0.05:
                        css_class = "strong-positive"
                    elif r > 0:
                        css_class = "positive"
                    elif r > -0.05:
                        css_class = "negative"
                    else:
                        css_class = "strong-negative"
                    html += f'<td class="{css_class}">{fmt_pct(r, 1)}</td>'
                else:
                    html += '<td>—</td>'

            # Yearly total
            ytd = yearly - 1
            ytd_class = "strong-positive" if ytd > 0.1 else "positive" if ytd > 0 else "negative" if ytd > -0.1 else "strong-negative"
            html += f'<td class="{ytd_class}"><strong>{fmt_pct(ytd, 1)}</strong></td>'
            html += '</tr>'

            # Benchmark rows for this year
            for sym, bench_months in benchmark_monthly.items():
                # Organize benchmark by year
                bench_by_year: Dict[int, Dict[int, float]] = {}
                for bmr in bench_months:
                    if bmr.year not in bench_by_year:
                        bench_by_year[bmr.year] = {}
                    bench_by_year[bmr.year][bmr.month] = float(bmr.return_pct)

                if year in bench_by_year:
                    bench_returns = bench_by_year[year]
                    html += f'<tr style="background: #f8fafc; font-size: 7pt;"><td style="color: #64748b;">{sym}</td>'
                    bench_yearly = 1.0
                    for m in range(1, 13):
                        r = bench_returns.get(m)
                        if r is not None:
                            bench_yearly *= (1 + r)
                            css_class = "positive" if r > 0 else "negative"
                            html += f'<td class="{css_class}" style="opacity: 0.8;">{fmt_pct(r, 1)}</td>'
                        else:
                            html += '<td>—</td>'
                    bench_ytd = bench_yearly - 1
                    html += f'<td style="font-weight: 500;">{fmt_pct(bench_ytd, 1)}</td></tr>'

        html += '</tbody></table>'
        return html

    # =========================================================================
    # CHARTS SECTION
    # =========================================================================

    def _build_charts_section(self, chart_paths: List[Path], title: str = "Performance Charts") -> str:
        """Generate charts section with proper layout."""
        if not chart_paths:
            return ""

        # Filter to existing charts only
        existing_charts = [Path(c) for c in chart_paths if Path(c).exists()]
        if not existing_charts:
            return ""

        html = f'<h2>{title}</h2>\n<div class="charts-grid">'

        for chart in existing_charts:
            # Use absolute file:// URL for WeasyPrint
            abs_path = chart.resolve()
            html += f'''<div class="chart-container">
    <img src="file://{abs_path}" alt="{title}" />
</div>
'''

        html += '</div>'
        return html

    # =========================================================================
    # STRATEGY CONTRIBUTION TABLE
    # =========================================================================

    def _build_contribution_table(self, data: ReportData) -> str:
        """Generate strategy contribution table."""
        if not data.strategy_contributions:
            return ""

        html = '''<table>
    <thead><tr><th>Strategy</th><th>Weight</th><th>TWR</th><th>Contribution</th></tr></thead>
    <tbody>
'''
        for sc in data.strategy_contributions:
            twr = float(sc.twr_pct)
            contrib = float(sc.contribution_pct)
            # weight_pct, twr_pct, contribution_pct are already in % form (e.g., 13.89 = 13.89%)
            html += f'''<tr>
            <td>{sc.account_name}</td>
            <td class="num">{fmt_pct_direct(sc.weight_pct)}</td>
            <td class="num {value_class(twr)}">{fmt_pct_direct(twr)}</td>
            <td class="num {value_class(contrib)}">{fmt_pct_direct(contrib)}</td>
        </tr>'''
        html += '</tbody></table>'
        return html

    # =========================================================================
    # STRATEGY SECTION (Per-Account)
    # =========================================================================

    def _build_strategy_section(
        self, acc: AccountReportData, data: ReportData, chart_paths: List[Path] = None
    ) -> str:
        """Generate complete strategy section for a single account."""
        chart_paths = chart_paths or []
        m = acc.metrics
        ts = acc.trading_stats

        twr = float(m.twr)
        sharpe = float(m.sharpe_ratio) if m.sharpe_ratio else 0
        sortino = float(m.sortino_ratio) if m.sortino_ratio else 0
        gain_pain = float(m.gain_to_pain) if m.gain_to_pain else 0
        max_dd = float(m.max_drawdown)
        vol = float(m.volatility) if m.volatility else 0
        exposure = float(acc.long_exposure_pct) - float(acc.short_exposure_pct)
        cash_pct = float(acc.cash_pct)

        # Determine strategy type
        is_systematic = 'algo' in acc.account_name.lower() or 'stock' in acc.account_name.lower()
        strategy_type = 'systematic' if is_systematic else 'active'
        type_label = 'SYSTEMATIC' if is_systematic else 'DISCRETIONARY'

        # Narrative
        if strategy_type == 'systematic':
            if twr > 0:
                narrative = f"The systematic strategy captured market opportunities, generating <strong>{fmt_pct(twr)}</strong>."
            else:
                narrative = f"Market conditions proved challenging for the quantitative approach, returning <strong>{fmt_pct(twr)}</strong> despite disciplined execution."
        else:
            if twr > 0:
                narrative = f"Active positioning delivered <strong>{fmt_pct(twr)}</strong> through tactical allocation across derivatives and equities."
            else:
                narrative = f"The discretionary overlay faced headwinds, returning <strong>{fmt_pct(twr)}</strong> for the period."

        html = f'''<div class="strategy-section">
    <div class="strategy-header">
        <h3 class="strategy-name">{acc.account_name}</h3>
        <span class="strategy-type {strategy_type}">{type_label}</span>
    </div>

    <div class="strategy-metrics">
        <div class="strategy-metric">
            <div class="strategy-metric-value {value_class(twr)}">{fmt_pct(twr)}</div>
            <div class="strategy-metric-label">TWR</div>
        </div>
        <div class="strategy-metric">
            <div class="strategy-metric-value">{fmt_num(sharpe)}</div>
            <div class="strategy-metric-label">Sharpe</div>
        </div>
        <div class="strategy-metric">
            <div class="strategy-metric-value negative">{fmt_pct(max_dd)}</div>
            <div class="strategy-metric-label">Max DD</div>
        </div>
        <div class="strategy-metric">
            <div class="strategy-metric-value">{fmt_pct_direct(exposure)}</div>
            <div class="strategy-metric-label">Exposure</div>
        </div>
        <div class="strategy-metric">
            <div class="strategy-metric-value">{fmt_pct_direct(cash_pct)}</div>
            <div class="strategy-metric-label">Cash</div>
        </div>
    </div>

    <p>{narrative}</p>
'''

        # Sector allocation
        if acc.sector_allocation:
            html += '<h4>Sector Allocation</h4>\n<div class="sector-bars">'
            for sector, weight in list(acc.sector_allocation.items())[:8]:
                pct = float(weight)
                bar_width = min(pct * 2, 100)
                html += f'''<div class="sector-row">
    <span class="sector-name">{sector}</span>
    <div class="sector-bar" style="width: {bar_width:.0f}%"></div>
    <span class="sector-pct">{pct:.1f}%</span>
</div>'''
            html += '</div>'

        # Holdings with full company names and option sub-rows
        if acc.positions:
            html += self._build_grouped_positions(acc.positions, float(acc.total_pnl_pct))

        # P/L Breakdown - values stored as percentages (e.g., 5.0 = 5%)
        realized = float(acc.realized_pnl_pct)
        unrealized = float(acc.unrealized_pnl_pct)
        total_pnl = float(acc.total_pnl_pct)
        html += f'''
    <h4>P/L Breakdown</h4>
    <table class="compact">
        <tr><td>Realized P/L</td><td class="num {value_class(realized)}">{fmt_pct_direct(realized)}</td></tr>
        <tr><td>Unrealized P/L</td><td class="num {value_class(unrealized)}">{fmt_pct_direct(unrealized)}</td></tr>
        <tr class="total"><td><strong>Total P/L</strong></td><td class="num {value_class(total_pnl)}">{fmt_pct_direct(total_pnl)}</td></tr>
    </table>
'''

        # Risk Metrics (compact table)
        html += f'''
    <h4>Risk Metrics</h4>
    <table class="compact">
        <tr><td>Volatility</td><td class="num">{fmt_pct(vol)}</td><td>Sharpe</td><td class="num {value_class(sharpe)}">{fmt_num(sharpe)}</td></tr>
        <tr><td>Max DD</td><td class="num negative">{fmt_pct(max_dd)}</td><td>Sortino</td><td class="num {value_class(sortino)}">{fmt_num(sortino)}</td></tr>
        <tr><td>Exposure</td><td class="num">{fmt_pct_direct(exposure)}</td><td>Gain/Pain</td><td class="num {value_class(gain_pain)}">{fmt_num(gain_pain)}</td></tr>
    </table>
'''

        # Greeks and stress tests (if options present)
        if acc.greeks:
            html += self._build_greeks_section(acc.greeks, acc.stress_tests)

        # Top contributors
        if acc.top_winners or acc.top_losers:
            html += self._build_contributors(acc.top_winners, acc.top_losers)

        # Period returns with benchmarks
        if acc.period_returns:
            html += '<h4>Period Returns</h4>'
            html += self._build_account_period_returns_table(acc.period_returns, data)

        # Trading statistics (full table for account)
        if ts.total_trades > 0:
            html += self._build_trading_stats(ts, acc.account_name)

        # Weekly activity section (new/closed/rebalanced positions)
        if acc.weekly_activity:
            html += self._build_weekly_activity(acc.weekly_activity)

        # Account-level charts
        if chart_paths:
            html += self._build_charts_section(chart_paths, f"{acc.account_name} Charts")

        html += '</div>'
        return html

    # =========================================================================
    # GROUPED POSITIONS WITH OPTION SUB-ROWS
    # =========================================================================

    def _build_grouped_positions(self, positions, period_pnl_pct: float = None) -> str:
        """Generate positions table grouped by underlying with option sub-rows.

        Args:
            positions: List of position data
            period_pnl_pct: Period P/L % to show in total row (YTD, not inception)
        """
        if not positions:
            return ""

        # Group by underlying
        grouped: Dict[str, Dict] = {}
        for p in positions:
            underlying = p.underlying or p.symbol
            if underlying not in grouped:
                grouped[underlying] = {
                    'asset_class': p.asset_class,
                    'equity_position': None,
                    'options': [],
                    'futures': [],
                    'total_exposure': 0,
                    'total_pnl': 0,
                }

            group = grouped[underlying]

            if p.asset_class in ('OPT', 'FOP'):
                group['options'].append(p)
            elif p.asset_class == 'FUT':
                group['futures'].append(p)
            else:
                group['equity_position'] = p
                group['asset_class'] = p.asset_class

            group['total_exposure'] += abs(float(p.weight_pct))
            group['total_pnl'] += float(p.contribution_pct or 0)

        total_positions = len(grouped)
        html = f'<h4>Holdings ({total_positions})</h4>'

        # Table headers
        headers = "<tr><th>#</th><th>Ticker</th><th></th><th>Name</th><th>Days</th><th>Wt</th><th>P/L%</th><th>Ctrb</th></tr>"

        rows = []
        row_num = 0

        for underlying, group in sorted(grouped.items(), key=lambda x: -abs(x[1]['total_exposure'])):
            asset_class = group['asset_class']
            has_options = len(group['options']) > 0
            has_futures = len(group['futures']) > 0
            has_equity = group['equity_position'] is not None

            if has_futures:
                for fut in group['futures']:
                    row_num += 1
                    badge = '<span class="asset-badge future">FUT</span>'
                    symbol = fut.symbol
                    desc = (fut.description or '')[:25]
                    weight = float(fut.weight_pct)
                    pos_pnl = float(fut.position_pnl_pct or 0)
                    ctrb = float(fut.contribution_pct or 0)
                    pnl_cls = value_class(pos_pnl)
                    ctrb_cls = value_class(ctrb)
                    days = str(fut.holding_days) if fut.holding_days is not None else ''
                    rows.append(f'<tr><td class="row-num">{row_num}</td><td class="ticker-col"><strong>{symbol}</strong></td><td class="badge-col">{badge}</td><td class="name-col">{desc}</td><td class="num days-col">{days}</td><td class="num">{fmt_pct_direct(weight)}</td><td class="num {pnl_cls}">{fmt_pct_direct(pos_pnl)}</td><td class="num {ctrb_cls}">{fmt_pct_direct(ctrb)}</td></tr>')

            elif has_equity:
                row_num += 1
                pos = group['equity_position']
                badge_type = 'etf' if asset_class == 'ETF' else 'equity'
                badge = f'<span class="asset-badge {badge_type}">{asset_class}</span>'
                desc = (pos.description or pos.underlying or '')[:25]
                weight = float(pos.weight_pct)
                pos_pnl = float(pos.position_pnl_pct or 0)
                ctrb = float(pos.contribution_pct or 0)
                pnl_cls = value_class(pos_pnl)
                ctrb_cls = value_class(ctrb)
                days = str(pos.holding_days) if pos.holding_days is not None else ''
                rows.append(f'<tr><td class="row-num">{row_num}</td><td class="ticker-col"><strong>{underlying}</strong></td><td class="badge-col">{badge}</td><td class="name-col">{desc}</td><td class="num days-col">{days}</td><td class="num">{fmt_pct_direct(weight)}</td><td class="num {pnl_cls}">{fmt_pct_direct(pos_pnl)}</td><td class="num {ctrb_cls}">{fmt_pct_direct(ctrb)}</td></tr>')

            elif has_options:
                row_num += 1
                first_opt = group['options'][0]
                # Show CALL/PUT badge with color coding
                opt_type = first_opt.put_call
                if opt_type == 'C':
                    badge = '<span class="asset-badge call">CALL</span>'
                elif opt_type == 'P':
                    badge = '<span class="asset-badge put">PUT</span>'
                else:
                    badge = '<span class="asset-badge option">OPT</span>'
                desc = (first_opt.description or first_opt.underlying or '')[:25]
                total_weight = sum(float(o.weight_pct) for o in group['options'])
                total_pos_pnl = sum(float(o.position_pnl_pct or 0) for o in group['options']) / len(group['options'])
                total_ctrb = sum(float(o.contribution_pct or 0) for o in group['options'])
                pnl_cls = value_class(total_pos_pnl)
                ctrb_cls = value_class(total_ctrb)
                days = str(first_opt.holding_days) if first_opt.holding_days is not None else ''
                rows.append(f'<tr><td class="row-num">{row_num}</td><td class="ticker-col"><strong>{underlying}</strong></td><td class="badge-col">{badge}</td><td class="name-col">{desc}</td><td class="num days-col">{days}</td><td class="num">{fmt_pct_direct(total_weight)}</td><td class="num {pnl_cls}">{fmt_pct_direct(total_pos_pnl)}</td><td class="num {ctrb_cls}">{fmt_pct_direct(total_ctrb)}</td></tr>')

            # Option sub-rows only when multiple options per underlying
            if len(group['options']) > 1:
                for opt in group['options']:
                    strike = opt.strike
                    expiry = opt.expiry
                    opt_type = 'CALL' if opt.put_call == 'C' else 'PUT'

                    if strike:
                        strike_val = float(strike)
                        strike_str = f"${strike_val:.0f}" if strike_val >= 1 else f"${strike_val:.2f}"
                        opt_label = f'{strike_str} {opt_type} {expiry or "?"}'
                    else:
                        opt_label = f'{opt_type} {expiry or "?"}'

                    weight = float(opt.weight_pct)
                    pos_pnl = float(opt.position_pnl_pct or 0)
                    ctrb = float(opt.contribution_pct or 0)
                    pnl_cls = value_class(pos_pnl)
                    ctrb_cls = value_class(ctrb)
                    days = str(opt.holding_days) if opt.holding_days is not None else ''
                    rows.append(f'<tr class="sub-row"><td></td><td class="ticker-col"></td><td class="badge-col"></td><td class="name-col sub">{opt_label}</td><td class="num days-col">{days}</td><td class="num">{fmt_pct_direct(weight)}</td><td class="num {pnl_cls}">{fmt_pct_direct(pos_pnl)}</td><td class="num {ctrb_cls}">{fmt_pct_direct(ctrb)}</td></tr>')

        # Summary row
        total_long = sum(float(p.weight_pct) for p in positions if float(p.quantity) >= 0)
        total_short = sum(abs(float(p.weight_pct)) for p in positions if float(p.quantity) < 0)
        # Sum of contributions from price movements of existing positions
        # Note: May not equal Unrealized P/L when positions change size (buys/sells)
        total_ctrb = sum(float(p.contribution_pct or 0) for p in positions)
        ctrb_class = value_class(total_ctrb)

        rows.append(f'<tr class="total"><td></td><td colspan="3">Total: {fmt_pct_direct(total_long)} Long · {fmt_pct_direct(total_short)} Short</td><td></td><td></td><td></td><td class="num {ctrb_class}">{fmt_pct_direct(total_ctrb)}</td></tr>')

        html += f'''<table class="positions-compact">
    <thead>{headers}</thead>
    <tbody>{"".join(rows)}</tbody>
</table>
'''
        return html

    # =========================================================================
    # GREEKS SECTION
    # =========================================================================

    def _build_greeks_section(self, greeks: GreeksData, stress_tests=()) -> str:
        """Generate Greeks dashboard section."""
        if not greeks:
            return ""

        g = greeks
        theta_class = 'negative' if float(g.theta_pct) < 0 else ''

        html = f'''<div class="risk-dashboard">
    <h4>Options Greeks (% of NAV)</h4>
    <table class="compact greeks-table">
        <tr>
            <td>Net Delta</td><td class="num">{float(g.delta_pct):+.2f}%</td>
            <td class="desc">exposure per 1% move</td>
        </tr>
        <tr>
            <td>Net Gamma</td><td class="num">{float(g.gamma_pct):+.2f}%</td>
            <td class="desc">Delta change per 1% move</td>
        </tr>
        <tr>
            <td>Net Theta</td><td class="num {theta_class}">{float(g.theta_pct):+.2f}%</td>
            <td class="desc">daily decay</td>
        </tr>
        <tr>
            <td>Net Vega</td><td class="num">{float(g.vega_pct):+.2f}%</td>
            <td class="desc">per 1% IV change</td>
        </tr>
    </table>
    <p class="text-muted text-small">{g.options_count} options · IV sourced from Yahoo Finance</p>
'''

        # Stress tests
        if stress_tests:
            html += '''
    <h4>Stress Tests</h4>
    <p class="text-muted text-small">Delta-Gamma-Vega approximation, losses capped at premium</p>
    <table class="compact stress-tests">
        <tr><th>Scenario</th><th>Impact</th></tr>
'''
            for st in stress_tests:
                pnl = float(st.estimated_pnl_pct)
                pnl_class = value_class(pnl)
                html += f'''<tr>
    <td>{st.scenario_name}</td>
    <td class="num {pnl_class}">{pnl:+.1f}%</td>
</tr>'''
            html += '</table>'

        html += '</div>'
        return html

    # =========================================================================
    # TOP CONTRIBUTORS
    # =========================================================================

    def _build_contributors(self, winners, losers) -> str:
        """Generate top contributors section."""
        html = '<div class="contributors">'

        if winners:
            html += '<div class="contributors-column winners"><h4>Top Winners</h4>'
            for w in winners[:5]:
                val = float(w.contribution_pct)
                html += f'<div class="contributor-item"><span class="contributor-symbol">{w.symbol}</span><span class="contributor-value positive">+{fmt_pct_direct(val)}</span></div>'
            html += '</div>'

        if losers:
            html += '<div class="contributors-column losers"><h4>Top Losers</h4>'
            for l in losers[:5]:
                val = float(l.contribution_pct)
                html += f'<div class="contributor-item"><span class="contributor-symbol">{l.symbol}</span><span class="contributor-value negative">{fmt_pct_direct(val)}</span></div>'
            html += '</div>'

        html += '</div>'
        return html

    # =========================================================================
    # ACCOUNT PERIOD RETURNS TABLE
    # =========================================================================

    def _build_account_period_returns_table(self, pr: PeriodReturns, data: ReportData) -> str:
        """Generate period returns table for account section with YTD Multiple row."""
        bench_period_returns = data.benchmark_period_returns or {}
        bench_names = list(bench_period_returns.keys())[:3]

        # Header - use "Portfolio" for account column to match OLD
        header = "<tr><th>Period</th><th>Portfolio</th>"
        for bn in bench_names:
            header += f"<th>{bn}</th>"
        header += "</tr>"

        rows = []
        periods = [
            ('Daily', pr.daily),
            ('Week (5d)', pr.week),
            ('MTD', pr.mtd),
            ('QTD', pr.qtd),
            ('YTD', pr.ytd),
        ]

        for label, val in periods:
            if val is None:
                continue
            v = float(val)
            row = f'<tr><td>{label}</td><td class="num {value_class(v)}">{fmt_pct(v)}</td>'
            for bn in bench_names:
                bpr = bench_period_returns.get(bn)
                bval = None
                if bpr:
                    if label == 'Daily':
                        bval = bpr.daily
                    elif label == 'Week (5d)':
                        bval = bpr.week
                    elif label == 'MTD':
                        bval = bpr.mtd
                    elif label == 'QTD':
                        bval = bpr.qtd
                    elif label == 'YTD':
                        bval = bpr.ytd
                if bval is not None:
                    bv = float(bval)
                    row += f'<td class="num {value_class(bv)}">{fmt_pct(bv)}</td>'
                else:
                    row += '<td>—</td>'
            row += '</tr>'
            rows.append(row)

        # YTD Multiple row - matches OLD report
        ytd = float(pr.ytd) if pr.ytd else None
        if ytd and ytd != 0:
            mult_row = '<tr class="highlight"><td><strong>YTD Multiple</strong></td><td>—</td>'
            for bn in bench_names:
                bpr = bench_period_returns.get(bn)
                bval = float(bpr.ytd) if bpr and bpr.ytd else None
                if bval and bval != 0:
                    mult = ytd / bval
                    mult_row += f'<td class="num"><strong>{mult:.1f}x</strong></td>'
                else:
                    mult_row += '<td>—</td>'
            mult_row += '</tr>'
            rows.append(mult_row)

        return f'''<table class="compact">
    <thead>{header}</thead>
    <tbody>{"".join(rows)}</tbody>
</table>'''

    # =========================================================================
    # BENCHMARKS TABLE
    # =========================================================================

    def _build_benchmarks_table(self, data: ReportData) -> str:
        """Generate benchmark comparison table with portfolio row."""
        if not data.benchmarks:
            return ""

        rows = []

        # Portfolio row first
        m = data.metrics
        port_ret = float(m.twr) * 100
        port_vol = f"{float(m.volatility) * 100:.1f}%" if m.volatility else "—"
        port_sharpe = f"{float(m.sharpe_ratio):.2f}" if m.sharpe_ratio else "—"
        port_dd = float(m.max_drawdown) * 100

        rows.append(f'''<tr class="highlight">
    <td><strong>Portfolio</strong></td>
    <td class="num {value_class(port_ret)}"><strong>{port_ret:+.1f}%</strong></td>
    <td class="num"><strong>{port_vol}</strong></td>
    <td class="num"><strong>{port_sharpe}</strong></td>
    <td class="num negative"><strong>{port_dd:.1f}%</strong></td>
    <td class="num">—</td>
</tr>''')

        # Benchmark rows
        for ticker, b in data.benchmarks.items():
            ret = float(b.return_pct) * 100
            ret_cls = value_class(ret)
            alpha = float(b.alpha) * 100 if b.alpha else 0
            alpha_cls = value_class(alpha)
            vol_str = f"{float(b.volatility) * 100:.1f}%" if b.volatility else "—"
            sharpe_str = f"{float(b.sharpe):.2f}" if b.sharpe else "—"
            max_dd = float(b.max_drawdown) * 100

            rows.append(f'''<tr>
    <td>{b.name}</td>
    <td class="num {ret_cls}">{ret:+.1f}%</td>
    <td class="num">{vol_str}</td>
    <td class="num">{sharpe_str}</td>
    <td class="num negative">{max_dd:.1f}%</td>
    <td class="num {alpha_cls}">{alpha:+.1f}%</td>
</tr>''')

        return f'''<table>
    <thead><tr><th></th><th>Return</th><th>Vol</th><th>Sharpe</th><th>Max DD</th><th>Alpha</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
</table>'''

    # =========================================================================
    # TRADING STATS
    # =========================================================================

    def _build_trading_stats(self, ts: TradingStats, label: str = "Portfolio") -> str:
        """Generate trading statistics section.

        Args:
            ts: TradingStats contract with win/loss data
            label: Section label (e.g., "Portfolio", "Strategy A")

        Win/loss stats are based on fully closed positions, not individual trades.
        NOTE: No dollar values shown to protect AUM privacy.
        """
        win_rate = float(ts.win_rate) if ts.win_rate else 0
        profit_factor = float(ts.profit_factor) if ts.profit_factor else 0
        turnover = float(ts.turnover_pct) if ts.turnover_pct else 0
        avg_win = float(ts.avg_win_pct) if ts.avg_win_pct else 0
        avg_loss = float(ts.avg_loss_pct) if ts.avg_loss_pct else 0

        # Win/Loss ratio = |avg_win| / |avg_loss|
        win_loss_ratio = abs(avg_win / avg_loss) if avg_loss != 0 else 0

        closed_count = ts.winning_trades + ts.losing_trades

        # Trade type breakdown
        sell_trades = ts.closing_trades + ts.trim_trades + ts.fractional_trades

        html = f'''<h2>Trading Statistics — {label}</h2>
<p class="note">Win/loss metrics based on <strong>fully closed positions</strong>.
Trims and fractional shares excluded from win/loss but included in Realized P/L.</p>

<h4>Trade Breakdown</h4>
<table class="compact">
    <thead><tr><th>Type</th><th>Count</th><th>Description</th></tr></thead>
    <tbody>
        <tr><td>Opening (BUY)</td><td class="num">{ts.opening_trades}</td><td>New/add positions</td></tr>
        <tr><td>Full Closes</td><td class="num">{ts.closing_trades}</td><td>Fully exited positions</td></tr>
        <tr><td>Trims</td><td class="num">{ts.trim_trades}</td><td>Partial position reductions</td></tr>
        <tr><td>Fractional</td><td class="num">{ts.fractional_trades}</td><td>Dividend share sells</td></tr>
        <tr class="total"><td><strong>Total</strong></td><td class="num"><strong>{ts.total_trades}</strong></td><td></td></tr>
    </tbody>
</table>

<h4>Win/Loss Analysis (Closed Positions)</h4>
<table>
    <thead><tr><th>Metric</th><th>Value</th><th>Description</th></tr></thead>
    <tbody>
        <tr><td>Closed Positions</td><td class="num">{closed_count}</td><td>Fully closed</td></tr>
        <tr><td>Winners</td><td class="num positive">{ts.winning_trades}</td><td>Closed with profit</td></tr>
        <tr><td>Losers</td><td class="num negative">{ts.losing_trades}</td><td>Closed with loss</td></tr>
        <tr><td>Win Rate</td><td class="num">{fmt_pct(win_rate)}</td><td>Winners / Closed</td></tr>
        <tr><td>Avg Win</td><td class="num positive">{fmt_pct_direct(avg_win, show_sign=True)}</td><td>Avg P/L % on winners</td></tr>
        <tr><td>Avg Loss</td><td class="num negative">{fmt_pct_direct(avg_loss, show_sign=True)}</td><td>Avg P/L % on losers</td></tr>
        <tr><td>Win/Loss Ratio</td><td class="num">{fmt_num(win_loss_ratio)}</td><td>|Avg Win| / |Avg Loss|</td></tr>
        <tr><td>Profit Factor</td><td class="num">{fmt_num(profit_factor)}</td><td>Gross profit / Gross loss</td></tr>
    </tbody>
</table>

<h4>Activity</h4>
<table class="compact">
    <tr><td>Turnover</td><td class="num">{fmt_pct_direct(turnover)}</td><td>Trading volume vs NAV</td></tr>
</table>
'''

        # Breakdown by asset class (counts only, no $ values)
        if ts.trades_by_class:
            html += '<h4>By Asset Class</h4>\n<table class="compact">\n<tr><th>Class</th><th>Trades</th></tr>'
            for cls, count in ts.trades_by_class.items():
                html += f'<tr><td>{cls}</td><td class="num">{count}</td></tr>'
            html += '</table>'

        return html

    # =========================================================================
    # WEEKLY ACTIVITY
    # =========================================================================

    def _build_weekly_activity(self, activity: WeeklyActivity) -> str:
        """Build weekly activity section showing new/closed/rebalanced positions.

        Shows position changes during the report period (not YTD cumulative).
        Excludes DRIP trades. Tickers only - no quantities or dollar amounts.
        """
        has_activity = (
            activity.new_positions or
            activity.closed_positions or
            activity.round_trips or
            activity.rebalanced_positions
        )

        if not has_activity:
            return ''

        html = '<h4>Period Activity</h4>'

        # Helper to format ticker with option details
        def fmt_ticker(p: PositionActivity) -> str:
            badge = self._get_asset_badge(p.asset_class)
            # For options, show strike/expiry
            if p.asset_class in ('OPT', 'FOP') and p.strike and p.expiry:
                pc = 'C' if p.put_call == 'C' else 'P'
                return f"{badge}{p.symbol} ({p.expiry.strftime('%b%d')} ${float(p.strike):.0f}{pc})"
            return f"{badge}{p.symbol}"

        # Side-by-side layout for Buys and Sells
        html += '<div class="activity-columns">'

        # Buys column (new positions + round trips)
        buys = list(activity.new_positions) + list(activity.round_trips)
        html += '<div class="activity-col">'
        html += f'<strong>Opened ({len(buys)})</strong><br>'
        if buys:
            tickers = [fmt_ticker(p) for p in buys]
            html += ', '.join(tickers)
        else:
            html += '<em>None</em>'
        html += '</div>'

        # Sells column (closed positions + round trips)
        sells = list(activity.closed_positions) + list(activity.round_trips)
        html += '<div class="activity-col">'
        html += f'<strong>Closed ({len(sells)})</strong><br>'
        if sells:
            tickers = [fmt_ticker(p) for p in sells]
            html += ', '.join(tickers)
        else:
            html += '<em>None</em>'
        html += '</div>'

        html += '</div>'  # end activity-columns

        # Rebalanced on single line below
        if activity.rebalanced_positions:
            tickers = [p.symbol for p in activity.rebalanced_positions]
            html += f'<div class="rebalance-line"><em>Rebalanced ({len(tickers)}):</em> '
            html += ', '.join(tickers)
            html += '</div>'

        return html

    def _get_asset_badge(self, asset_class: str) -> str:
        """Get HTML badge for asset class."""
        badges = {
            'OPT': '<span class="asset-badge option">OPT</span>',
            'FOP': '<span class="asset-badge option">FOP</span>',
            'FUT': '<span class="asset-badge future">FUT</span>',
            'STK': '',
            'ETF': '<span class="asset-badge etf">ETF</span>',
        }
        return badges.get(asset_class, '')

    # =========================================================================
    # DISCLAIMER
    # =========================================================================

    def _build_disclaimer(self, data: ReportData) -> str:
        """Generate disclaimer footer."""
        generated_date = data.generated_at[:10] if data.generated_at else datetime.now().strftime('%Y-%m-%d')

        return f'''<div class="main-content">
<div class="disclaimer">
    <p>Report generated on {generated_date}. Past performance does not guarantee future results.
    All returns shown are time-weighted returns (TWR). Investment strategies involve risk of loss.
    This document is confidential and intended solely for the recipient.</p>
</div>
</div>'''
