"""Exact constants from filecoin-project/builtin-actors (actors/reward) and filecoin-project/solstice."""

# Fixed-point denominator in f02 (1.0 == 100%)
DENOM: int = 10**18
PCT: int = 10**16  # 1 percentage point (0.01)

# f02 builtin-actors/actors/reward/src/state.rs hard limits
MAX_STREAMS: int = 8
MAX_RECIPIENTS: int = 64
MAX_PAYABLE_ROWS_PER_STREAM: int = 2 * MAX_RECIPIENTS  # 128
MAX_TOMBSTONE_ROWS: int = 256
MAX_PENDING_WRITES: int = MAX_STREAMS * 3 + 2  # 26
BURN_ACTOR_ID: int = 99  # f099

# Reserved stream IDs
CONSENSUS_ID: int = 1
SERVICE_ID: int = 2
AUTO_STREAM_ID_START: int = 100  # IDs 3..99 remain reserved for future FIP streams

# Mainnet Solstice parameters (filecoin-project/solstice deployments.json, chain 314)
EPOCHS_PER_DAY: int = 2_880
EPOCHS_PER_QUARTER: int = 262_974
POST_PERIOD: int = 8_640            # 3 days
VERIFICATION_WINDOW: int = 20_160   # 7 days
SWA_TIMELOCK_EPOCHS: int = 20_160   # 7 days (HOLD)
ACTIVATION_EPOCH: int = 6_470_280   # Oct 19, 2026
GATE_LAG_EPOCHS: int = POST_PERIOD + VERIFICATION_WINDOW + SWA_TIMELOCK_EPOCHS  # 48,960 (~17 days)

# FIP-0118 consensus (w1) and service (w2) schedule parameters
W1_START: int = 95 * PCT            # 95%
W1_FLOOR: int = 50 * PCT            # 50%
W1_RAMP_QUARTERS: int = 9
W1_RAMP_EPOCHS: int = W1_RAMP_QUARTERS * EPOCHS_PER_QUARTER  # 2,366,766 epochs
# Exact integer slope so w1 reaches W1_FLOOR at activation + 9 quarters
W1_SLOPE: int = -((W1_START - W1_FLOOR) // W1_RAMP_EPOCHS)  # -190_132_864_846

W2_START: int = 5 * PCT             # 5% in Q1
W2_BASE: int = 10 * PCT             # 10% base from Q2 onward
W2_STEP: int = 5 * PCT              # 5% per passed quarterly gate
W2_CAP: int = 50 * PCT              # 50% terminal cap
GATE_STEPS: int = 8                 # (50% - 10%) / 5% = 8 steps
VOL_TARGET_ENTRY: int = 3_500 * DENOM
VOL_TARGET_RATIO: float = 2.7

# Approximate annualized Filecoin block reward issuance (~20M FIL/year for simulation calibration)
ANNUAL_ISSUANCE_FIL: float = 20_000_000.0
EPOCHS_PER_YEAR: int = 1_051_896  # ~4 quarters

# Weir default protocol parameters
DEFAULT_MAX_AUTO_SLOTS: int = 4          # Leaves 2 slots for future FIPs + 2 for w1/w2 = 8 total
DEFAULT_REWEIGHT_EPOCHS: int = 14 * EPOCHS_PER_DAY   # 40,320 epochs (14 days)
DEFAULT_RAMP_EPOCHS: int = 14 * EPOCHS_PER_DAY       # 40,320 epochs smooth linear ramp
DEFAULT_MIN_LOCK_EPOCHS: int = 2 * SWA_TIMELOCK_EPOCHS  # 14 days (strictly > 7d timelock)
DEFAULT_IMMUNITY_EPOCHS: int = EPOCHS_PER_QUARTER    # 90 days (1 quarter)
DEFAULT_MIN_BURN_FIL: float = 500.0
DEFAULT_MAX_BURN_FIL: float = 50_000.0
DEFAULT_BURN_MULT: float = 2.0
DEFAULT_BURN_HALFLIFE_EPOCHS: int = 14 * EPOCHS_PER_DAY
DEFAULT_SLASHABLE_BOND_FIL: float = 1_000.0
DEFAULT_BURN_MULTIPLE_K: float = 0.85    # Strict anti-wash-trading cap (< 1.0)
DEFAULT_BOOTSTRAP_FRACTION: float = 0.40 # Max total bootstrap emission <= 40% of initial reg burn
DEFAULT_DELTA_MAX: int = 25 * (10**15)   # 2.5pp max reweight step per 14-day tick
DEFAULT_STREAM_CAP: int = 10 * PCT       # 10pp max weight for any single auto-stream
DEFAULT_CARVEOUT_WEIGHT: int = 4 * PCT   # Optional Regime B sandbox carve-out (4pp)
