"""Engine 2: Zero-Cost On-Chain Funding & SN116/SN113 Launch Gate Monitor.

Checks in one fast call:
1. Bittensor Finney chain head block + exact blocks/hours remaining to SN113 Elo Round 1 (block 9,710,000).
2. Live Finney free TAO balance of Empire Coldkey (`System.Account` storage key via blake2_128_concat).
3. Live `closed_to_new_submissions` and `king` status across all 4 SN116 Carbon-JAX v3 mainnet doors.
"""
from __future__ import annotations

import hashlib
import json
import struct
import urllib.request
from typing import Any, Dict, List

from ._common import utc_now

EMPIRE_BITTENSOR_COLDKEY = "5DE7jNKW4dLzs931dmJdmTdE4XSM6GdvD2G8WDbYWBo62uJy"
SUBTENSOR_FINNEY_HTTPS = "https://entrypoint-finney.opentensor.ai:443"

SN113_ROUND1_BLOCK = 9_710_000
SN116_V3_DOORS = (
    ("ai-coldplate-nextstate-twin", "1.0", "https://coldplate-1-0.carbonphysics.ai"),
    ("coupled-actuator-nextstate-twin", "1.0", "https://actuator-1-0.carbonphysics.ai"),
    ("f08-ribbed-bracket", "2.2", "https://rb-2-2.carbonphysics.ai"),
    ("electric-motor-magnetics", "1.11", "https://motor-1-11.carbonphysics.ai"),
)
_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def ss58_to_pubkey_bytes(ss58_addr: str) -> bytes:
    """Decode a 32-byte Substrate AccountId public key from an SS58 address."""
    num = 0
    for ch in ss58_addr:
        idx = _B58_ALPHABET.find(ch)
        if idx < 0:
            raise ValueError(f"Invalid Base58 char in SS58 address: {ch!r}")
        num = num * 58 + idx
    raw = num.to_bytes((num.bit_length() + 7) // 8, "big")
    # Preserve leading zero bytes
    pad = 0
    for ch in ss58_addr:
        if ch == "1":
            pad += 1
        else:
            break
    raw = (b"\x00" * pad) + raw
    if len(raw) < 35:
        raise ValueError(f"SS58 payload too short ({len(raw)} bytes)")
    # Standard 1-byte prefix (format < 64) -> 1 prefix + 32 pubkey + 2 checksum = 35 bytes
    return raw[1:33]


def _twox128(data: bytes) -> bytes:
    # Substrate xxhash128 = xxhash64(seed=0) || xxhash64(seed=1)
    # Precomputed constants for "System" and "Account" avoid external xxhash dep!
    known = {
        b"System": bytes.fromhex("26aa394eea5630e07c48ae0c9558cef7"),
        b"Account": bytes.fromhex("b99d880ec681799c0cf30e8886371da9"),
    }
    if data in known:
        return known[data]
    raise ValueError(f"Unsupported twox128 literal: {data!r}")


def system_account_storage_key(ss58_addr: str) -> str:
    """Build exact Substrate `System.Account(AccountId)` storage key (`0x` hex)."""
    pub = ss58_to_pubkey_bytes(ss58_addr)
    h128 = hashlib.blake2b(pub, digest_size=16).digest()
    return "0x" + (_twox128(b"System") + _twox128(b"Account") + h128 + pub).hex()


def decode_system_account_free_rao(hex_data: str | None) -> int:
    """Decode `AccountInfo.data.free` (u128 LE at offset 16 after nonce+consumers+providers+sufficients)."""
    if not hex_data or not isinstance(hex_data, str):
        return 0
    raw = bytes.fromhex(hex_data[2:] if hex_data.startswith("0x") else hex_data)
    # AccountInfo layout: nonce(u32)+consumers(u32)+providers(u32)+sufficients(u32)=16B, then free(u128 LE)=16B
    if len(raw) < 32:
        return 0
    lo, hi = struct.unpack_from("<QQ", raw, 16)
    return lo + (hi << 64)


def poll_sn116_sn113_launch_readiness(
    *,
    coldkey_ss58: str = EMPIRE_BITTENSOR_COLDKEY,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """Query live Finney block, coldkey free TAO balance, and all 4 SN116 v3 door gates."""
    def _rpc(method: str, params: List[Any], rid: int) -> Any:
        req = urllib.request.Request(
            SUBTENSOR_FINNEY_HTTPS,
            data=json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "compute-empire-m2/2.3"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace")).get("result")

    hdr = _rpc("chain_getHeader", [], 1) or {}
    head_block = int(str(hdr.get("number") or "0x0"), 16)
    acct_hex = _rpc("state_getStorage", [system_account_storage_key(coldkey_ss58)], 2)
    free_rao = decode_system_account_free_rao(acct_hex)
    free_tao = round(free_rao / 1e9, 9)

    doors: List[Dict[str, Any]] = []
    open_doors = 0
    for cid, ver, base in SN116_V3_DOORS:
        entry: Dict[str, Any] = {"challenge_id": cid, "version": ver, "url": base}
        try:
            r1 = json.loads(
                urllib.request.urlopen(
                    urllib.request.Request(f"{base}/carbon/v1/construction/intake", headers={"User-Agent": "carbon-miner/1"}),
                    timeout=timeout,
                ).read()
            )
            r2 = json.loads(
                urllib.request.urlopen(
                    urllib.request.Request(f"{base}/carbon/v1/koth/{cid}", headers={"User-Agent": "carbon-miner/1"}),
                    timeout=timeout,
                ).read()
            )
            closed = bool(r1.get("closed_to_new_submissions", False))
            if not closed:
                open_doors += 1
            entry.update(
                {
                    "ok": True,
                    "closed_to_new_submissions": closed,
                    "king": r2.get("king"),
                    "to_beat": r2.get("to_beat"),
                    "finalized_block": (r1.get("snapshot") or {}).get("finalized_block"),
                }
            )
        except Exception as exc:
            entry.update({"ok": False, "error": str(exc)[:160]})
        doors.append(entry)

    blocks_to_sn113 = max(0, SN113_ROUND1_BLOCK - head_block)
    return {
        "ok": True,
        "checked_at_utc": utc_now(),
        "finney_head_block": head_block,
        "coldkey_ss58": coldkey_ss58,
        "coldkey_free_rao": free_rao,
        "coldkey_free_tao": free_tao,
        "ready_for_sn116_reg": free_tao >= 0.005,
        "ready_for_sn113_reg": free_tao >= 1.05,
        "sn113_round1_block": SN113_ROUND1_BLOCK,
        "sn113_blocks_remaining": blocks_to_sn113,
        "sn113_hours_remaining_est": round(blocks_to_sn113 * 12 / 3600, 2),
        "sn116_v3_open_doors_count": open_doors,
        "sn116_v3_doors": doors,
    }


if __name__ == "__main__":
    print(json.dumps(poll_sn116_sn113_launch_readiness(), indent=2))
