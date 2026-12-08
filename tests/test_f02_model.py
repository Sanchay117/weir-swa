"""Exact parity & edge-case tests for the Python f02 Reward Actor model (unittest + pytest compatible)."""

import unittest

from weir.constants import (
    CONSENSUS_ID,
    DENOM,
    MAX_TOMBSTONE_ROWS,
    PCT,
    SERVICE_ID,
)
from weir.f02_model import (
    F02Error,
    F02Ledger,
    PendingOp,
    WeightRecord,
)


def _const_rec(w: int, t_start: int = 0) -> WeightRecord:
    return WeightRecord(v_start=w, slope=0, t_start=t_start, floor=w, cap=w)


class TestF02Model(unittest.TestCase):
    def test_weight_record_exact_clamp_and_breakpoints(self):
        slope = (20 * PCT) // 1000
        rec = WeightRecord(v_start=10 * PCT, slope=slope, t_start=100, floor=10 * PCT, cap=30 * PCT)
        self.assertEqual(rec.evaluate(50), 10 * PCT)
        self.assertEqual(rec.evaluate(100), 10 * PCT)
        self.assertEqual(rec.evaluate(600), 20 * PCT)
        self.assertEqual(rec.evaluate(1100), 30 * PCT)
        self.assertEqual(rec.evaluate(999_999), 30 * PCT)
        self.assertEqual(rec.asymptotic_weight(), 30 * PCT)

    def test_crossing_schedule_violation_caught_at_intermediate_breakpoint(self):
        ledger = F02Ledger(swa_timelock_epochs=100)
        r1 = WeightRecord(v_start=80 * PCT, slope=-(30 * PCT) // 1000, t_start=100, floor=50 * PCT, cap=80 * PCT)
        r2 = WeightRecord(v_start=20 * PCT, slope=(30 * PCT) // 200, t_start=100, floor=20 * PCT, cap=50 * PCT)
        ledger.init_genesis_stream(1, r1, epoch=0)
        with self.assertRaisesRegex(F02Error, "exceeds DENOM"):
            ledger.init_genesis_stream(2, r2, writer="w", raw_shares=[("a", DENOM)], epoch=0)

    def test_step_weight_records_is_uncancellable_but_set_weight_is_cancellable(self):
        ledger = F02Ledger(swa_timelock_epochs=100)
        ledger.init_genesis_stream(1, _const_rec(50 * PCT), epoch=0)
        ledger.init_genesis_stream(2, _const_rec(10 * PCT), writer="sra", raw_shares=[("v", DENOM)], epoch=0)

        ledger.queue_set_weight_records([(2, _const_rec(15 * PCT, 100))], current_epoch=0)
        ledger.cancel_pending(None, PendingOp.SET_WEIGHT)
        self.assertEqual(len(ledger.queue), 0)

        ledger.queue_step_weight_records([(2, _const_rec(15 * PCT, 100))], current_epoch=0)
        with self.assertRaisesRegex(F02Error, "uncancellable"):
            ledger.cancel_pending(None, PendingOp.STEP_WEIGHT)

    def test_64_recipient_tombstone_dos_attack_reproduced(self):
        """Reproduces the f02 Tombstone-Locking DoS when untrusted streams hold reverting recipients."""
        ledger = F02Ledger(swa_timelock_epochs=10)
        ledger.init_genesis_stream(CONSENSUS_ID, _const_rec(50 * PCT), epoch=0)
        ledger.init_genesis_stream(SERVICE_ID, _const_rec(10 * PCT), writer="sra", raw_shares=[("sra_v", DENOM)], epoch=0)

        ep = 0
        for i in range(5):
            sid = 100 + i
            hostile_recip = f"reverting_contract_{i}"
            ledger.reverting_recipients.add(hostile_recip)
            ledger.queue_register_stream(
                sid,
                _const_rec(5 * PCT, ep + 10),
                activation_epoch=ep + 10,
                current_epoch=ep,
                writer="bad_writer",
                raw_shares=[(hostile_recip, DENOM)],
            )
            ep += 20
            ledger.allocate_block_reward(ep, 100 * DENOM)

            if i < 4:
                ledger.queue_remove_stream(sid, current_epoch=ep)
                ep += 20
                ledger.apply_due(ep)
                self.assertIn(sid, ledger.tombstones)
                with self.assertRaisesRegex(F02Error, "reverted"):
                    ledger.claim(sid, [hostile_recip])
            else:
                self.assertEqual(ledger.tombstone_rows_used(), MAX_TOMBSTONE_ROWS)
                with self.assertRaisesRegex(F02Error, "MAX_TOMBSTONE_ROWS"):
                    ledger.queue_remove_stream(sid, current_epoch=ep)

    def test_burn_remainder_goes_to_f099_and_tombstone_id_cannot_be_reused_until_claimed(self):
        ledger = F02Ledger(swa_timelock_epochs=10)
        ledger.init_genesis_stream(1, _const_rec(50 * PCT), epoch=0)
        ledger.init_genesis_stream(
            2, _const_rec(20 * PCT), writer="w", raw_shares=[("a", 50 * PCT), ("f099", 50 * PCT)], epoch=0
        )
        res = ledger.allocate_block_reward(0, 1_000 * DENOM)
        self.assertEqual(res["miner"], 500 * DENOM)
        self.assertEqual(res["burn"], 400 * DENOM)

        ledger.queue_remove_stream(2, current_epoch=1)
        ledger.apply_due(11)
        self.assertIn(2, ledger.tombstones)
        with self.assertRaisesRegex(F02Error, "tombstoned"):
            ledger.queue_register_stream(2, _const_rec(0, 30), 30, 12, writer="w", raw_shares=[("a", DENOM)])

        paid = ledger.claim(2, ["a"])
        self.assertEqual(paid["a"], 100 * DENOM)
        self.assertNotIn(2, ledger.tombstones)
        self.assertEqual(ledger.tombstone_rows_used(), 0)


if __name__ == "__main__":
    unittest.main()
