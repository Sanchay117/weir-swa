# Weir Formal Threat Model & Empirical Attack Analysis

Every quantitative result below is generated deterministically by `python3 -m weir.cli --out results` (enforced by exact integer `F02Ledger` schedule checks) and independently verified on-chain in Solidity via `forge test --offline -vv` (7 unit/attack drills + 5 stateful invariants across 64 runs / 2,048 randomized calls, 0 reverts).

---

## 1. Empirical Comparison Matrix (All 5 Signal Families x 6 Scenarios)

| Scenario | dTAO Price-EMA | Taoflow Net-Flow | veFIL Gauge | Pure Fee-Burn | **Weir BA-FLF (Ours)** |
|---|---|---|---|---|---|
| **1. Wash-Trading / Fee Recycling** | FAIL (`+1666%` ROI) | FAIL (`+1675%` ROI) | FAIL (`+1675%` ROI) | PASS (`-45%` ROI) | **PASS (`-45%` ROI)** |
| **2. Neg-EMA Griefing (Taoflow Bug)** | PASS (`0/7` dead) | FAIL (`6/7` dead) | PASS (`0/7` dead) | PASS (`0/7` dead) | **PASS (`0/7` dead)** |
| **3. Flash-Lock Across 7d Timelock** | FAIL (`+1950%` ROI) | FAIL (`+1903%` ROI) | FAIL (`+1903%` ROI) | PASS (`-100%` ROI) | **PASS (`-100%` ROI, 6/6 reverted)** |
| **4. Sybil 4-Slot Squatting** | FAIL (`+872%` ROI) | FAIL (`+872%` ROI) | FAIL (`+872%` ROI) | PASS (`-100%` ROI) | **PASS (`-70%` ROI, `7,500 FIL` burned)** |
| **5. 75% Cartel Staking & Bribery** | FAIL (`+124%` ROI) | FAIL (`+113%` ROI) | FAIL (`+113%` ROI) | PASS (`-83%` ROI) | **PASS (`-82%` ROI)** |
| **6. Honest Cold-Start Survival** | FAIL (unbounded 0-fee farm) | FAIL (unbounded 0-fee farm) | FAIL (unbounded 0-fee farm) | FAIL (`2/6` zero periods) | **PASS (`0/6` zero, bounded bootstrap)** |
| **Total Defenses Passed** | **1 / 6** | **0 / 6** | **1 / 6** | **5 / 6** | **6 / 6** |

---

## 2. Sharp Parameter Phase Transitions (`results/parameter_sweep.csv`)

Sweeping `(k_burn_multiple, bootstrap_fraction)` across 24 combinations inside an unconstrained budget confirms two exact mathematical stability boundaries:

1. **Wash-Trading Boundary (`k = 1.0`):**
   - `k = 0.60`: wash ROI = **`-43.0%`** (safe)
   - `k = 0.75`: wash ROI = **`-29.5%`** (safe)
   - **`k = 0.85` (Weir default):** wash ROI = **`-20.8%`** (safe, with 15pp safety margin against fee-rebate side-channels)
   - `k = 0.95`: wash ROI = **`-12.1%`** (safe, narrow margin)
   - `k = 1.15`: wash ROI = **`+5.2%`** (**exploitable**)
   - `k = 1.40`: wash ROI = **`+25.9%`** (**exploitable**)
2. **Sybil Bootstrap Boundary (`bootstrap_fraction = 1.0`):**
   - `bootstrap = 0.00`: Sybil ROI = **`-100.0%`** (safe, but starves cold-start streams)
   - `bootstrap = 0.25`: Sybil ROI = **`-76.85%`** (safe)
   - **`bootstrap = 0.40` (Weir default):** Sybil ROI = **`-62.96%`** (safe + eliminates P1-P2 honest cold-start starvation)
   - `bootstrap = 1.50`: Sybil ROI = **`+38.89%`** (**exploitable**)

---

## 3. Protocol-Level `f02` & SWA Attack Vectors (Verified in Unit & Invariant Tests)

### Vector A: 64-Recipient Reverting-Contract Tombstone-Locking DoS
- **Vulnerability in Naive SWA Designs:** `f02` caps `MAX_TOMBSTONE_ROWS = 256` and reserves `max(64, union_len)` rows per removed explicit stream with unpaid accruals. If a malicious automatic stream registers even 1 reverting EVM contract as a recipient, accrues `> 0` attoFIL, and gets pruned, permissionless `Claim()` reverts on `Send` and locks `64` tombstone rows permanently. Repeating 4 times locks `256 / 256` rows and permanently blocks `RemoveStream` across the entire `f02` actor.
- **Verified Reproduction:** Proven in both `tests/test_f02_model.py::test_64_recipient_tombstone_dos_attack_reproduced` and `contracts/test/WeirSWA.t.sol::test_hostileRevertingRecipientLocksTombstoneWithoutVault`.
- **Weir Mitigation:** Every automatic stream registers a fresh, non-reverting `AutoStreamVault` contract as its sole `f02` recipient (`100%` share) with monotonic `StreamId >= 100`. Proven in `test_autoStreamVaultDrainsTombstoneInOneTxAndPrunesAfterImmunity` (`tombstoneRowsUsed` resets cleanly to `0` in 1 permissionless `claim()` tx).

### Vector B: Volume-Gate Interference & Failed-Quarter `StepWeightRecords` Trap
- **Vulnerability in Naive SWA Designs:** `StreamWeightActor.quarterlyGateCheck()` calls `GateParamsLibrary.gateCheck()`, which reverts `PendingWeightWrite` whenever `currentEpoch < pendingWeightUntil`. Meanwhile, `quarterlyGateCheck()` only calls `stepWeightRecords()` when `passed == true` (a failed quarter emits no `StepWeightRecords` batch, and `StepWeightRecords` is uncancellable in `f02`).
- **Weir Mitigation:**
  1. Automatic reweights never touch `StepWeightRecords` (always routed through cancellable `SetWeightRecords`, preserving unilateral single-multisig `cancelPendingWeight()` veto during the 7-day `HOLD`).
  2. `WeirSWA.executeAutoReweight()` enforces a hard `[quarterEnd - HOLD, gateChecked]` blackout window (`GateBlackoutActive`), and `availableAutoBudget()` reserves `w2`'s next `5pp` gate step.
  3. Proven across **2,048 randomized Foundry invariant calls** (`invariant_gateNeverBlockedByAutoReweight`: `gateChecksBlocked == 0`, `invariant_sumWeightsNeverExceedsDenomAtAnyBreakpoint`: 100% pass).

### Vector C: Writer-Contract & Timelock Front-Running Griefing
- **Mitigation:** `WeirSWA` itself holds the `writer` role for automatic streams in `f02` (so an untrusted creator cannot call `SetShares` with 64 sybil addresses or swap to a reverting sink); `minLock = 2 * HOLD` (14 days) blocks snapshot front-running; and `deltaMax = 2.5pp` + 14-day linear ramps cap maximum single-cycle emission shifts while giving SWA Governance 7 full days to veto any anomaly.
