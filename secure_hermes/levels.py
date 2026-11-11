"""Classification levels from the Abu Dhabi DoH data classification standard."""

from __future__ import annotations

from enum import IntEnum


class Level(IntEnum):
    """Four ordered levels. Higher means more restricted; code may only ever raise a level."""

    OPEN = 0
    CONFIDENTIAL = 1
    SENSITIVE = 2
    SECRET = 3

    @classmethod
    def parse(cls, value: str) -> Level:
        """Parse a level name case-insensitively. Raises ValueError on unknown names or non-strings."""
        if not isinstance(value, str):
            raise ValueError(f"classification level must be a name, not {type(value).__name__}")
        try:
            return cls[value.strip().upper()]
        except KeyError as exc:
            raise ValueError(f"unknown classification level: {value!r}") from exc

    def raised(self, steps: int = 1) -> Level:
        """Return the level `steps` above this one, capped at SECRET."""
        return Level(min(int(self) + steps, int(Level.SECRET)))


def max_level(*levels: Level) -> Level:
    """The most restrictive of the given levels (OPEN if none)."""
    return max(levels, default=Level.OPEN)
