"""Weir SWA state machine integrating directly with the exact F02Ledger.

Enforces every hard invariant in code before any f02 call:
1. Monotonic non-reusable StreamIds starting at 100 (IDs 3..99 reserved for FIPs).
2. Single non-reverting AutoStreamVault recipient per automatic stream (100% share) ->
   1-tx permissionless Claim clears tombstones; 64-recipient tombstone DoS impossible.
3. Dynamic registration burn (exponential bump + half-life decay) + slashable bond + immunity + pruning.
4. Quarterly gate blackout window ([quarter_end - HOLD, gate_checked]) + 5pp w2 headroom reservation ->
   SetWeightRecords can NEVER block quarterlyGateCheck() or StepWeightRecords.
5. All automatic weight changes go via cancellable SetWeightRecords (NEVER StepWeightRecords),
   preserving unilateral single-multisig cancelPendingWeight veto during the 7-day HOLD.
6. Clamped linear WeightRecord ramps verified against the exact f02 breakpoint checker.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .budget import consensus_record, reserved_w2_next_step, service_weight_for_steps
from .constants import (
    ACTIVATION_EPOCH,
    ANNUAL_ISSUANCE_FIL,
    AUTO_STREAM_ID_START,
    CONSENSUS_ID,
    DEFAULT_BURN_HALFLIFE_EPOCHS,
    DEFAULT_BURN_MULT,
    DEFAULT_CARVEOUT_WEIGHT,
    DEFAULT_IMMUNITY_EPOCHS,
    DEFAULT_MAX_AUTO_SLOTS,
    DEFAULT_MAX_BURN_FIL,
    DEFAULT_MIN_BURN_FIL,
    DEFAULT_MIN_LOCK_EPOCHS,
    DEFAULT_RAMP_EPOCHS,
    DEFAULT_REWEIGHT_EPOCHS,
    DEFAULT_SLASHABLE_BOND_FIL,
    DENOM,
    EPOCHS_PER_QUARTER,
    EPOCHS_PER_YEAR,
    GATE_STEPS,
    SERVICE_ID,
    SWA_TIMELOCK_EPOCHS,
    W2_STEP,
)
from .f02_model import F02Error, F02Ledger, PendingOp, WeightRecord, check_schedule_envelope
from .signals import SignalParams, StreamSignalState, step_signal_weights


class WeirError(Exception):
    """Raised when a Weir protocol guard rejects an unsafe or invalid action."""


@dataclass
class LockPosition:
    locker: str
    stream_id: int
    amount_fil: float
    lock_epoch: int
    unlock_epoch: int

    @property
    def duration(self) -> int:
        return self.unlock_epoch - self.lock_epoch


@dataclass
class AutoStreamMeta:
    stream_id: int
    creator: str
    vault_addr: str
    opened_epoch: int
    activation_epoch: int
    init_burn_fil: float
    bond_fil: float
    signal: StreamSignalState
    active: bool = True
    slashed: bool = False


class WeirSWA:
    """Reference Python implementation of WeirSWA sitting directly on top of F02Ledger."""

    def __init__(
        self,
        ledger: Optional[F02Ledger] = None,
        activation_epoch: int = ACTIVATION_EPOCH,
        max_auto_slots: int = DEFAULT_MAX_AUTO_SLOTS,
        budget_regime: str = "regime_a",  # "regime_a" (pure residual) or "regime_b" (4pp carve-out)
        rho: float = 0.80,
        carveout: int = DEFAULT_CARVEOUT_WEIGHT,
        signal_name: str = "weir_ba_flf",
        signal_params: Optional[SignalParams] = None,
        min_burn_fil: float = DEFAULT_MIN_BURN_FIL,
        max_burn_fil: float = DEFAULT_MAX_BURN_FIL,
        burn_mult: float = DEFAULT_BURN_MULT,
        burn_halflife_epochs: int = DEFAULT_BURN_HALFLIFE_EPOCHS,
        bond_fil: float = DEFAULT_SLASHABLE_BOND_FIL,
        min_lock_epochs: int = DEFAULT_MIN_LOCK_EPOCHS,
        immunity_epochs: int = DEFAULT_IMMUNITY_EPOCHS,
        ramp_epochs: int = DEFAULT_RAMP_EPOCHS,
    ):
        self.ledger = ledger or F02Ledger(swa_timelock_epochs=SWA_TIMELOCK_EPOCHS)
        self.activation_epoch = activation_epoch
        self.max_auto_slots = max_auto_slots
        self.budget_regime = budget_regime
        self.rho = rho
        self.carveout = carveout if budget_regime == "regime_b" else 0
        self.signal_name = signal_name
        self.signal_params = signal_params or SignalParams()

        self.min_burn_fil = min_burn_fil
        self.max_burn_fil = max_burn_fil
        self.burn_mult = burn_mult
        self.burn_halflife_epochs = burn_halflife_epochs
        self.bond_fil = bond_fil
        self.min_lock_epochs = min_lock_epochs
        self.immunity_epochs = immunity_epochs
        self.ramp_epochs = ramp_epochs

        # Dynamic burn state
        self.last_reg_burn_fil: float = min_burn_fil
        self.last_reg_epoch: int = activation_epoch - 10 * burn_halflife_epochs

        # Gate state mirroring StreamWeightActor.sol
        self.gate_steps: int = 0
        self.last_checked_quarter: int = 0
        self.pending_weight_until: int = 0

        # Auto-stream registry
        self.next_stream_id: int = AUTO_STREAM_ID_START
        self.auto_streams: Dict[int, AutoStreamMeta] = {}
        self.locks: List[LockPosition] = []
        self.total_reg_burned_fil: float = 0.0
        self.total_slashed_bond_fil: float = 0.0

        # Initialize FIP-0118 genesis streams (id=1 Consensus, id=2 Service) if ledger empty
        if CONSENSUS_ID not in self.ledger.streams:
            w1 = consensus_record(activation_epoch)
            w2 = WeightRecord(
                v_start=service_weight_for_steps(0, 1, carveout=self.carveout),
                slope=0,
                t_start=activation_epoch,
                floor=service_weight_for_steps(0, 1, carveout=self.carveout),
                cap=service_weight_for_steps(0, 1, carveout=self.carveout),
            )
            self.ledger.init_genesis_stream(CONSENSUS_ID, w1, epoch=activation_epoch)
            self.ledger.init_genesis_stream(
                SERVICE_ID,
                w2,
                writer="sra_contract",
                raw_shares=[("sra_vault", DENOM)],
                epoch=activation_epoch,
            )

    # --- Dynamic registration burn ---

    def current_registration_burn(self, epoch: int) -> float:
        """Exponential jump on opening, smooth half-life decay back to min_burn_fil."""
        elapsed = max(0, epoch - self.last_reg_epoch)
        decayed = self.last_reg_burn_fil * (0.5 ** (elapsed / float(self.burn_halflife_epochs)))
        return max(self.min_burn_fil, min(self.max_burn_fil, decayed))

    # --- Gate blackout & budget calculations ---

    def current_quarter(self, epoch: int) -> int:
        if epoch < self.activation_epoch:
            return 1
        return ((epoch - self.activation_epoch) // EPOCHS_PER_QUARTER) + 1

    def in_gate_blackout(self, epoch: int) -> bool:
        """True if queuing SetWeightRecords now could block an imminent quarterlyGateCheck."""
        q = self.current_quarter(epoch)
        if self.gate_steps >= GATE_STEPS:
            return False
        # Unchecked finished quarter exists -> gate check can fire any epoch now
        if q - 1 > self.last_checked_quarter:
            return True
        # Within HOLD epochs of the end of the current quarter -> queuing now would overlap quarter close
        next_q_start = self.activation_epoch + q * EPOCHS_PER_QUARTER
        return epoch >= next_q_start - SWA_TIMELOCK_EPOCHS

    def available_auto_budget(self, epoch: int) -> int:
        """Exact safe automatic-stream weight budget at `epoch` (always reserves next w2 step)."""
        self.ledger.apply_due(epoch)
        # Conservative w1 across [epoch, epoch + HOLD + ramp] is w1 at epoch (since w1 slope <= 0)
        w1_now = self.ledger.streams[CONSENSUS_ID].record.evaluate(epoch)
        w2_now = self.ledger.streams[SERVICE_ID].record.evaluate(epoch)
        w2_reserved = reserved_w2_next_step(w2_now, self.gate_steps, carveout=self.carveout)
        headroom = max(0, DENOM - w1_now - w2_reserved)
        budget = int(headroom * self.rho)
        if self.budget_regime == "regime_b" and self.carveout > 0:
            max_safe = max(0, DENOM - w1_now - w2_reserved)
            budget = max(budget, min(self.carveout, max_safe))
        return budget

    # --- Permissionless stream opening & pruning ---

    def active_auto_streams(self) -> List[AutoStreamMeta]:
        return [m for m in self.auto_streams.values() if m.active]

    def _find_prunable_stream(self, epoch: int) -> Optional[AutoStreamMeta]:
        candidates = [
            m
            for m in self.active_auto_streams()
            if (epoch - m.activation_epoch) >= self.immunity_epochs
        ]
        if not candidates:
            return None
        # Lowest trailing score (burn EMA + floored lock score) gets pruned first
        return min(
            candidates,
            key=lambda m: (
                m.signal.burn_ema,
                m.signal.floored_flow_ema + m.signal.eligible_locked_fil,
                m.opened_epoch,
            ),
        )

    def open_stream(
        self,
        creator: str,
        epoch: int,
        burn_paid_fil: float,
        bond_paid_fil: float,
    ) -> int:
        """Permissionlessly open a new automatic stream with dynamic burn + bond + single-vault isolation."""
        self.ledger.apply_due(epoch)
        req_burn = self.current_registration_burn(epoch)
        if burn_paid_fil + 1e-9 < req_burn:
            raise WeirError(f"Insufficient burn: paid {burn_paid_fil:.2f}, need {req_burn:.2f} FIL")
        if bond_paid_fil + 1e-9 < self.bond_fil:
            raise WeirError(f"Insufficient bond: paid {bond_paid_fil:.2f}, need {self.bond_fil:.2f} FIL")

        active = self.active_auto_streams()
        if len(active) >= self.max_auto_slots:
            victim = self._find_prunable_stream(epoch)
            if victim is None:
                raise WeirError("All auto-stream slots are full and inside immunity period")
            self.prune_stream(victim.stream_id, epoch, slash=False)

        sid = self.next_stream_id
        self.next_stream_id += 1
        vault_addr = f"auto_vault_{sid}"  # Deterministic non-reverting sink contract
        act_epoch = epoch + SWA_TIMELOCK_EPOCHS

        # New streams always enter at weight 0 (guaranteed never to violate sum <= 1 on registration!)
        zero_rec = WeightRecord(v_start=0, slope=0, t_start=act_epoch, floor=0, cap=0)
        self.ledger.queue_register_stream(
            stream_id=sid,
            record=zero_rec,
            activation_epoch=act_epoch,
            current_epoch=epoch,
            writer=f"swa_weir",
            raw_shares=[(vault_addr, DENOM)],  # Single non-reverting recipient -> 1-row tombstone max!
        )

        # Update dynamic burn curve
        self.last_reg_burn_fil = min(self.max_burn_fil, req_burn * self.burn_mult)
        self.last_reg_epoch = epoch
        self.total_reg_burned_fil += burn_paid_fil

        meta = AutoStreamMeta(
            stream_id=sid,
            creator=creator,
            vault_addr=vault_addr,
            opened_epoch=epoch,
            activation_epoch=act_epoch,
            init_burn_fil=burn_paid_fil,
            bond_fil=bond_paid_fil,
            signal=StreamSignalState(
                stream_id=sid,
                init_reg_burn_fil=burn_paid_fil,
                immunity_periods=max(1, self.immunity_epochs // DEFAULT_REWEIGHT_EPOCHS),
            ),
        )
        self.auto_streams[sid] = meta
        return sid

    def prune_stream(self, stream_id: int, epoch: int, slash: bool = False) -> None:
        """Close an auto-stream and mark for immediate permissionless single-vault tombstone drain."""
        meta = self.auto_streams.get(stream_id)
        if meta is None or not meta.active:
            raise WeirError(f"Auto-stream {stream_id} not active")
        meta.active = False
        if slash:
            meta.slashed = True
            self.total_slashed_bond_fil += meta.bond_fil
            meta.bond_fil = 0.0
        # Queue removal in f02 if already active on-chain, else cancel pending registration
        if stream_id in self.ledger.streams:
            self.ledger.queue_remove_stream(stream_id, current_epoch=epoch)
        else:
            self.ledger.cancel_pending(stream_id, PendingOp.REGISTER)

    def drain_tombstone(self, stream_id: int, epoch: int) -> int:
        """Permissionlessly drain a removed auto-stream's single-vault tombstone in 1 tx."""
        self.ledger.apply_due(epoch)
        meta = self.auto_streams[stream_id]
        if stream_id not in self.ledger.tombstones:
            return 0
        payouts = self.ledger.claim(stream_id, [meta.vault_addr])
        return payouts.get(meta.vault_addr, 0)

    # --- Staking / Locking & Verified Fee-Burn Signals ---

    def lock_fil(
        self, locker: str, stream_id: int, amount_fil: float, epoch: int, duration_epochs: int
    ) -> LockPosition:
        if stream_id not in self.auto_streams or not self.auto_streams[stream_id].active:
            raise WeirError(f"Stream {stream_id} not active")
        if amount_fil <= 0:
            raise WeirError("Lock amount must be positive")
        if self.signal_name == "weir_ba_flf" and duration_epochs < self.min_lock_epochs:
            raise WeirError(
                f"Lock duration {duration_epochs} < min_lock_epochs ({self.min_lock_epochs}); "
                "flash-locking across 7d timelock blocked"
            )
        pos = LockPosition(
            locker=locker,
            stream_id=stream_id,
            amount_fil=amount_fil,
            lock_epoch=epoch,
            unlock_epoch=epoch + duration_epochs,
        )
        self.locks.append(pos)
        meta = self.auto_streams[stream_id]
        meta.signal.active_locked_fil += amount_fil
        meta.signal.net_flow_fil += amount_fil
        if duration_epochs >= self.min_lock_epochs:
            weight_mult = min(2.0, duration_epochs / float(self.min_lock_epochs))
            meta.signal.eligible_locked_fil += amount_fil * weight_mult
            meta.signal.eligible_net_flow_fil += amount_fil * weight_mult
        return pos

    def unlock_expired(self, epoch: int) -> int:
        """Release matured locks and record negative net flow."""
        still_locked: List[LockPosition] = []
        unlocked = 0
        for pos in self.locks:
            if epoch >= pos.unlock_epoch:
                unlocked += 1
                meta = self.auto_streams.get(pos.stream_id)
                if meta is not None:
                    meta.signal.active_locked_fil = max(0.0, meta.signal.active_locked_fil - pos.amount_fil)
                    meta.signal.net_flow_fil -= pos.amount_fil
                    if pos.duration >= self.min_lock_epochs:
                        weight_mult = min(2.0, pos.duration / float(self.min_lock_epochs))
                        meta.signal.eligible_locked_fil = max(
                            0.0, meta.signal.eligible_locked_fil - pos.amount_fil * weight_mult
                        )
                        meta.signal.eligible_net_flow_fil -= pos.amount_fil * weight_mult
            else:
                still_locked.append(pos)
        self.locks = still_locked
        return unlocked

    def record_fee_burn(self, stream_id: int, amount_fil: float) -> None:
        meta = self.auto_streams.get(stream_id)
        if meta is None or not meta.active:
            raise WeirError(f"Stream {stream_id} not active")
        meta.signal.fee_burn_fil += amount_fil

    # --- Quarterly Gate Check (FIP-0118 invariant preservation) ---

    def quarterly_gate_check(self, epoch: int, passed: bool) -> bool:
        """Exact mirror of StreamWeightActor.sol quarterlyGateCheck() + GateParamsLibrary.gateCheck()."""
        self.ledger.apply_due(epoch)
        if epoch < self.pending_weight_until:
            raise WeirError("PendingWeightWrite: quarterlyGateCheck blocked by pending SetWeightRecords!")
        if self.gate_steps >= GATE_STEPS:
            raise WeirError("StepsComplete")

        self.last_checked_quarter += 1
        if passed:
            next_w2 = min((self.gate_steps + 3) * W2_STEP, (50 * (10**16)) - self.carveout)
            rec = WeightRecord(
                v_start=next_w2,
                slope=0,
                t_start=epoch + SWA_TIMELOCK_EPOCHS,
                floor=next_w2,
                cap=next_w2,
            )
            self.gate_steps += 1
            self.ledger.queue_step_weight_records([(SERVICE_ID, rec)], current_epoch=epoch)
        return passed

    # --- Reweight Cycle (Clamped Linear Ramps via Cancellable SetWeightRecords) ---

    def execute_reweight(
        self, epoch: int, period_epochs: int = DEFAULT_REWEIGHT_EPOCHS
    ) -> Optional[Dict[int, WeightRecord]]:
        """Compute target weights, build clamped linear ramps, and queue SetWeightRecords in f02."""
        self.ledger.apply_due(epoch)
        if self.in_gate_blackout(epoch):
            return None  # Cleanly defer so quarterlyGateCheck is NEVER blocked
        if epoch < self.pending_weight_until:
            return None

        live_metas = [
            m for m in self.active_auto_streams() if m.stream_id in self.ledger.streams
        ]
        if not live_metas:
            return {}

        budget = self.available_auto_budget(epoch)
        period_issuance = ANNUAL_ISSUANCE_FIL * (period_epochs / float(EPOCHS_PER_YEAR))

        # Sync current weights from f02 truth before computing next step
        for m in live_metas:
            m.signal.current_weight = self.ledger.streams[m.stream_id].record.evaluate(
                epoch + SWA_TIMELOCK_EPOCHS
            )

        targets = step_signal_weights(
            self.signal_name,
            [m.signal for m in live_metas],
            budget=budget,
            period_issuance_fil=period_issuance,
            params=self.signal_params,
        )

        # Build clamped linear ramps starting at eff = epoch + HOLD
        eff = epoch + SWA_TIMELOCK_EPOCHS
        updates: List[Tuple[int, WeightRecord]] = []
        for m in sorted(live_metas, key=lambda x: x.stream_id):
            curr = self.ledger.streams[m.stream_id].record.evaluate(eff)
            tgt = targets[m.stream_id]
            if tgt == curr or self.ramp_epochs <= 0:
                rec = WeightRecord(v_start=tgt, slope=0, t_start=eff, floor=tgt, cap=tgt)
            else:
                diff = tgt - curr
                # Integer slope toward target (floor/truncation bounded by [floor, cap])
                slope = int(diff / self.ramp_epochs)
                if slope == 0:
                    slope = 1 if diff > 0 else -1
                rec = WeightRecord(
                    v_start=curr,
                    slope=slope,
                    t_start=eff,
                    floor=min(curr, tgt),
                    cap=max(curr, tgt),
                )
            updates.append((m.stream_id, rec))

        # Verify full f02 breakpoint envelope BEFORE touching f02
        self.ledger.queue_set_weight_records(updates, current_epoch=epoch)
        self.pending_weight_until = eff

        # Reset period flow/burn accumulators and increment stream age
        for m in live_metas:
            m.signal.age_periods += 1
            m.signal.net_flow_fil = 0.0
            m.signal.eligible_net_flow_fil = 0.0
            m.signal.fee_burn_fil = 0.0

        return dict(updates)

    def emergency_veto_pending_reweight(self) -> None:
        """Any single SWA multisig can unilaterally veto a pending automatic reweight during HOLD."""
        self.ledger.cancel_pending(None, PendingOp.SET_WEIGHT)
        self.pending_weight_until = 0
