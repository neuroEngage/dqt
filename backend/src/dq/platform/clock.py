"""Clock implementations (SystemClock and FixedClock)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


class SystemClock:
    """Returns current UTC datetime."""

    def now(self) -> datetime:
        """Return current UTC time."""
        return datetime.now(UTC)


class FixedClock:
    """Deterministic clock for tests; never drifts unless explicitly advanced."""

    def __init__(self, initial: datetime | None = None) -> None:
        if initial is None:
            self._now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
        elif initial.tzinfo is None:
            self._now = initial.replace(tzinfo=UTC)
        else:
            self._now = initial.astimezone(UTC)

    def now(self) -> datetime:
        """Return the fixed UTC time."""
        return self._now

    def advance(self, seconds: float = 0.0, **kwargs: float) -> datetime:
        """Advance the clock by the given delta and return the new time."""
        self._now = self._now + timedelta(seconds=seconds, **kwargs)
        return self._now

    def set(self, dt: datetime) -> None:
        """Set the clock to a specific datetime (normalized to UTC)."""
        self._now = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
