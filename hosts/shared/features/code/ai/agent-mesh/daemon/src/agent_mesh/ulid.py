"""ULIDs: Crockford base32 encoding and a monotonic generator."""

import os
import time
from typing import Callable, Optional

from .config import is_ulid

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_DECODE = {char: index for index, char in enumerate(ALPHABET)}
_MAX_VALUE = (1 << 128) - 1
_RANDOM_BITS = 80


def encode(value: int) -> str:
    """Encode a 128-bit integer as 26 characters."""
    if not 0 <= value <= _MAX_VALUE:
        raise ValueError("ULID value out of 128-bit range")
    return "".join(ALPHABET[(value >> shift) & 31] for shift in range(125, -1, -5))


def decode(text: str) -> int:
    """Decode a ULID string; raise ValueError if it is not one."""
    if not is_ulid(text):
        raise ValueError(f"not a ULID: {text!r}")
    value = 0
    for char in text:
        value = (value << 5) | _DECODE[char]
    if value > _MAX_VALUE:
        raise ValueError(f"ULID overflows 128 bits: {text!r}")
    return value


def timestamp_ms(text: str) -> int:
    """The millisecond timestamp a ULID carries."""
    return decode(text) >> _RANDOM_BITS


def _clock_ms() -> int:
    return time.time_ns() // 1_000_000


def _random_bits() -> int:
    return int.from_bytes(os.urandom(10), "big")


class MonotonicUlid:
    """Generates strictly increasing ULIDs, even within one millisecond or after the clock goes back."""

    def __init__(
        self,
        clock_ms: Callable[[], int] = _clock_ms,
        random_bits: Callable[[], int] = _random_bits,
    ) -> None:
        self._clock_ms = clock_ms
        self._random_bits = random_bits
        self._last = -1

    def next(self, floor: Optional[str] = None) -> str:
        """A new ULID greater than the previous one and, if given, than `floor`."""
        lowest = self._last
        if floor is not None:
            lowest = max(lowest, decode(floor))
        candidate = (self._clock_ms() << _RANDOM_BITS) | (
            self._random_bits() & ((1 << _RANDOM_BITS) - 1)
        )
        if candidate <= lowest:
            candidate = lowest + 1
        if candidate > _MAX_VALUE:
            raise OverflowError("ULID space exhausted")
        self._last = candidate
        return encode(candidate)
