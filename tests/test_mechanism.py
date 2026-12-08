"""Property and invariant tests for WeirSWA on top of exact F02Ledger."""

import random
import unittest

from weir.constants import (
    ACTIVATION_EPOCH,
    DEFAULT_REWEIGHT_EPOCHS,
    DENOM,
    EPOCHS_PER_QUARTER,
    MAX_STREAMS,
    SWA_TIMELOCK_EPOCHS,
)
from weir.f02_model import check_schedule_envelope
from weir.mechanism import WeirError, WeirSWA


class TestWeirMechanism(unittest.TestCase):
    def test_randomized_fuzz_960_cycles_never_violates_f02_invariants(self):
        rng = random.Random(42)

        for trial in range(40):
            regime = "regime_b" if trial % 2 == 0 else "regime_a"
            swa = WeirSWA(activation_epoch=ACTIVATION_EPOCH, budget_regime=regime)
            ep = ACTIVATION_EPOCH + EPOCHS_PER_QUARTER + 5_000
            swa.last_checked_quarter = 1
            swa.ledger.apply_due(ep)

            for step in range(24):
                if rng.random() < 0.35:
                    req = swa.current_registration_burn(ep)
                    try:
                        swa.open_stream(f"creator_{trial}_{step}", ep, req, 1_000.0)
                    except WeirError:
                        pass

                for m in swa.active_auto_streams():
                    if rng.random() < 0.5:
                        swa.lock_fil(
                            f"u_{step}",
                            m.stream_id,
                            rng.uniform(5_000.0, 120_000.0),
                            ep,
                            duration_epochs=rng.randint(2 * SWA_TIMELOCK_EPOCHS, 12 * DEFAULT_REWEIGHT_EPOCHS),
                        )
                    if rng.random() < 0.6:
                        swa.record_fee_burn(m.stream_id, rng.uniform(500.0, 30_000.0))

                swa.unlock_expired(ep)
                swa.execute_reweight(ep)

                ok, max_sum, _ = check_schedule_envelope(swa.ledger.streams, ep)
                self.assertTrue(ok)
                self.assertLessEqual(max_sum, DENOM)
                self.assertLessEqual(len(swa.ledger.streams), MAX_STREAMS)

                ep += SWA_TIMELOCK_EPOCHS + 500
                swa.ledger.allocate_block_reward(ep, 50_000 * DENOM)

                for tid in list(swa.ledger.tombstones.keys()):
                    swa.drain_tombstone(tid, ep)
                self.assertEqual(len(swa.ledger.tombstones), 0)
                self.assertEqual(swa.ledger.tombstone_rows_used(), 0)

                curr_q = swa.current_quarter(ep)
                if curr_q - 1 > swa.last_checked_quarter and swa.gate_steps < 8:
                    swa.quarterly_gate_check(ep, passed=(rng.random() < 0.6))

                ep += DEFAULT_REWEIGHT_EPOCHS - SWA_TIMELOCK_EPOCHS - 500

    def test_single_multisig_emergency_veto_and_slash(self):
        swa = WeirSWA(activation_epoch=ACTIVATION_EPOCH, budget_regime="regime_b")
        ep = ACTIVATION_EPOCH + 2 * EPOCHS_PER_QUARTER + 5_000
        swa.last_checked_quarter = 2
        sid = swa.open_stream("suspect", ep, 500.0, 1_000.0)
        ep += SWA_TIMELOCK_EPOCHS + 100
        swa.lock_fil("suspect", sid, 100_000.0, ep, 4 * DEFAULT_REWEIGHT_EPOCHS)
        swa.record_fee_burn(sid, 10_000.0)

        queued = swa.execute_reweight(ep)
        self.assertTrue(queued and sid in queued)
        swa.emergency_veto_pending_reweight()
        self.assertEqual(swa.pending_weight_until, 0)

        swa.prune_stream(sid, ep, slash=True)
        self.assertEqual(swa.total_slashed_bond_fil, 1_000.0)
        self.assertFalse(swa.auto_streams[sid].active)

    def test_gate_blackout_prevents_blocking_quarterly_gate_check(self):
        swa = WeirSWA(activation_epoch=ACTIVATION_EPOCH, budget_regime="regime_b")
        q2_end = ACTIVATION_EPOCH + 2 * EPOCHS_PER_QUARTER
        swa.last_checked_quarter = 1
        blackout_ep = q2_end - 5_000
        self.assertTrue(swa.in_gate_blackout(blackout_ep))
        self.assertIsNone(swa.execute_reweight(blackout_ep))
        self.assertTrue(swa.quarterly_gate_check(q2_end + 100, passed=True))


if __name__ == "__main__":
    unittest.main()
