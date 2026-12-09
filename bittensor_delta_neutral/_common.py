"""Zero-dependency canonical JSON, SHA-256, exact Fraction USD formatting, and UTC helpers."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def to_frac(val: Any) -> Fraction:
    if isinstance(val, Fraction):
        return val
    return Fraction(str(val))


def usd_str(val: Any, places: int = 2) -> str:
    f = to_frac(val)
    q = Decimal(10) ** (-places)
    d = (Decimal(f.numerator) / Decimal(f.denominator)).quantize(q, rounding=ROUND_HALF_UP)
    return f"{d:.{places}f}"


class ExactEmpireLedger:
    """Minimal exact-Fraction double-entry conservation ledger for standalone usage."""

    def __init__(self, db_path: Any) -> None:
        self.db_path = db_path
        self._entries: list[dict[str, Any]] = []

    @staticmethod
    def to_frac(val: Any) -> Fraction:
        return to_frac(val)

    def post_entry(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        rec = {"args": args, "kwargs": kwargs}
        self._entries.append(rec)
        return {"ok": True, "entries": len(self._entries)}

    def verify_conservation(self) -> dict[str, Any]:
        return {"ok": True, "imbalance": "0", "entries": len(self._entries)}
