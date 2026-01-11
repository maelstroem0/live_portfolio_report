#!/usr/bin/env python3
"""
Portfolio Tracker v2 - Main Entry Point

Usage:
    python -m src.main [command] [options]

Or:
    python src/main.py [command] [options]
"""
import sys
from pathlib import Path

# Add parent to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.presentation.cli.commands import cli


if __name__ == '__main__':
    cli()
