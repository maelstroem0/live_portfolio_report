"""
Account repository - CRUD operations for Account model.
"""
from typing import List, Optional
from sqlalchemy.orm import Session

from ..models import Account


class AccountRepository:
    """Repository for Account entity."""

    def __init__(self, session: Session):
        self.session = session

    def get_all(self) -> List[Account]:
        """Get all accounts."""
        return self.session.query(Account).all()

    def get_by_id(self, id: int) -> Optional[Account]:
        """Get account by primary key."""
        return self.session.query(Account).filter(Account.id == id).first()

    def get_by_account_id(self, account_id: str) -> Optional[Account]:
        """Get account by IBKR account ID."""
        return self.session.query(Account).filter(
            Account.account_id == account_id
        ).first()

    def get_or_create(self, account_id: str, name: str) -> Account:
        """Get existing account or create new one."""
        account = self.get_by_account_id(account_id)
        if account is None:
            account = Account(account_id=account_id, name=name)
            self.session.add(account)
            self.session.flush()  # Get the ID
        return account

    def create(self, account_id: str, name: str, account_type: str = None) -> Account:
        """Create a new account."""
        account = Account(
            account_id=account_id,
            name=name,
            account_type=account_type
        )
        self.session.add(account)
        self.session.flush()
        return account

    def delete(self, account: Account):
        """Delete an account."""
        self.session.delete(account)
