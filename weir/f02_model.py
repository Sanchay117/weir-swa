"""Exact integer-faithful Python model of Filecoin f02 Reward Actor stream rules.

Mirrors filecoin-project/builtin-actors/actors/reward/src/{state.rs,lib.rs,streams/*.rs}:
- Fixed-point 1e18 (DENOM) integer arithmetic (no floating-point drift).
- Exact breakpoint schedule envelope check across [from, t_start, crossings -1/0/+1, +inf].
- Queue admission replay (`Ledger::admit`) respecting SWA timelock, 1 pending write per key,
  uncancellable StepWeightRecords, MAX_STREAMS=8, MAX_PENDING_WRITES=26, MAX_TOMBSTONE_ROWS=256.
- Explicit distribution folding, tombstone row reservation, permissionless Claim, and f099 burn.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .constants import (
    BURN_ACTOR_ID,
    DENOM,
    MAX_PAYABLE_ROWS_PER_STREAM,
    MAX_PENDING_WRITES,
    MAX_RECIPIENTS,
    MAX_STREAMS,
    MAX_TOMBSTONE_ROWS,
    SWA_TIMELOCK_EPOCHS,
)

# Sentinel upper epoch matching Rust i64::MAX for asymptotic schedule check
CHAIN_EPOCH_MAX: int = (1 << 62) - 1


class F02Error(Exception):
    """Raised when an operation violates a hard f02 builtin-actor invariant."""


class PendingOp(str, Enum):
    SET_WEIGHT = "SetWeightRecords"
    STEP_WEIGHT = "StepWeightRecords"
    REGISTER = "RegisterStream"
    REMOVE = "RemoveStream"
    SET_DISTRIBUTION = "SetDistribution"


@dataclass(frozen=True)
class WeightRecord:
    """Exact mirror of f02 WeightRecord { v_start: u64, slope: i64, t_start: i64, floor: u64, cap: u64 }."""

    v_start: int
    slope: int
    t_start: int
    floor: int
    cap: int

    def validate(self) -> None:
        if not (0 <= self.floor <= self.v_start <= self.cap <= DENOM):
            raise F02Error(
                f"Invalid WeightRecord bounds: floor={self.floor}, "
                f"v_start={self.v_start}, cap={self.cap}, denom={DENOM}"
            )

    def evaluate(self, epoch: int) -> int:
        """Exact mirror of Rust streams/weights.rs compute_weight."""
        delta = epoch - self.t_start
        val = self.v_start + self.slope * delta
        if val > self.cap:
            return self.cap
        if val < self.floor:
            return self.floor
        return val

    def asymptotic_weight(self) -> int:
        if self.slope > 0:
            return self.cap
        if self.slope < 0:
            return self.floor
        return self.v_start

    def breakpoints(self, from_epoch: int) -> List[int]:
        """Return exact candidate extremum epochs >= from_epoch (mirroring Rust weight_breakpoints)."""
        pts: Set[int] = {from_epoch}
        if self.t_start >= from_epoch:
            pts.add(self.t_start)
        if self.slope != 0:
            for bound in (self.floor, self.cap):
                # Solve v_start + slope * (e - t_start) = bound -> e = t_start + (bound - v_start) / slope
                num = bound - self.v_start
                # Use floor division and inspect {-1, 0, +1} around crossing to cover exact integer rounding
                cross = self.t_start + (num // self.slope)
                for offset in (-1, 0, 1):
                    cand = cross + offset
                    if cand >= from_epoch:
                        pts.add(cand)
        return sorted(pts)


@dataclass
class Distribution:
    """Explicit stream distribution state inside f02."""

    writer: str
    shares: Dict[str, int] = field(default_factory=dict)  # f099 rows stripped before storage
    accrued: int = 0
    claimed_period: Dict[str, int] = field(default_factory=dict)
    payable: Dict[str, int] = field(default_factory=dict)

    @property
    def share_total(self) -> int:
        return sum(self.shares.values())


@dataclass
class Stream:
    stream_id: int
    record: WeightRecord
    distribution: Optional[Distribution] = None  # None == implicit consensus stream


@dataclass
class Tombstone:
    stream_id: int
    payable: Dict[str, int] = field(default_factory=dict)
    reserved_rows: int = 64


@dataclass
class PendingWrite:
    key: Tuple[Optional[int], PendingOp]
    effective_epoch: int
    seq: int
    payload: object


def validate_shares(raw_shares: Sequence[Tuple[str, int]]) -> Dict[str, int]:
    """Validate explicit share list per f02 distribution.rs (sum == DENOM, <= 64 rows, strip f099)."""
    if not raw_shares or len(raw_shares) > MAX_RECIPIENTS:
        raise F02Error(f"Invalid share count: {len(raw_shares)} (must be 1..{MAX_RECIPIENTS})")
    seen: Set[str] = set()
    total = 0
    stored: Dict[str, int] = {}
    for recipient, share in raw_shares:
        if share <= 0:
            raise F02Error(f"Zero or negative share for {recipient}")
        if recipient in seen:
            raise F02Error(f"Duplicate recipient {recipient}")
        seen.add(recipient)
        total += share
        if recipient != f"f0{BURN_ACTOR_ID}" and recipient != "f099":
            stored[recipient] = share
    if total != DENOM:
        raise F02Error(f"Shares must sum to DENOM ({DENOM}), got {total}")
    return stored


def check_schedule_envelope(streams: Dict[int, Stream], from_epoch: int) -> Tuple[bool, int, int]:
    """Exact mirror of f02 schedule envelope check: sum(w_i(e)) <= DENOM for all e >= from_epoch.

    Returns (ok, max_sum_seen, worst_epoch).
    """
    if not streams:
        return True, 0, from_epoch

    breakpoints: Set[int] = {from_epoch}
    for s in streams.values():
        s.record.validate()
        breakpoints.update(s.record.breakpoints(from_epoch))

    max_sum = 0
    worst_epoch = from_epoch
    for ep in sorted(breakpoints):
        total = sum(s.record.evaluate(ep) for s in streams.values())
        if total > max_sum:
            max_sum = total
            worst_epoch = ep
        if total > DENOM:
            return False, total, ep

    asym = sum(s.record.asymptotic_weight() for s in streams.values())
    if asym > max_sum:
        max_sum = asym
        worst_epoch = CHAIN_EPOCH_MAX
    if asym > DENOM:
        return False, asym, CHAIN_EPOCH_MAX

    return True, max_sum, worst_epoch


class F02Ledger:
    """Stateful exact model of Filecoin's f02 reward actor stream subsystem."""

    def __init__(self, swa_timelock_epochs: int = SWA_TIMELOCK_EPOCHS):
        self.swa_timelock_epochs = swa_timelock_epochs
        self.streams: Dict[int, Stream] = {}
        self.tombstones: Dict[int, Tombstone] = {}
        self.queue: List[PendingWrite] = []
        self._seq: int = 0
        self.total_burned: int = 0
        self.total_miner_awarded: int = 0
        self.reverting_recipients: Set[str] = set()  # For simulating hostile contract recipients on Claim

    def tombstone_rows_used(self) -> int:
        return sum(t.reserved_rows for t in self.tombstones.values())

    def _reserved_tombstone_rows_with_pending(self) -> int:
        used = self.tombstone_rows_used()
        for pw in self.queue:
            if pw.key[1] == PendingOp.REMOVE:
                sid = pw.key[0]
                if sid in self.streams and self.streams[sid].distribution is not None:
                    d = self.streams[sid].distribution
                    assert d is not None
                    union_len = len(set(d.payable.keys()) | set(d.shares.keys()))
                    used += max(MAX_RECIPIENTS, union_len)
        return used

    def init_genesis_stream(
        self,
        stream_id: int,
        record: WeightRecord,
        writer: Optional[str] = None,
        raw_shares: Optional[Sequence[Tuple[str, int]]] = None,
        epoch: int = 0,
    ) -> None:
        """Bootstrap genesis/FIP-0118 streams (id=1 implicit, id=2 explicit SRA)."""
        if stream_id == 0 or stream_id in self.streams:
            raise F02Error(f"Invalid or duplicate genesis stream_id={stream_id}")
        record.validate()
        dist = None
        if writer is not None:
            stored_shares = validate_shares(raw_shares or [])
            dist = Distribution(writer=writer, shares=stored_shares)
        else:
            if any(s.distribution is None for s in self.streams.values()):
                raise F02Error("At most one implicit stream allowed")
        candidate = deepcopy(self.streams)
        candidate[stream_id] = Stream(stream_id=stream_id, record=record, distribution=dist)
        ok, max_sum, worst_ep = check_schedule_envelope(candidate, epoch)
        if not ok:
            raise F02Error(f"Schedule exceeds DENOM ({max_sum} > {DENOM}) at epoch {worst_ep}")
        self.streams = candidate

    def _apply_one(self, pw: PendingWrite, epoch: int) -> int:
        """Apply one pending write to self; returns fold dust burned."""
        sid, op = pw.key
        fold_dust = 0

        if op in (PendingOp.SET_WEIGHT, PendingOp.STEP_WEIGHT):
            updates: Sequence[Tuple[int, WeightRecord]] = pw.payload  # type: ignore[assignment]
            if not updates:
                raise F02Error("Empty weight update batch")
            prev_id = 0
            candidate = deepcopy(self.streams)
            for u_id, rec in updates:
                if u_id <= prev_id:
                    raise F02Error("Weight updates must be strictly ascending without duplicates")
                prev_id = u_id
                if u_id not in candidate:
                    raise F02Error(f"Unknown stream_id={u_id}")
                rec.validate()
                candidate[u_id].record = rec
            ok, max_sum, worst_ep = check_schedule_envelope(candidate, epoch)
            if not ok:
                raise F02Error(f"Weight write violates sum<=1 ({max_sum} > {DENOM}) at epoch {worst_ep}")
            self.streams = candidate

        elif op == PendingOp.REGISTER:
            assert sid is not None
            rec, writer, raw_shares = pw.payload  # type: ignore[misc]
            if sid == 0 or sid in self.streams or sid in self.tombstones:
                raise F02Error(f"Stream id {sid} unavailable or still tombstoned")
            if len(self.streams) >= MAX_STREAMS:
                raise F02Error(f"MAX_STREAMS ({MAX_STREAMS}) reached")
            rec.validate()
            dist = None
            if writer is not None:
                dist = Distribution(writer=writer, shares=validate_shares(raw_shares))
            elif any(s.distribution is None for s in self.streams.values()):
                raise F02Error("Second implicit stream disallowed")
            candidate = deepcopy(self.streams)
            candidate[sid] = Stream(stream_id=sid, record=rec, distribution=dist)
            ok, max_sum, worst_ep = check_schedule_envelope(candidate, epoch)
            if not ok:
                raise F02Error(f"RegisterStream violates sum<=1 ({max_sum} > {DENOM}) at epoch {worst_ep}")
            self.streams = candidate

        elif op == PendingOp.REMOVE:
            assert sid is not None
            if sid not in self.streams:
                raise F02Error(f"Cannot remove unknown stream {sid}")
            s = self.streams.pop(sid)
            if s.distribution is not None:
                d = s.distribution
                fold_dust += self._fold_distribution(d)
                unpaid = {k: v for k, v in d.payable.items() if v > 0}
                if unpaid:
                    reserved = max(MAX_RECIPIENTS, len(set(d.payable.keys()) | set(d.shares.keys())))
                    if self.tombstone_rows_used() + reserved > MAX_TOMBSTONE_ROWS:
                        # Restore on failure
                        self.streams[sid] = s
                        raise F02Error(
                            f"MAX_TOMBSTONE_ROWS ({MAX_TOMBSTONE_ROWS}) exceeded "
                            f"(used={self.tombstone_rows_used()}, need={reserved})"
                        )
                    self.tombstones[sid] = Tombstone(stream_id=sid, payable=unpaid, reserved_rows=reserved)

        elif op == PendingOp.SET_DISTRIBUTION:
            assert sid is not None
            new_writer: str = pw.payload  # type: ignore[assignment]
            if sid not in self.streams or self.streams[sid].distribution is None:
                raise F02Error(f"Stream {sid} not explicit")
            d = self.streams[sid].distribution
            assert d is not None
            fold_dust += self._fold_distribution(d)
            d.writer = new_writer

        self.total_burned += fold_dust
        return fold_dust

    @staticmethod
    def _fold_distribution(d: Distribution) -> int:
        """Close current period in f02 distribution.rs: credit payable, burn rounding dust."""
        pool = d.accrued
        if pool == 0:
            d.claimed_period.clear()
            return 0
        stotal = d.share_total
        if stotal == 0:
            d.accrued = 0
            d.claimed_period.clear()
            return pool
        earned_sum = 0
        for recip, share in d.shares.items():
            earned = (pool * share) // stotal
            already = d.claimed_period.get(recip, 0)
            rem = earned - already
            if rem > 0:
                d.payable[recip] = d.payable.get(recip, 0) + rem
            earned_sum += earned
        if len(d.payable) > MAX_PAYABLE_ROWS_PER_STREAM:
            raise F02Error(f"MAX_PAYABLE_ROWS_PER_STREAM ({MAX_PAYABLE_ROWS_PER_STREAM}) exceeded")
        dust = pool - earned_sum
        d.accrued = 0
        d.claimed_period.clear()
        return dust

    def _admit(self, pw: PendingWrite, current_epoch: int) -> None:
        """Exact mirror of Ledger::admit: queue bounds + replay proving no stranding of prior writes."""
        if len(self.queue) >= MAX_PENDING_WRITES:
            raise F02Error(f"MAX_PENDING_WRITES ({MAX_PENDING_WRITES}) reached")
        if any(existing.key == pw.key for existing in self.queue):
            raise F02Error(f"Pending write already queued for key={pw.key}")

        # Verify current queue replay baseline
        def replay(items: List[PendingWrite]) -> Set[Tuple[Optional[int], PendingOp]]:
            sim = deepcopy(self)
            sim.queue = []
            ordered = sorted(items, key=lambda x: (x.effective_epoch, x.seq))
            accepted: Set[Tuple[Optional[int], PendingOp]] = set()
            for item in ordered:
                sim._apply_one(item, max(current_epoch, item.effective_epoch))
                accepted.add(item.key)
            return accepted

        before = replay(self.queue)
        after = replay(self.queue + [pw])
        if not before.issubset(after) or pw.key not in after:
            raise F02Error("Queue admission replay failed or stranded a previously accepted write")

        self.queue.append(pw)
        self.queue.sort(key=lambda x: (x.effective_epoch, x.seq))

    # --- SWA-callable queued write methods ---

    def queue_set_weight_records(
        self, updates: Sequence[Tuple[int, WeightRecord]], current_epoch: int
    ) -> int:
        eff = current_epoch + self.swa_timelock_epochs
        self._seq += 1
        pw = PendingWrite(key=(None, PendingOp.SET_WEIGHT), effective_epoch=eff, seq=self._seq, payload=list(updates))
        self._admit(pw, current_epoch)
        return eff

    def queue_step_weight_records(
        self, updates: Sequence[Tuple[int, WeightRecord]], current_epoch: int
    ) -> int:
        eff = current_epoch + self.swa_timelock_epochs
        self._seq += 1
        pw = PendingWrite(key=(None, PendingOp.STEP_WEIGHT), effective_epoch=eff, seq=self._seq, payload=list(updates))
        self._admit(pw, current_epoch)
        return eff

    def queue_register_stream(
        self,
        stream_id: int,
        record: WeightRecord,
        activation_epoch: int,
        current_epoch: int,
        writer: Optional[str] = None,
        raw_shares: Optional[Sequence[Tuple[str, int]]] = None,
    ) -> int:
        if activation_epoch < current_epoch + self.swa_timelock_epochs:
            raise F02Error("activation_epoch earlier than current_epoch + swa_timelock_epochs")
        self._seq += 1
        pw = PendingWrite(
            key=(stream_id, PendingOp.REGISTER),
            effective_epoch=activation_epoch,
            seq=self._seq,
            payload=(record, writer, list(raw_shares) if raw_shares is not None else None),
        )
        self._admit(pw, current_epoch)
        return activation_epoch

    def queue_remove_stream(self, stream_id: int, current_epoch: int) -> int:
        eff = current_epoch + self.swa_timelock_epochs
        self._seq += 1
        pw = PendingWrite(key=(stream_id, PendingOp.REMOVE), effective_epoch=eff, seq=self._seq, payload=None)
        self._admit(pw, current_epoch)
        return eff

    def cancel_pending(self, stream_id: Optional[int], op: PendingOp) -> None:
        if op == PendingOp.STEP_WEIGHT:
            raise F02Error("StepWeightRecords is uncancellable in f02")
        target_key = (stream_id, op)
        before = len(self.queue)
        self.queue = [pw for pw in self.queue if pw.key != target_key]
        if len(self.queue) == before:
            raise F02Error(f"No pending write found for key={target_key}")

    # --- Immediate writer / permissionless methods ---

    def set_shares(self, stream_id: int, writer: str, raw_shares: Sequence[Tuple[str, int]]) -> int:
        if stream_id not in self.streams or self.streams[stream_id].distribution is None:
            raise F02Error(f"Stream {stream_id} not explicit")
        d = self.streams[stream_id].distribution
        assert d is not None
        if d.writer != writer:
            raise F02Error("Unauthorized writer")
        dust = self._fold_distribution(d)
        d.shares = validate_shares(raw_shares)
        self.total_burned += dust
        return dust

    def claim(self, stream_id: int, wallets: Sequence[str]) -> Dict[str, int]:
        """Permissionless Claim mirroring f02: drains payable (or tombstone) to wallets."""
        if not wallets or len(wallets) > MAX_RECIPIENTS:
            raise F02Error("Invalid wallet batch for Claim")
        payouts: Dict[str, int] = {}

        if stream_id in self.tombstones:
            t = self.tombstones[stream_id]
            for w in wallets:
                if w in self.reverting_recipients:
                    raise F02Error(f"Recipient {w} reverted on Send; tombstone {stream_id} stuck!")
                amt = t.payable.pop(w, 0)
                payouts[w] = amt
            if not t.payable:
                del self.tombstones[stream_id]
            return payouts

        if stream_id in self.streams and self.streams[stream_id].distribution is not None:
            d = self.streams[stream_id].distribution
            assert d is not None
            stotal = d.share_total
            for w in wallets:
                if w in self.reverting_recipients:
                    raise F02Error(f"Recipient {w} reverted on Send")
                amt = d.payable.pop(w, 0)
                if stotal > 0 and w in d.shares and d.accrued > 0:
                    earned = (d.accrued * d.shares[w]) // stotal
                    already = d.claimed_period.get(w, 0)
                    delta = earned - already
                    if delta > 0:
                        amt += delta
                        d.claimed_period[w] = earned
                payouts[w] = amt
            return payouts

        raise F02Error(f"Unknown stream/tombstone {stream_id}")

    # --- Epoch progression & reward allocation ---

    def apply_due(self, epoch: int) -> int:
        """Apply all queued writes with effective_epoch <= epoch in deterministic order."""
        due = [pw for pw in self.queue if pw.effective_epoch <= epoch]
        self.queue = [pw for pw in self.queue if pw.effective_epoch > epoch]
        total_dust = 0
        for pw in due:
            total_dust += self._apply_one(pw, epoch)
        return total_dust

    def allocate_block_reward(self, epoch: int, block_reward: int) -> Dict[str, int]:
        """Exact mirror of f02 Ledger::allocate at `epoch` for `block_reward` attoFIL."""
        self.apply_due(epoch)
        weights = {sid: s.record.evaluate(epoch) for sid, s in self.streams.items()}
        if sum(weights.values()) > DENOM:
            raise F02Error(f"Out-of-band schedule violation at epoch {epoch}")

        raw_sum = 0
        miner_portion = 0
        extra_burn = 0
        per_stream: Dict[int, int] = {}

        for sid, s in self.streams.items():
            portion = (block_reward * weights[sid]) // DENOM
            raw_sum += portion
            if s.distribution is None:
                miner_portion += portion
                per_stream[sid] = portion
            else:
                d = s.distribution
                stotal = d.share_total
                if stotal != DENOM:
                    exp_portion = (portion * stotal) // DENOM
                    extra_burn += portion - exp_portion
                else:
                    exp_portion = portion
                d.accrued += exp_portion
                per_stream[sid] = exp_portion

        burn = (block_reward - raw_sum) + extra_burn
        self.total_burned += burn
        self.total_miner_awarded += miner_portion
        return {"miner": miner_portion, "burn": burn, "streams": per_stream}  # type: ignore[return-value]

    def active_weights(self, epoch: int) -> Dict[int, int]:
        return {sid: s.record.evaluate(epoch) for sid, s in self.streams.items()}
