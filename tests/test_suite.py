from bittensor_delta_neutral.hyperliquid_hedge import (
    HyperliquidDeltaNeutralExecutor,
    compute_delta_neutral_hedge_plan,
)
from bittensor_delta_neutral.sn28_credit_desk import (
    compute_credit_liquidation_waterfall,
    parse_saygm_models_markdown,
)
from bittensor_delta_neutral.finney_monitor import (
    decode_system_account_free_rao,
    ss58_to_pubkey_bytes,
    system_account_storage_key,
)


def _sample_hl():
    return {
        "ok": True,
        "coin": "TAO",
        "asset_index": 116,
        "sz_decimals": 3,
        "max_leverage": 5,
        "mark_px_usd": 149.5,
        "best_bid_usd": 149.48,
        "best_ask_usd": 149.50,
        "spread_bps": 1.34,
        "funding": {
            "current_short_carry_apr_pct": 10.95,
            "realized_short_carry_apr_pct": -3.98,
            "realized_short_positive_hours_pct": 57.74,
        },
        "l2_book_summary": {
            "simulated_short_fills": {
                "short_5_tao": {"slippage_bps": 0.42},
                "short_50_tao": {"slippage_bps": 3.24},
            }
        },
    }


def test_delta_neutral_hedge_plan_and_executor(tmp_path):
    plan = compute_delta_neutral_hedge_plan(
        market_snapshot=_sample_hl(),
        spot_or_accrued_tao=25.0,
        expected_daily_emission_tao=12.5,
        current_short_tao=0.0,
        target_leverage=2.0,
    )
    assert plan["ok"] is True
    assert float(plan["delta_state"]["post_trade_net_delta_tao"]) == 0.0
    assert plan["delta_state"]["action_side"] == "SELL_OPEN_SHORT"
    assert float(plan["margin_and_risk"]["upside_liquidation_buffer_pct"]) >= 35.0

    ex = HyperliquidDeltaNeutralExecutor(state_dir=tmp_path)
    sync1 = ex.sync_and_plan(
        spot_or_accrued_tao=3.0,
        expected_daily_emission_tao=1.0,
        hedge_horizon_days=7,
        market_snapshot=_sample_hl(),
        execute_paper_fill=True,
    )
    assert sync1["ok"] is True
    assert sync1["position_state"]["open_short_tao"] == 10.0
    assert sync1["ledger_conservation"]["ok"] is True


def test_finney_ss58_storage_key_and_balance_decoder():
    pub = ss58_to_pubkey_bytes("5DE7jNKW4dLzs931dmJdmTdE4XSM6GdvD2G8WDbYWBo62uJy")
    assert len(pub) == 32
    skey = system_account_storage_key("5DE7jNKW4dLzs931dmJdmTdE4XSM6GdvD2G8WDbYWBo62uJy")
    assert skey.startswith("0x26aa394eea5630e07c48ae0c9558cef7b99d880ec681799c0cf30e8886371da9")
    payload = b"\x00" * 16 + (1_500_000_000).to_bytes(16, "little") + b"\x00" * 48
    assert decode_system_account_free_rao("0x" + payload.hex()) == 1_500_000_000


def test_sn28_saygm_parser_and_waterfall():
    md = """
| Model | ID | Lab | Input $/M | Output $/M | List input $/M | List output $/M | Below list | API surface |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [Claude Sonnet 4.6](https://saygm.com/models/claude-sonnet-4-6) | `claude-sonnet-4-6` | Anthropic | $1.55 | $7.73 | $3.00 | $15.00 | 48.5% offered | `/v1/messages` |
"""
    rows = parse_saygm_models_markdown(md)
    assert len(rows) == 1
    assert "aws_bedrock_mantle" in rows[0]["cloud_credit_rails"]
    wf = compute_credit_liquidation_waterfall(
        expiring_cloud_credits_usd=100_000.0,
        clearing_recovery_ratio=0.515,
        tao_price_usd=150.0,
        hl_short_funding_apr_pct=10.95,
    )
    assert wf["ok"] is True
    assert wf["conservation_exact_zero"] is True
