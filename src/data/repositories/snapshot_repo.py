"""
Snapshot repository - Daily NAV snapshots and history.
"""
from datetime import date
from decimal import Decimal
from typing import List, Optional, Tuple
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import DailySnapshot, CashTransaction
from ...core.contracts import AccountHistory


class SnapshotRepository:
    """Repository for DailySnapshot entity."""

    def __init__(self, session: Session):
        self.session = session

    def get_by_account_date(
        self,
        account_id: int,
        snapshot_date: date
    ) -> Optional[DailySnapshot]:
        """Get snapshot for specific account and date."""
        return self.session.query(DailySnapshot).filter(
            DailySnapshot.account_id == account_id,
            DailySnapshot.date == snapshot_date
        ).first()

    def get_date_range(
        self,
        account_id: int,
        start_date: date,
        end_date: date
    ) -> List[DailySnapshot]:
        """Get snapshots for account within date range, ordered by date."""
        return self.session.query(DailySnapshot).filter(
            DailySnapshot.account_id == account_id,
            DailySnapshot.date >= start_date,
            DailySnapshot.date <= end_date
        ).order_by(DailySnapshot.date).all()

    def get_latest_date(self, account_id: int = None) -> Optional[date]:
        """Get most recent snapshot date, optionally for specific account."""
        query = self.session.query(func.max(DailySnapshot.date))
        if account_id:
            query = query.filter(DailySnapshot.account_id == account_id)
        result = query.scalar()
        return result

    def get_earliest_date(self, account_id: int = None) -> Optional[date]:
        """Get earliest snapshot date."""
        query = self.session.query(func.min(DailySnapshot.date))
        if account_id:
            query = query.filter(DailySnapshot.account_id == account_id)
        return query.scalar()

    def get_account_history(
        self,
        account_id: int,
        ibkr_account_id: str,
        start_date: date,
        end_date: date
    ) -> AccountHistory:
        """
        Get account history as domain contract.

        Returns AccountHistory with dates, navs, and external cash flows.
        """
        # Get snapshots
        snapshots = self.get_date_range(account_id, start_date, end_date)

        # Get external cash flows (deposits/withdrawals only)
        # Includes legacy types, new normalized type, and raw IBKR type for backward compat
        external_types = ('deposit', 'withdrawal', 'transfer_in', 'transfer_out',
                          'deposit_withdrawal',  # Normalized type from import
                          'Deposits/Withdrawals')  # Raw IBKR type (backward compat)
        cash_txns = self.session.query(CashTransaction).filter(
            CashTransaction.account_id == account_id,
            CashTransaction.date >= start_date,
            CashTransaction.date <= end_date,
            CashTransaction.type.in_(external_types)
        ).all()

        # Build cash flow lookup by date
        cash_flow_by_date = {}
        for txn in cash_txns:
            cash_flow_by_date[txn.date] = (
                cash_flow_by_date.get(txn.date, Decimal('0')) +
                Decimal(str(txn.amount))
            )

        # Build tuples
        dates = []
        navs = []
        cash_flows = []

        for snap in snapshots:
            dates.append(snap.date)
            navs.append(Decimal(str(snap.nav)))
            cash_flows.append(cash_flow_by_date.get(snap.date, Decimal('0')))

        # Build list of all cash flows with dates for Modified Dietz
        all_cash_flows = [
            (txn.date, float(txn.amount))
            for txn in cash_txns
        ]

        return AccountHistory(
            account_id=ibkr_account_id,
            dates=tuple(dates),
            navs=tuple(navs),
            cash_flows=tuple(cash_flows),
            all_cash_flows=tuple(all_cash_flows)
        )

    def upsert(
        self,
        account_id: int,
        snapshot_date: date,
        nav: Decimal,
        cash: Decimal = None,
        securities_value: Decimal = None,
        long_value: Decimal = None,
        short_value: Decimal = None
    ) -> DailySnapshot:
        """Insert or update snapshot for date."""
        existing = self.get_by_account_date(account_id, snapshot_date)

        if existing:
            existing.nav = nav
            if cash is not None:
                existing.cash = cash
            if securities_value is not None:
                existing.securities_value = securities_value
            if long_value is not None:
                existing.long_value = long_value
            if short_value is not None:
                existing.short_value = short_value
            return existing

        snapshot = DailySnapshot(
            account_id=account_id,
            date=snapshot_date,
            nav=nav,
            cash=cash,
            securities_value=securities_value,
            long_value=long_value,
            short_value=short_value
        )
        self.session.add(snapshot)
        return snapshot

    def get_nav_on_date(self, account_id: int, target_date: date) -> Optional[Decimal]:
        """Get NAV for specific date, or closest prior date."""
        # Try exact date first
        snap = self.get_by_account_date(account_id, target_date)
        if snap:
            return Decimal(str(snap.nav))

        # Get closest prior
        snap = self.session.query(DailySnapshot).filter(
            DailySnapshot.account_id == account_id,
            DailySnapshot.date < target_date
        ).order_by(DailySnapshot.date.desc()).first()

        return Decimal(str(snap.nav)) if snap else None
