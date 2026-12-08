# Bittensor dTAO & Taoflow vs. Filecoin `f02` / SWA: What Transfers and What Breaks

RFP 5 asks for a direct comparison with Bittensor's dTAO (Feb 2025) and Taoflow (Nov 2025) experience. Crucially, Bittensor's production history **after** November 2025 (culminating in runtime Spec 440) provides concrete empirical failure modes that Filecoin must not copy blindly.

---

## 1. Bittensor's Three Production Eras

| Era | Emission Weight Signal | What Worked | What Failed in Production |
|---|---|---|---|
| **dTAO v1 (Feb 2025)** | Exponential Moving Average of subnet alpha-token AMM price (`SubnetMovingPrice`) | Permissionless subnet creation via dynamic registration burn + immunity + lowest-score pruning | Low-liquidity AMM price manipulation, circular buy pressure on shallow pools, and price-pumping without real external user demand |
| **Taoflow (Nov 2025)** | Unfloored EMA of net TAO staking flows (`inflow - outflow`, ~30-day half-life) | Stopped pure thin-pool price pumps without net capital inflows | **Negative-EMA Death Spirals:** sustained outflows or concentrated liquidity asymmetry pushed internal EMAs deeply negative, locking subnets at `0%` emissions with no organic recovery path; vulnerable to whale inflow/outflow griefing |
| **Post-Taoflow (Spec 440, 2026)** | Reverted away from pure unfloored net-flow toward gated/non-linear demand curves (Hill-function emission gates) | Eliminated permanent negative-EMA lockouts | Highlighted that pure capital flow without real fee-burn anchoring still leaves room for reflexive staking/bribe loops |

---

## 2. Structural Mapping: Bittensor `subtensor` vs. Filecoin `f02` + SWA

| Dimension | Bittensor `subtensor` | Filecoin `f02` + SWA | Weir Adaptation |
|---|---|---|---|
| **Max active slots** | Up to **160** subnets | Hard cap **`MAX_STREAMS = 8`** (only **6** non-core slots; Weir caps auto-slots at **`K = 4`**) | Tighter slot discipline: higher base burn (`500 FIL`), slashable `1,000 FIL` bond, 90-day immunity, and 2 reserved slots kept permanently free for FIP streams |
| **Execution latency** | Continuous per-block / tempo updates | Mandatory **7-day (`20,160` epoch) SWA timelock**, 1 pending `SetWeightRecords` slot | Reweight every 14 days via native `f02` linear ramps; enforce `minLock = 2 * HOLD` (14 days) so flash-lockers cannot exit during the 7-day hold |
| **Registration cost destination** | Deposited as initial TAO liquidity reserve inside the new subnet's AMM pool | No native subnet AMM in `f02`; native burn sink is **`f099`** | Dynamic burn goes directly to **`f099`** (deflationary supply sink), paired with a bounded decaying bootstrap (`<= 40%` of reg burn) during immunity so Sybils lose `>= 60%` |
| **Deregistration / cleanup** | Instant pool liquidation returning TAO to alpha holders | `RemoveStream` creates a **`Tombstone`** reserving `>= 64` of `256` max rows until drained via `Claim` | Mandatory single non-reverting **`AutoStreamVault`** per stream + monotonic `StreamId >= 100` -> 1-tx permissionless tombstone drain |
| **Emission budget** | Fixed block emission (halved to 0.5 TAO/block in Dec 2025) split 100% across subnets | FIP-0118 splits `w1` (Consensus `95% -> 50%`) + `w2` (Service `5% -> 50%`) + burn remainder | Two-Regime Budget: Regime A draws from safe burn residual above `w2 + 5pp`; Regime B adds a `4pp` governance sandbox carve-out so automatic streams do not starve to `0%` when all gates pass |
| **Emergency brake** | Runtime upgrades / subnet governance | Dual SWA multisig (`owner1`, `owner2`); either can call `cancelPendingWeight` on `SetWeightRecords` | All automatic reweights use cancellable `SetWeightRecords` (never uncancellable `StepWeightRecords`), preserving unilateral 7-day veto |

---

## 3. Empirical Reproduction of Bittensor's Taoflow Failure in Our Simulator

In **Attack 2 (`2_negative_ema_griefing`)** of `weir/sim.py`:
- Two honest streams (`H1`, `H2`) each hold `100,000 FIL` of honest locked capital and burn `10,000 FIL/period` in real protocol fees.
- A hostile whale deposits `300,000 FIL` into `H1` in Period 1 and abruptly withdraws all `300,000 FIL` in Period 3.
- **Result under Bittensor-style unfloored `taoflow_net_flow`:** `H1`'s internal EMA plunges deeply negative and **`H1` receives `0 FIL` for 6 out of 7 post-dump periods (~12 weeks of starvation!)** despite still holding `100k` honest locked FIL and paying `10k/period` in real fees.
- **Result under `Weir BA-FLF`:** Zero-floored EMA (`max(0, ...)`) + `15%` stock-retention anchor (`0.15 * eligibleLocked`) prevents the internal state from ever going negative -> **`H1` suffers `0/7` dead periods** and continues receiving uninterrupted emissions proportional to its real usage and honest supporters.
