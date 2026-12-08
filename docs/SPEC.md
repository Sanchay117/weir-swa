# Weir Protocol Specification: Automatic New Streams in the Filecoin SWA

**Status:** Pre-Grant Reference Implementation & Draft FIP Specification  
**Target Subsystem:** `filecoin-project/solstice` (`StreamWeightActor.sol`, UUPS upgrade) + `f02` Builtin Reward Actor  
**Network Upgrade Required:** **None** for core Weir SWA v2 (zero changes to `f02`, Lotus, Forest, or Venus). Optional `f02` tombstone-expiry hardening is documented separately in Section 7.

---

## 1. Exact `f02` Invariants & Constraints (From `builtin-actors/actors/reward/src/`)

Any automatic-stream protocol must be strictly admissible under the rules `f02` already enforces on-chain:

| Constraint | Constant / Rule in `f02` | Implication for Weir |
|---|---|---|
| Weight denominator | `DENOM = 1_000_000_000_000_000_000` (`1e18`) | All target weights and ramps use exact `uint64` / `int64` fixed-point math; floor rounding dust burns natively to `f099`. |
| Schedule envelope | `sum(compute_weight(i, e)) <= 1e18` across `[from, t_start, crossings -1/0/+1, +inf]` | Weir checks the full breakpoint union and reserves `w2`'s next `5pp` gate step before queuing any write. |
| Stream cap | `MAX_STREAMS = 8` (ID `0` reserved; `1` = Consensus, `2` = Solstice Service) | Weir caps automatic streams at `K = 4` (IDs `>= 100`, monotonic), leaving IDs `3..99` and `>= 2` active slots free for future FIP streams. |
| Queue timelock | `HOLD = 20_160` epochs (7 days on mainnet) | Mandatory staking lock duration `minLock = 2 * HOLD` (14 days) defeats flash-locking across snapshots. |
| Schedule-wide slots | 1 pending `SetWeightRecords` (cancellable) + 1 pending `StepWeightRecords` (uncancellable) | Weir routes all auto-stream updates ONLY through cancellable `SetWeightRecords`, preserving unilateral single-multisig `cancelPendingWeight` veto and keeping `StepWeightRecords` sacred for `quarterlyGateCheck`. |
| Gate non-interference | `GateParamsLibrary.gateCheck()` reverts `PendingWeightWrite` while `epoch < pendingWeightUntil` | Weir enforces a hard blackout `[quarterEnd - HOLD, gateChecked]` during which `executeAutoReweight()` defers. |
| Tombstone cap | `MAX_TOMBSTONE_ROWS = 256`; each removed explicit stream reserves `max(64, union_len)` rows (`<= 4` tombstones) | Weir registers a single non-reverting `AutoStreamVault` contract (`100%` share) per auto-stream, guaranteeing 1-tx permissionless `Claim` drainage so tombstone rows never jam. |

---

## 2. Two-Regime Budget Model (Solving the Burn-Residual Paradox)

Under FIP-0118 (`StreamWeightActor.sol` line 82):
- Consensus stream `w1` ramps linearly from `95%` at activation (`6,470,280`) to `50%` over 9 quarters (`slope = -190,132,864,846`).
- Service stream `w2` starts at `5%` in Q1, moves to `10%` base, and steps by `+5%` per passed quarterly gate (`next = (steps + 3) * 5%`) up to `50%` (`GATE_STEPS = 8`).
- Because `w2` must always be able to take its next `5%` step without being blocked by automatic streams, the safe headroom is:
  `headroom(t) = max(0, 1 - w1(t) - min(W2_CAP_EFF, max(w2(t), 0.10) + 0.05))`.

**The Burn-Residual Paradox:** If Filecoin succeeds and every quarterly gate passes, `w1 + w2` tracks near `100%` and reaches `50% + 50% = 100%` permanently at Q11. Reserving `5%` for `w2`'s next step leaves **0.0% usable budget in every quarter**.

Weir specifies two governance-selectable budget regimes via a single parameter `carveoutWeight`:
1. **Regime A (`carveoutWeight = 0`, zero FIP-0118 cap change):** Automatic streams draw up to `rho = 80%` of `headroom(t)` (growing from `5%` to `35%` if gates miss, and automatically shrinking back to `0%` when `w2` succeeds). Unused budget burns natively to `f099`.
2. **Regime B (`carveoutWeight = 4%`, Recommended Sandbox Floor):** Governance trims `w2`'s terminal cap from `50%` to `46%` (a single `4pp` experimental sandbox floor), guaranteeing automatic streams retain continuous oxygen even when every Solstice gate passes, while still preserving `>= 20%` surplus burn headroom whenever gates miss.

---

## 3. Opening, Immunity, Pruning & Single-Vault Isolation

1. **Dynamic Registration Burn (`f099`):** Opening an auto-stream burns `C_burn(t)` immediately to `f099`. Each opening doubles `C_burn` (`gamma = 2.0`, capped at `50,000 FIL`); between openings it decays with a 14-day half-life (`40,320` epochs) back to `C_min = 500 FIL`.
2. **Slashable Bond:** Creator deposits `1,000 FIL` held in `WeirSWA`, refunded upon voluntary closure or competitive post-immunity pruning, and slashed to `f099` on governance `emergencySlashStream(id)`.
3. **Single-Vault `f02` Isolation (`AutoStreamVault`):** `openAutoStream(beneficiary)` deploys a minimal non-reverting `AutoStreamVault(id, swa, beneficiary)` whose `receive()` never reverts and registers `shares = [(vault, 1e18)]` with monotonic `id = nextStreamId++` (`>= 100`). Stream creators can plug any pull-payment splitter or treasury behind `beneficiary` without exposing `f02` to 64-recipient or reverting-contract tombstone locks.
4. **Immunity & Pruning:** New streams enjoy `IMMUNITY_EPOCHS = 262,974` (1 quarter / ~90 days). When all `K = 4` auto-slots are full, a challenger paying `C_burn(t) + bond` prunes the lowest-scoring non-immune stream (ordered by `burnEma`, then `eligibleLocked`, then `openedEpoch`). If all 4 slots are inside immunity, `openAutoStream` reverts `AllSlotsImmune`.

---

## 4. Burn-Anchored Floored Lock-Flow (BA-FLF) Weight Signal

At each 14-day reweight cadence (`40,320` epochs, outside the gate blackout window):

1. **Duration-Gated Lock Flow:** Lockers commit FIL via `lockForStream(id, duration)` with `duration >= 2 * HOLD` (14 days minimum). Duration multiplier `m(d) = min(2.0, d / minLock)` rewards longer commitments without unbounded governance capture.
2. **Zero-Floored EMA + Stock Retention:**
   - `flooredFlowEma_i = max(0, 0.25 * netFlow_i + 0.75 * flooredFlowEma_i)` (eliminates Bittensor Spec 440 negative-EMA death spirals).
   - `lockScore_i = flooredFlowEma_i + 0.15 * eligibleLocked_i` (prevents mature stable streams from dropping to zero when net inflows plateau).
   - Provisional demand share: `w_lock_i = budget * lockScore_i / (sum(lockScore) + S_sink)`, where `S_sink = 25,000 FIL` prevents trivial dust locks from capturing the entire budget.
3. **Burn-Anchored Anti-Wash-Trading Cap:**
   - Verified burns (`burnForStream(id)` sent to `f099`) update `burnEma_i = 0.35 * periodBurn_i + 0.65 * burnEma_i`.
   - During immunity ONLY (`age < 6` periods), a decaying bootstrap allowance is bounded so total cumulative bootstrap across all 90 days never exceeds `40%` of `initBurn_i`.
   - Hard ceiling: `w_burnCap_i = (0.85 * burnEma_i + periodBootstrap_i) / M_period`.
   - Because `k = 0.85 < 1.0` and `bootstrap <= 0.40 * initBurn`, both wash-burning and Sybil bootstrap farming are strictly negative-EV.
4. **Caps, Rate Limit, Integer Floor Scaling & Native Ramps:**
   - `w_raw_i = min(w_lock_i, w_burnCap_i, w_max)` where `w_max = min(10%, budget / 2)` for `>= 2` streams.
   - `w_clamped_i = clamp(w_raw_i, w_curr_i - 2.5%, w_curr_i + 2.5%)`.
   - If `sum(w_clamped) > budget`, scale proportionally via integer floor `w_target_i = floor(w_clamped_i * budget / sum(w_clamped))`.
   - Emit native `f02` linear `WeightRecord` ramps from `w_curr_i` to `w_target_i` over `14` days starting at `block.number + HOLD`, queued via cancellable `SetWeightRecords`.

---

## 5. Safety Rails & Governance Override

- **Unilateral Emergency Veto:** Because all automatic reweights use `SetWeightRecords` (never `StepWeightRecords`), **either** SWA multisig (`owner1` or `owner2`) can unilaterally call `cancelPendingWeight()` during the 7-day `HOLD` window to halt any suspicious reweight.
- **Emergency Slash & Remove:** Governance can immediately prune an abusive stream and slash its `1,000 FIL` bond to `f099`.
- **ERC-7201 Storage Isolation:** All Weir state resides under dedicated ERC-7201 namespace `keccak256(abi.encode(uint256(keccak256("filecoin.solstice.weir.storage")) - 1)) & ~bytes32(uint256(0xff))`, leaving `StreamWeightActor` and `UnanimousProxied` storage layouts untouched.

---

## 6. Migration & Coexistence With FIP-Approved Streams

- Existing streams `id = 1` (Consensus) and `id = 2` (Solstice SRA) continue untouched.
- Future FIP-approved streams receive IDs `3..99` and sit outside `WeirSWA.autoStreams`; their weights are automatically subtracted from `headroom(t)` before computing `availableAutoBudget()`.
- An automatic stream that proves sustained product-market fit can graduate into a permanent FIP-approved stream (or Kernel/Revenue Development track) by passing a FIP that registers a dedicated ID `< 100` and cleanly closes the automatic slot with full bond refund.

---

## 7. Optional `f02` Hardening Changes (Cleanly Separated From SWA v2)

Core Weir requires **zero** `f02` changes. For defense-in-depth in a future network upgrade, we recommend two small optional improvements to `builtin-actors/actors/reward`:
1. **Stale Tombstone Sweep (`SweepTombstone`):** Allow permissionless sweeping of unclaimed tombstone rows older than 1 year (`1,051,896` epochs) to `f099`, removing any possibility of permanent `MAX_TOMBSTONE_ROWS` exhaustion across future non-Weir streams.
2. **Exact-Row Tombstone Reservation:** Reserve `max(1, payable.len())` rows rather than `max(64, union_len)` once a stream's period is folded, lifting effective concurrent tombstones for single-vault streams from `4` to `256`.
