"""FotMob source state and safe failure details for an operating football scan."""
from datetime import datetime
from hashlib import sha256
from urllib.error import HTTPError

from .. import euro_soccer_store, fotmob
from ..adapters.contracts import BudgetExhaustedError
from .database import CALENDAR_SCOPE


class CalendarAccess:
    def __init__(self, events=None, *, preview=False):
        self.events = events
        self.preview = preview
        self.key = self.pause = recovery = None
        if events is not None:
            self.key, self.pause, _, recovery = euro_soccer_store.calendar_state(events)
        self.recovered_at = datetime.fromisoformat(recovery["recovered_utc"]) if recovery else None

    def status(self):
        if self.pause is None:
            return {"status": "active"}
        result = {"status": "paused", "category": self.pause["category"],
                  "http_status": self.pause["http_status"], "since_utc": self.pause["failed_utc"],
                  "league": self.pause["league"], "season": self.pause["season"]}
        if self.key is not None:
            result["pause_sha256"] = sha256(euro_soccer_store.document_bytes(self.key, self.pause)).hexdigest()
        return result

    def record_refusal(self, league, season, at, error):
        self.pause = {"scope": CALENDAR_SCOPE, "league": league, "season": season,
                      "failed_utc": at.isoformat(), "category": error.category, "http_status": error.http_status}
        if self.events is not None:
            self.pause = self.events.save(self.key, self.pause)


def calendar_failure(error):
    cause = error.__cause__ or error
    failure = {"error": "calendar_unavailable", "category": "calendar_read_error"}
    if isinstance(cause, HTTPError):
        failure.update(category="http_error", http_status=cause.code)
    elif isinstance(cause, TimeoutError):
        failure["category"] = "timeout"
    elif isinstance(cause, OSError):
        failure["category"] = "connection_error"
    elif isinstance(cause, (ValueError, fotmob.FotMobError)):
        failure["category"] = "invalid_calendar"
    elif isinstance(error, BudgetExhaustedError):
        failure["category"] = "fetch_budget"
    return failure
