"""Short, sortable, prefixed ids such as hof_01jf3k9x2m and mem_01jf3k9x2m."""

from __future__ import annotations

import secrets
import time

_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"  # Crockford base32, lower case


def _b32(n: int, width: int) -> str:
    out = []
    for _ in range(width):
        out.append(_ALPHABET[n & 31])
        n >>= 5
    return "".join(reversed(out))


def new_id(prefix: str) -> str:
    ms = int(time.time() * 1000)
    return f"{prefix}_{_b32(ms, 9)}{_b32(secrets.randbits(30), 6)}"
