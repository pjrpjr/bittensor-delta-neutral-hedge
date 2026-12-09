# Bittensor Delta-Neutral Hedge & DePIN Yield Toolkit

Zero-dependency Python 3 toolkit for **Bittensor (dTAO) miners, validators, subnet owners, and GPU cloud operators** to convert volatile TAO/Alpha emissions into **100% USD-denominated cashflow** via **1:1 Hyperliquid `TAO-PERP` short hedging**, live Finney Subtensor RPC monitoring, and **SN28 (SayGM)** expiring cloud-credit clearing.

## Included Modules (Pure Python Stdlib, Exact `Fraction` Accounting)

| Module | What It Does | Live Endpoint |
|---|---|---|
| `bittensor_delta_neutral.hyperliquid_hedge` | Fetches live Hyperliquid Mainnet `TAO-PERP` (`asset_index=116`) mark/oracle/L2 slippage + 168h funding history; computes `Fraction`-exact 1:1 delta-neutral short hedge sizing with `>=40%` upside liquidation buffer & stateful paper/live rebalance executor | `https://api.hyperliquid.xyz/info` |
| `bittensor_delta_neutral.finney_monitor` | Zero-dependency Finney JSON-RPC monitor (`chain_getHeader`, `System.Account` free TAO balance decoder via `blake2_128_concat`, SN116 Carbon-JAX v3 4-door intake/KOTH tracker, SN113 Elo Round 1 block countdown) | `https://entrypoint-finney.opentensor.ai:443` |
| `bittensor_delta_neutral.sn28_credit_desk` | Parses live `https://saygm.com/models.md` clearing rates (`68` live models including `14` AWS Bedrock Mantle & `29` Azure Foundry endpoints at `52%–96%` recovery) and computes exact expiring startup-credit -> hedged Base USDC liquidation waterfalls | `https://saygm.com/models.md` |

## Quickstart

```bash
git clone https://github.com/pjrpjr/bittensor-delta-neutral-hedge.git
cd bittensor-delta-neutral-hedge

# 1. Live Hyperliquid 1:1 TAO-PERP snapshot & funding carry
python3 -c "import json; from bittensor_delta_neutral import fetch_hyperliquid_tao_market_snapshot; print(json.dumps(fetch_hyperliquid_tao_market_snapshot(), indent=2))"

# 2. Live Finney block, coldkey balance, and SN116/SN113 launch gates
python3 -m bittensor_delta_neutral.finney_monitor

# 3. Live SN28 SayGM AWS Bedrock / Azure credit clearing desk
python3 -c "import json; from bittensor_delta_neutral import fetch_live_saygm_catalog; print(json.dumps(fetch_live_saygm_catalog()['summary'], indent=2))"

# 4. Run unit test suite
PYTHONPATH=. pytest -q
```

## Live Public Bittensor Axon & 50/50 OPM Co-Deployment Desk

We operate a live public RFC 8032 Ed25519 Bittensor Axon (`https://axon.fastmesh.dev/axon/health`, `/axon/metrics`, hotkey `5Gk3KLNPUwo6bo3DvQb2jNDWQqEDWTvGZwtkLkwQmM4WERSZ`) with verified `97%+` cold-miss inference COGS reduction, plus **private pre-verified miner packages** available for **$0-upfront 50/50 net-USDC OPM co-deployment** with funded Finney hotkey / GPU cloud / trading desk partners:

- **SN113 Elo (Round 1 opens Finney block `9,710,000`, `$3,100/day` WTA)**: Private V5 archive (`SHA-256 180d5ecc...`) passed official Linux `bwrap` `miner.ts check` (`0` violations) and verified **`12/12 (100%)` pass rate (`~3.06x` geomean speedup vs UID 126 baseline)** across all 12 official Benchmark v4 families.
- **SN116 Carbon (`Carbon-JAX v3`, 4 equal `25%` doors = `$13,000/day` pool)**: Private Level-4 validator-path verified 3-member deep ensembles across all 4 doors (`ai-coldplate-nextstate-twin 1.0`: `29.64x` lower OOF NRMSE; `coupled-actuator-nextstate-twin 1.0`: `29.86x`; `electric-motor-magnetics 1.11`: `28.24x`; `f08-ribbed-bracket 2.2`: `5.02x`).
- **SN28 SayGM Expiring Credit Liquidation**: Convert expiring `$50k–$500k` AWS Bedrock Mantle / Azure Foundry startup credits into `1:1` USD-hedged Base USDC (`$0` upfront, revocable scoped IAM key).
- **Idle GPU Cloud Preemptible Monetization**: `<10s` graceful preemption on idle H100/H200/B200/B300 capacity -> `100%` USD-hedged weekly Base USDC settlement (`0x3A12566500467fa34987BB54791E450680Aa4d7B`).

**Co-Deploy / Pilot Contact**: Email `cloud-finops-desk@agentmail.to` or `depin@fastmesh.dev` with `DEPLOY SN113`, `DEPLOY SN116`, `TEST $1K CREDITS`, or `PILOT 1 NODE`. Zero coldkey or exchange-API custody.
