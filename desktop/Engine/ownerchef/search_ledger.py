"""Bound repeated read-only searches inside a single synthetic run."""

from dataclasses import dataclass, field
import sqlite3


class SearchBudgetExceeded(RuntimeError):
    """The current turn/card cannot make another search."""


@dataclass
class SearchPage:
    results: list[dict]
    complete: bool = True


@dataclass
class _Scope:
    seen: set[int | str] = field(default_factory=set)
    no_new_count: int = 0
    transient_failures: int = 0


class SearchLedger:
    """A per-run ledger, separate from ordinary operator context search."""

    def __init__(self, max_seen=256, max_scopes=128):
        if type(max_seen) is not int or max_seen < 1 or type(max_scopes) is not int or max_scopes < 1:
            raise ValueError("search ledger bounds must be positive integers")
        self.max_seen = max_seen
        self.max_scopes = max_scopes
        self._scopes = {}

    def run(self, turn_id, card_id, search, *args, **kwargs):
        """Call a bounded reader; accept a row list or a SearchPage."""
        key = (turn_id, card_id)
        if key not in self._scopes:
            if len(self._scopes) >= self.max_scopes:
                raise SearchBudgetExceeded("SEARCH_BUDGET_EXCEEDED")
            self._scopes[key] = _Scope()
        scope = self._scopes[key]
        if scope.no_new_count >= 6:
            raise SearchBudgetExceeded("SEARCH_BUDGET_EXCEEDED")

        try:
            result = search(*args, **kwargs)
            page = result if isinstance(result, SearchPage) else SearchPage(result)
            if not page.complete:
                scope.transient_failures += 1
        except (TimeoutError, sqlite3.OperationalError):
            scope.transient_failures += 1
            page = SearchPage([], complete=False)

        if page.complete:
            added = False
            for row in page.results:
                row_id = row.get("entry_id", row.get("stored_ref", row.get("id")))
                if type(row_id) not in (int, str):
                    raise ValueError("search result requires a stable ID")
                if len(scope.seen) < self.max_seen and row_id not in scope.seen:
                    scope.seen.add(row_id)
                    added = True
            scope.no_new_count = 0 if added else scope.no_new_count + 1

        return {
            "results": page.results,
            "complete": page.complete,
            "hint": "No new context; change the search query or continue without search."
                    if scope.no_new_count >= 3 else None,
            "no_new_count": scope.no_new_count,
            "transient_failures": scope.transient_failures,
        }
