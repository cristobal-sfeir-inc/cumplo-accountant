"""How up to date an answer is."""

from datetime import UTC, datetime, timedelta

from cumplo_accountant.models import PortfolioState

# NOTE: Accounts aren't read at night, for ten hours
MAX_AGE = timedelta(hours=12)


def describe(state: PortfolioState) -> dict:
    """Describe how up to date a portfolio is."""
    old = not state.as_of or datetime.now(UTC) - state.as_of > MAX_AGE
    return {
        "as_of": state.as_of,
        "stale": old or bool(state.error),
        "stale_reason": state.error or ("The last reading is old" if old else None),
        "reconciled": state.reconciled,
        "unread_credits": state.unread_credits,
    }
