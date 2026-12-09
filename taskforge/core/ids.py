"""Time-sortable identifiers.

No external dependency: 48 bits of millisecond timestamp + 80 bits of entropy,
rendered as 26 chars of Crockford base32 (ULID-shaped). Sorting by id roughly
sorts by creation time, which keeps the ledger pleasant to eyeball.
"""

from __future__ import annotations

import secrets
import time

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_id(prefix: str) -> str:
    """Return ``<prefix>_<26-char time-sortable id>``."""
    ts = int(time.time() * 1000) & ((1 << 48) - 1)
    value = (ts << 80) | secrets.randbits(80)
    chars = [_ALPHABET[value >> (5 * i) & 0x1F] for i in range(26)]
    return f"{prefix}_{''.join(reversed(chars))}"
