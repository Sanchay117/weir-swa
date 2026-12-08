"""Regression tests verifying Weir BA-FLF passes ALL 6 adversarial scenarios where baselines fail."""

import unittest

from weir.sim import (
    run_attack_1_wash_trading,
    run_attack_2_negative_ema_death_spiral,
    run_attack_3_flash_lock,
    run_attack_4_sybil_slot_squatting,
    run_attack_5_cartel_bribery,
    run_attack_6_cold_start_honest,
)


class TestWeirAttacks(unittest.TestCase):
    def test_weir_passes_all_6_adversarial_scenarios(self):
        self.assertTrue(run_attack_1_wash_trading("weir_ba_flf").passed_defense)
        self.assertTrue(run_attack_2_negative_ema_death_spiral("weir_ba_flf").passed_defense)
        self.assertTrue(run_attack_3_flash_lock("weir_ba_flf").passed_defense)
        self.assertTrue(run_attack_4_sybil_slot_squatting("weir_ba_flf").passed_defense)
        self.assertTrue(run_attack_5_cartel_bribery("weir_ba_flf").passed_defense)
        self.assertTrue(run_attack_6_cold_start_honest("weir_ba_flf").passed_defense)

    def test_baselines_exhibit_documented_failure_modes(self):
        taoflow = run_attack_2_negative_ema_death_spiral("taoflow_net_flow")
        self.assertFalse(taoflow.passed_defense)
        self.assertGreaterEqual(taoflow.honest_zero_periods, 3)

        self.assertFalse(run_attack_5_cartel_bribery("vefil_gauge").passed_defense)
        self.assertFalse(run_attack_3_flash_lock("vefil_gauge").passed_defense)

        self.assertTrue(run_attack_1_wash_trading("pure_fee_burn").passed_defense)
        cold = run_attack_6_cold_start_honest("pure_fee_burn")
        self.assertFalse(cold.passed_defense)
        self.assertGreaterEqual(cold.honest_zero_periods, 2)

        self.assertFalse(run_attack_1_wash_trading("dtao_price_ema").passed_defense)
        self.assertFalse(run_attack_5_cartel_bribery("dtao_price_ema").passed_defense)


if __name__ == "__main__":
    unittest.main()
