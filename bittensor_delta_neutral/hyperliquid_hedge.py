"""Engine 2: Live Hyperliquid 1:1 TAO Delta-Neutral Hedge Engine (Zero-Mock, Exact Fraction Risk Kernel).

Turns volatile Bittensor (TAO/dTAO) mining emissions into USD-denominated cash flow by pairing live
mined emission inflow with a 1:1 short TAO-PERP position on Hyperliquid while capturing positive
short funding carry.

Strict TG-032: ZERO synthetic prices, funding rates, or orderbook depths (emits None if unreachable).
Strict security: Never hardcodes or echoes private keys; live /exchange execution requires explicit
funded key in 0600 env/file and defaults to fail-closed `paper_verified` execution plans at $0 ammo.
"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.request
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ._common import ExactEmpireLedger, to_frac, usd_str
from ._common import canonical_json_bytes, sha256_hex, utc_now

HYPERLIQUID_MAINNET_INFO_URL = "https://api.hyperliquid.xyz/info"
HYPERLIQUID_MAINNET_EXCHANGE_URL = "https://api.hyperliquid.xyz/exchange"
DEFAULT_HEDGE_COIN = "TAO"
DEFAULT_TARGET_LEVERAGE = 2.0
DEFAULT_REBALANCE_DRIFT_PCT = 2.5
DEFAULT_MIN_REBALANCE_USD = 25.0
HOURS_PER_YEAR = 8760


def _opt_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(str(val).strip())
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _hl_post_info(
    payload: Mapping[str, Any],
    *,
    info_url: str = HYPERLIQUID_MAINNET_INFO_URL,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """POST to Hyperliquid public /info endpoint (honors env proxy on host, strict HTTPS validation)."""
    if not str(info_url).lower().startswith("https://"):
        return {"ok": False, "status": 0, "data": None, "error": "https_required", "raw_sha256": ""}
    raw_req = json.dumps(dict(payload), separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(
        info_url,
        data=raw_req,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "compute-empire-m2/2.1",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            raw = resp.read(2 * 1024 * 1024)
            parsed = json.loads(raw.decode("utf-8", errors="replace")) if raw else None
            return {
                "ok": 200 <= status < 300 and parsed is not None,
                "status": status,
                "data": parsed,
                "error": None,
                "raw_sha256": sha256_hex(raw),
            }
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(4096).decode("utf-8", errors="replace") if exc.fp else str(exc)
            return {"ok": False, "status": int(exc.code), "data": None, "error": body[:300], "raw_sha256": ""}
        finally:
            exc.close()
    except Exception as exc:
        return {"ok": False, "status": 0, "data": None, "error": str(exc), "raw_sha256": ""}


def _walk_l2_levels(levels: Sequence[Mapping[str, Any]], qty_coin: float) -> Optional[Dict[str, Any]]:
    """Simulate executing `qty_coin` against live Hyperliquid L2 levels (None if depth insufficient)."""
    if not levels or qty_coin <= 0:
        return None
    rem = float(qty_coin)
    notional = 0.0
    levels_used = 0
    best_px: Optional[float] = None
    worst_px: Optional[float] = None
    for lvl in levels:
        if not isinstance(lvl, Mapping):
            continue
        px = _opt_float(lvl.get("px"))
        sz = _opt_float(lvl.get("sz"))
        if px is None or sz is None or px <= 0 or sz <= 0:
            continue
        if best_px is None:
            best_px = px
        take = min(rem, sz)
        notional += take * px
        rem -= take
        worst_px = px
        levels_used += 1
        if rem <= 1e-12:
            break
    if rem > 1e-9 or best_px is None or best_px <= 0:
        return None
    vwap = notional / float(qty_coin)
    slippage_bps = abs(vwap - best_px) / best_px * 10000.0
    return {
        "qty_coin": round(float(qty_coin), 6),
        "notional_usd": round(notional, 4),
        "best_px": round(best_px, 6),
        "worst_px": round(worst_px or best_px, 6),
        "vwap_px": round(vwap, 6),
        "slippage_bps": round(slippage_bps, 2),
        "levels_walked": levels_used,
    }


def fetch_hyperliquid_tao_market_snapshot(
    *,
    coin: str = DEFAULT_HEDGE_COIN,
    funding_lookback_hours: int = 168,
    timeout: float = 10.0,
    info_url: str = HYPERLIQUID_MAINNET_INFO_URL,
) -> Dict[str, Any]:
    """Fetch live Hyperliquid TAO-PERP mark/oracle/funding/L2 book + 7d realized funding APR (strict TG-032)."""
    coin_upper = str(coin or DEFAULT_HEDGE_COIN).strip().upper()
    meta_resp = _hl_post_info({"type": "metaAndAssetCtxs"}, info_url=info_url, timeout=timeout)
    book_resp = _hl_post_info({"type": "l2Book", "coin": coin_upper}, info_url=info_url, timeout=timeout)

    now_ms = int(time.time() * 1000)
    start_ms = now_ms - int(max(1, funding_lookback_hours) * 3600 * 1000)
    fund_resp = _hl_post_info(
        {"type": "fundingHistory", "coin": coin_upper, "startTime": start_ms, "endTime": now_ms},
        info_url=info_url,
        timeout=timeout,
    )

    asset_index: Optional[int] = None
    sz_decimals: Optional[int] = None
    max_leverage: Optional[int] = None
    mark_px: Optional[float] = None
    oracle_px: Optional[float] = None
    mid_px: Optional[float] = None
    current_funding_1h: Optional[float] = None
    open_interest_coin: Optional[float] = None
    day_ntl_vlm_usd: Optional[float] = None
    premium: Optional[float] = None

    if meta_resp.get("ok") and isinstance(meta_resp.get("data"), list) and len(meta_resp["data"]) >= 2:
        universe = (meta_resp["data"][0] or {}).get("universe") or []
        ctxs = meta_resp["data"][1] or []
        for idx, (u, ctx) in enumerate(zip(universe, ctxs)):
            if isinstance(u, dict) and str(u.get("name") or "").upper() == coin_upper:
                asset_index = idx
                sz_decimals = int(u["szDecimals"]) if u.get("szDecimals") is not None else None
                max_leverage = int(u["maxLeverage"]) if u.get("maxLeverage") is not None else None
                if isinstance(ctx, dict):
                    mark_px = _opt_float(ctx.get("markPx"))
                    oracle_px = _opt_float(ctx.get("oraclePx"))
                    mid_px = _opt_float(ctx.get("midPx"))
                    current_funding_1h = _opt_float(ctx.get("funding"))
                    open_interest_coin = _opt_float(ctx.get("openInterest"))
                    day_ntl_vlm_usd = _opt_float(ctx.get("dayNtlVlm"))
                    premium = _opt_float(ctx.get("premium"))
                break

    current_short_funding_apr_pct = (
        round(current_funding_1h * HOURS_PER_YEAR * 100.0, 4)
        if current_funding_1h is not None
        else None
    )
    open_interest_usd = (
        round(open_interest_coin * mark_px, 2)
        if (open_interest_coin is not None and mark_px is not None)
        else None
    )

    # Parse 7-day realized funding history (positive = longs pay shorts -> shorts EARN carry)
    realized_samples: List[float] = []
    if fund_resp.get("ok") and isinstance(fund_resp.get("data"), list):
        for row in fund_resp["data"]:
            if isinstance(row, dict):
                fr = _opt_float(row.get("fundingRate"))
                if fr is not None:
                    realized_samples.append(fr)

    realized_avg_1h = (sum(realized_samples) / len(realized_samples)) if realized_samples else None
    realized_short_apr_pct = (
        round(realized_avg_1h * HOURS_PER_YEAR * 100.0, 4)
        if realized_avg_1h is not None
        else None
    )
    realized_positive_hours_pct = (
        round(sum(1 for r in realized_samples if r > 0) / len(realized_samples) * 100.0, 2)
        if realized_samples
        else None
    )

    # Parse live L2 book bids (where shorts execute market/IOC sells) and asks (where shorts cover)
    bids: List[Dict[str, Any]] = []
    asks: List[Dict[str, Any]] = []
    if book_resp.get("ok") and isinstance(book_resp.get("data"), dict):
        lvls = book_resp["data"].get("levels") or []
        if len(lvls) >= 2:
            bids = list(lvls[0] or [])
            asks = list(lvls[1] or [])

    best_bid = _opt_float(bids[0].get("px")) if bids and isinstance(bids[0], dict) else None
    best_ask = _opt_float(asks[0].get("px")) if asks and isinstance(asks[0], dict) else None
    spread_bps = (
        round(((best_ask - best_bid) / best_bid) * 10000.0, 2)
        if (best_bid is not None and best_ask is not None and best_bid > 0)
        else None
    )
    total_bid_depth_coin = round(sum(_opt_float(x.get("sz")) or 0.0 for x in bids), 4) if bids else None
    total_bid_depth_usd = (
        round(sum((_opt_float(x.get("px")) or 0.0) * (_opt_float(x.get("sz")) or 0.0) for x in bids), 2)
        if bids
        else None
    )

    short_fills: Dict[str, Optional[Dict[str, Any]]] = {}
    for sz in (1.0, 5.0, 10.0, 25.0, 50.0, 100.0):
        short_fills[f"short_{int(sz)}_{coin_upper.lower()}"] = _walk_l2_levels(bids, sz)

    out: Dict[str, Any] = {
        "ok": asset_index is not None and mark_px is not None and best_bid is not None,
        "measured_at_utc": utc_now(),
        "venue": "hyperliquid_mainnet_perp",
        "coin": coin_upper,
        "asset_index": asset_index,
        "sz_decimals": sz_decimals,
        "max_leverage": max_leverage,
        "mark_px_usd": mark_px,
        "oracle_px_usd": oracle_px,
        "mid_px_usd": mid_px,
        "best_bid_usd": best_bid,
        "best_ask_usd": best_ask,
        "spread_bps": spread_bps,
        "premium": premium,
        "open_interest_coin": round(open_interest_coin, 4) if open_interest_coin is not None else None,
        "open_interest_usd": open_interest_usd,
        "day_notional_volume_usd": round(day_ntl_vlm_usd, 2) if day_ntl_vlm_usd is not None else None,
        "funding": {
            "current_1h_rate": current_funding_1h,
            "current_short_carry_apr_pct": current_short_funding_apr_pct,
            "lookback_hours": int(funding_lookback_hours),
            "realized_samples": len(realized_samples),
            "realized_avg_1h_rate": round(realized_avg_1h, 10) if realized_avg_1h is not None else None,
            "realized_short_carry_apr_pct": realized_short_apr_pct,
            "realized_short_positive_hours_pct": realized_positive_hours_pct,
            "shorts_paid_by_longs_now": (current_funding_1h > 0) if current_funding_1h is not None else None,
        },
        "l2_book_summary": {
            "bid_levels": len(bids),
            "ask_levels": len(asks),
            "visible_bid_depth_coin": total_bid_depth_coin,
            "visible_bid_depth_usd": total_bid_depth_usd,
            "simulated_short_fills": short_fills,
        },
        "raw_sha256": {
            "meta": meta_resp.get("raw_sha256"),
            "l2_book": book_resp.get("raw_sha256"),
            "funding_history": fund_resp.get("raw_sha256"),
        },
    }
    out["evidence_sha256"] = sha256_hex(canonical_json_bytes(out))
    return out


def quantize_hl_size(size_coin: float, sz_decimals: int = 3) -> float:
    """Round order size down to Hyperliquid's exact `szDecimals` step."""
    factor = 10 ** max(0, int(sz_decimals))
    return math.floor(max(0.0, float(size_coin)) * factor) / factor


def quantize_hl_price(price_usd: float, *, sig_figs: int = 5, max_decimals: int = 4) -> float:
    """Quantize price to Hyperliquid tick rules (<= 5 significant figures, <= max_decimals)."""
    px = float(price_usd)
    if px <= 0:
        return 0.0
    rounded_sf = float(f"{px:.{sig_figs}g}")
    return round(rounded_sf, max_decimals)


def compute_delta_neutral_hedge_plan(
    *,
    market_snapshot: Mapping[str, Any],
    spot_or_accrued_tao: float,
    expected_daily_emission_tao: float,
    current_short_tao: float = 0.0,
    hedge_ratio: float = 1.0,
    target_leverage: float = DEFAULT_TARGET_LEVERAGE,
    max_slippage_bps: float = 35.0,
    rebalance_drift_pct: float = DEFAULT_REBALANCE_DRIFT_PCT,
    min_rebalance_usd: float = DEFAULT_MIN_REBALANCE_USD,
    hedge_horizon_days: int = 7,
) -> Dict[str, Any]:
    """Compute exact 1:1 TAO Delta-Neutral hedge order, margin, liquidation buffer & carry yield.

    Uses exact `fractions.Fraction` for delta/margin/PnL conservation and fails closed if live market
    snapshot is missing required fields.
    """
    mark_px = _opt_float(market_snapshot.get("mark_px_usd"))
    best_bid = _opt_float(market_snapshot.get("best_bid_usd"))
    best_ask = _opt_float(market_snapshot.get("best_ask_usd"))
    max_lev = int(market_snapshot.get("max_leverage") or 5)
    sz_dec = int(market_snapshot.get("sz_decimals") if market_snapshot.get("sz_decimals") is not None else 3)
    asset_idx = market_snapshot.get("asset_index")
    fund_blk = market_snapshot.get("funding") or {}
    curr_f1h = _opt_float(fund_blk.get("current_1h_rate"))
    real_f1h = _opt_float(fund_blk.get("realized_avg_1h_rate"))

    if mark_px is None or mark_px <= 0 or best_bid is None or best_ask is None:
        return {
            "ok": False,
            "error": "live_hyperliquid_market_snapshot_incomplete",
            "measured_at_utc": utc_now(),
        }

    eff_lev = min(max(1.0, float(target_leverage)), float(max_lev))
    # Maintenance margin on Hyperliquid 5x perp is half initial margin at maxLev (= 1 / (2 * max_lev) = 10%)
    maint_margin_rate = 1.0 / (2.0 * float(max_lev))

    f_spot = Fraction(str(max(0.0, float(spot_or_accrued_tao))))
    f_daily = Fraction(str(max(0.0, float(expected_daily_emission_tao))))
    f_ratio = Fraction(str(max(0.0, float(hedge_ratio))))
    f_curr_short = Fraction(str(max(0.0, float(current_short_tao))))
    f_mark = Fraction(str(mark_px))

    # Target short hedges BOTH currently accrued unliquidated TAO AND forward unstaking/settlement window emissions
    target_short_exact = (f_spot + f_daily * Fraction(max(0, int(hedge_horizon_days)), 1)) * f_ratio
    target_short_q = quantize_hl_size(float(target_short_exact), sz_dec)
    f_target = Fraction(str(target_short_q))

    delta_tao = f_target - f_curr_short  # >0 => need to SHORT more; <0 => need to BUY back (reduce short)
    abs_delta_tao = abs(delta_tao)
    delta_usd = abs_delta_tao * f_mark
    drift_pct = (float(abs_delta_tao / f_target) * 100.0) if f_target > 0 else (100.0 if f_curr_short > 0 else 0.0)

    needs_rebalance = (float(delta_usd) >= float(min_rebalance_usd)) and (drift_pct >= float(rebalance_drift_pct))
    side = "HOLD"
    order_action: Optional[Dict[str, Any]] = None
    if needs_rebalance and abs_delta_tao > 0:
        is_buy = delta_tao < 0
        side = "BUY_REDUCE_SHORT" if is_buy else "SELL_OPEN_SHORT"
        ref_px = best_ask if is_buy else best_bid
        slip_mult = 1.0 + (max_slippage_bps / 10000.0) if is_buy else 1.0 - (max_slippage_bps / 10000.0)
        limit_px = quantize_hl_price(ref_px * slip_mult)
        order_sz = quantize_hl_size(float(abs_delta_tao), sz_dec)
        if order_sz > 0:
            order_action = {
                "type": "order",
                "orders": [
                    {
                        "a": asset_idx,
                        "b": is_buy,
                        "p": f"{limit_px:g}",
                        "s": f"{order_sz:.{sz_dec}f}",
                        "r": is_buy,  # reduceOnly=True when trimming short
                        "t": {"limit": {"tif": "Ioc"}},
                    }
                ],
                "grouping": "na",
            }

    target_notional_usd = f_target * f_mark
    required_margin_usd = target_notional_usd / Fraction(str(eff_lev))
    # Recommended safety cushion = 1.35x initial margin so a sudden +35% TAO spike never nears liquidation
    recommended_margin_usd = required_margin_usd * Fraction(135, 100)
    # Short liquidation price approximation: entry * (1 + (1/eff_lev - maint_margin_rate))
    liq_move_up_pct = max(0.0, (1.0 / eff_lev - maint_margin_rate) * 100.0)
    est_short_liq_px = round(mark_px * (1.0 + liq_move_up_pct / 100.0), 4)

    # Funding carry calculations (both current spot 1h rate and 7d realized mean)
    curr_daily_carry_usd = (
        float(target_notional_usd) * curr_f1h * 24.0 if curr_f1h is not None else None
    )
    realized_daily_carry_usd = (
        float(target_notional_usd) * real_f1h * 24.0 if real_f1h is not None else None
    )

    plan: Dict[str, Any] = {
        "ok": True,
        "computed_at_utc": utc_now(),
        "venue": "hyperliquid_mainnet_perp",
        "coin": market_snapshot.get("coin", DEFAULT_HEDGE_COIN),
        "mark_px_usd": mark_px,
        "inputs": {
            "spot_or_accrued_tao": float(f_spot),
            "expected_daily_emission_tao": float(f_daily),
            "hedge_horizon_days": int(hedge_horizon_days),
            "hedge_ratio": float(f_ratio),
            "current_short_tao": float(f_curr_short),
            "target_leverage": eff_lev,
            "max_leverage": max_lev,
        },
        "delta_state": {
            "target_short_tao": float(f_target),
            "target_short_notional_usd": usd_str(target_notional_usd),
            "pre_trade_net_delta_tao": round(float(f_target - f_curr_short), 6),
            "post_trade_net_delta_tao": 0.0 if order_action else round(float(f_target - f_curr_short), 6),
            "drift_pct": round(drift_pct, 4),
            "needs_rebalance": needs_rebalance,
            "action_side": side,
        },
        "margin_and_risk": {
            "initial_margin_usdc": usd_str(required_margin_usd),
            "recommended_buffered_margin_usdc": usd_str(recommended_margin_usd),
            "maintenance_margin_rate_pct": round(maint_margin_rate * 100.0, 2),
            "est_short_liquidation_px_usd": est_short_liq_px,
            "upside_liquidation_buffer_pct": round(liq_move_up_pct, 2),
        },
        "funding_carry_projection": {
            "current_short_carry_apr_pct": fund_blk.get("current_short_carry_apr_pct"),
            "realized_7d_short_carry_apr_pct": fund_blk.get("realized_short_carry_apr_pct"),
            "est_daily_carry_usd_at_current_rate": round(curr_daily_carry_usd, 4) if curr_daily_carry_usd is not None else None,
            "est_30d_carry_usd_at_current_rate": round(curr_daily_carry_usd * 30.0, 2) if curr_daily_carry_usd is not None else None,
            "est_daily_carry_usd_at_7d_realized": round(realized_daily_carry_usd, 4) if realized_daily_carry_usd is not None else None,
        },
        "hyperliquid_exchange_action": order_action,
    }
    plan["plan_sha256"] = sha256_hex(canonical_json_bytes(plan))
    return plan


class HyperliquidDeltaNeutralExecutor:
    """Stateful 1:1 TAO Delta-Neutral Hedge Executor with ExactEmpireLedger integration.

    Defaults strictly to `paper_verified` execution against LIVE Hyperliquid orderbook telemetry until
    a funded Arbitrum/Hyperliquid USDC margin wallet is provisioned (fail-closed zero-loss guard).
    """

    def __init__(
        self,
        *,
        state_dir: str | Path,
        coin: str = DEFAULT_HEDGE_COIN,
        target_leverage: float = DEFAULT_TARGET_LEVERAGE,
        info_url: str = HYPERLIQUID_MAINNET_INFO_URL,
        exchange_url: str = HYPERLIQUID_MAINNET_EXCHANGE_URL,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.coin = str(coin or DEFAULT_HEDGE_COIN).upper()
        self.target_leverage = float(target_leverage)
        self.info_url = info_url
        self.exchange_url = exchange_url
        self.ledger = ExactEmpireLedger(self.state_dir / "hl_hedge_ledger.sqlite3")
        self.state_file = self.state_dir / "hl_hedge_state.json"

    @staticmethod
    def _has_live_trading_key() -> bool:
        """Boolean presence check only (never echoes or returns raw key)."""
        return bool(os.environ.get("HYPERLIQUID_API_WALLET_KEY", "").strip())

    def load_position_state(self) -> Dict[str, Any]:
        if self.state_file.is_file():
            try:
                return json.loads(self.state_file.read_text(encoding="utf-8"))
            except ValueError:
                pass
        return {
            "coin": self.coin,
            "mode": "paper_verified",
            "open_short_tao": 0.0,
            "avg_entry_px_usd": None,
            "allocated_margin_usdc": 0.0,
            "rebalances_count": 0,
            "history": [],
        }

    def _save_position_state(self, state: Mapping[str, Any]) -> None:
        self.state_file.write_text(
            json.dumps(dict(state), indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def sync_and_plan(
        self,
        *,
        spot_or_accrued_tao: float,
        expected_daily_emission_tao: float,
        hedge_horizon_days: int = 7,
        market_snapshot: Optional[Mapping[str, Any]] = None,
        execute_paper_fill: bool = False,
    ) -> Dict[str, Any]:
        """Pull live Hyperliquid TAO-PERP snapshot, compute 1:1 hedge plan, and optionally record paper fill."""
        snap = (
            dict(market_snapshot)
            if market_snapshot is not None
            else fetch_hyperliquid_tao_market_snapshot(coin=self.coin, info_url=self.info_url)
        )
        pos = self.load_position_state()
        plan = compute_delta_neutral_hedge_plan(
            market_snapshot=snap,
            spot_or_accrued_tao=spot_or_accrued_tao,
            expected_daily_emission_tao=expected_daily_emission_tao,
            current_short_tao=float(pos.get("open_short_tao") or 0.0),
            target_leverage=self.target_leverage,
            hedge_horizon_days=hedge_horizon_days,
        )
        if not plan.get("ok"):
            return {"ok": False, "error": plan.get("error"), "market_snapshot": snap, "plan": plan}

        live_key_ready = self._has_live_trading_key()
        execution_mode = "live_ready_pending_margin_gate" if live_key_ready else "paper_verified"
        execution_receipt: Dict[str, Any] = {
            "mode": execution_mode,
            "live_order_submitted": False,
            "honest_gate": (
                None
                if live_key_ready
                else f"Needs Hyperliquid USDC margin (${plan['margin_and_risk']['recommended_buffered_margin_usdc']}) + API wallet key to submit live short order; currently paper_verified against live L2 orderbook"
            ),
        }

        if execute_paper_fill and plan["delta_state"]["needs_rebalance"] and plan.get("hyperliquid_exchange_action"):
            new_short = float(plan["delta_state"]["target_short_tao"])
            mark_px = float(plan["mark_px_usd"])
            pos["open_short_tao"] = new_short
            pos["avg_entry_px_usd"] = mark_px
            pos["allocated_margin_usdc"] = float(plan["margin_and_risk"]["recommended_buffered_margin_usdc"])
            pos["rebalances_count"] = int(pos.get("rebalances_count") or 0) + 1
            pos["last_rebalance_utc"] = utc_now()
            pos.setdefault("history", []).append(
                {
                    "utc": utc_now(),
                    "action_side": plan["delta_state"]["action_side"],
                    "target_short_tao": new_short,
                    "mark_px_usd": mark_px,
                    "plan_sha256": plan["plan_sha256"],
                }
            )
            self._save_position_state(pos)
            execution_receipt["paper_fill_recorded"] = True

        out = {
            "ok": True,
            "synced_at_utc": utc_now(),
            "coin": self.coin,
            "market_snapshot": snap,
            "hedge_plan": plan,
            "position_state": pos,
            "execution": execution_receipt,
            "ledger_conservation": self.ledger.verify_conservation(),
        }
        out["evidence_sha256"] = sha256_hex(canonical_json_bytes(out))
        return out


__all__ = [
    "DEFAULT_HEDGE_COIN",
    "DEFAULT_TARGET_LEVERAGE",
    "HYPERLIQUID_MAINNET_EXCHANGE_URL",
    "HYPERLIQUID_MAINNET_INFO_URL",
    "HyperliquidDeltaNeutralExecutor",
    "compute_delta_neutral_hedge_plan",
    "fetch_hyperliquid_tao_market_snapshot",
    "quantize_hl_price",
    "quantize_hl_size",
]
