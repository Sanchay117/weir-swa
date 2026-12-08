"""Reproducible multi-agent adversarial simulator comparing all 5 signal families across 6 attacks.

Every single attack run uses exact f02 integer schedule enforcement (F02Ledger) and
exact FIL accounting (burn costs, borrow/bribe costs, and block-reward emissions).
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from .budget import standard_budget_scenarios
from .constants import (
    ACTIVATION_EPOCH,
    ANNUAL_ISSUANCE_FIL,
    DEFAULT_REWEIGHT_EPOCHS,
    DENOM,
    EPOCHS_PER_DAY,
    EPOCHS_PER_YEAR,
    SWA_TIMELOCK_EPOCHS,
)
from .f02_model import F02Error, F02Ledger, WeightRecord
from .mechanism import WeirError, WeirSWA
from .signals import SignalParams

SIGNALS: Tuple[str, ...] = (
    "dtao_price_ema",
    "taoflow_net_flow",
    "vefil_gauge",
    "pure_fee_burn",
    "weir_ba_flf",
)

SIGNAL_LABELS: Dict[str, str] = {
    "dtao_price_ema": "dTAO Price-EMA",
    "taoflow_net_flow": "Taoflow Net-Flow",
    "vefil_gauge": "veFIL Gauge",
    "pure_fee_burn": "Pure Fee-Burn",
    "weir_ba_flf": "Weir BA-FLF (Ours)",
}


@dataclass(frozen=True)
class AttackOutcome:
    attack: str
    signal: str
    attacker_cost_fil: float
    attacker_revenue_fil: float
    attacker_roi_pct: float
    honest_revenue_fil: float
    honest_zero_periods: int
    burned_to_f099_fil: float
    passed_defense: bool
    note: str


def _make_swa(signal_name: str, budget_regime: str = "regime_b", **kwargs) -> WeirSWA:
    # Start in Q3 (2 quarters post-activation) with 1 failed gate so both Regime A and B have live budget
    start_ep = ACTIVATION_EPOCH + 2 * 262_974
    swa = WeirSWA(
        activation_epoch=ACTIVATION_EPOCH,
        budget_regime=budget_regime,
        signal_name=signal_name,
        **kwargs,
    )
    swa.last_checked_quarter = 2
    swa.ledger.apply_due(start_ep)
    return swa


def _period_issuance_atto(period_epochs: int = DEFAULT_REWEIGHT_EPOCHS) -> int:
    fil = ANNUAL_ISSUANCE_FIL * (period_epochs / float(EPOCHS_PER_YEAR))
    return int(fil * DENOM)


def _advance_and_allocate(
    swa: WeirSWA, start_eff_epoch: int, period_epochs: int = DEFAULT_REWEIGHT_EPOCHS, substeps: int = 14
) -> Dict[int, float]:
    """Integrate 1 full reweight period of block rewards across `substeps` daily ticks in exact F02Ledger."""
    total_atto = _period_issuance_atto(period_epochs)
    step_atto = total_atto // substeps
    step_epochs = period_epochs // substeps
    totals: Dict[int, int] = {}
    for k in range(substeps):
        ep = start_eff_epoch + k * step_epochs + (step_epochs // 2)
        res = swa.ledger.allocate_block_reward(ep, step_atto)
        streams_atto: Dict[int, int] = res["streams"]  # type: ignore[assignment]
        for sid, amt in streams_atto.items():
            totals[sid] = totals.get(sid, 0) + amt
    return {sid: amt / DENOM for sid, amt in totals.items()}


def run_attack_1_wash_trading(signal_name: str) -> AttackOutcome:
    """Attack 1: Wash-Trading / Circular Fee Recycling (50k FIL fake burn + 120k lock for 8 periods)."""
    swa = _make_swa(signal_name)
    ep = ACTIVATION_EPOCH + 2 * 262_974 + 10_000
    h1 = swa.open_stream("honest_1", ep, burn_paid_fil=500.0, bond_paid_fil=1_000.0)
    ep += 10
    att = swa.open_stream("attacker", ep, burn_paid_fil=1_000.0, bond_paid_fil=1_000.0)
    ep += SWA_TIMELOCK_EPOCHS + 100

    # Long lock for both
    swa.lock_fil("honest_1", h1, 100_000.0, ep, duration_epochs=20 * DEFAULT_REWEIGHT_EPOCHS)
    swa.lock_fil("attacker", att, 120_000.0, ep, duration_epochs=20 * DEFAULT_REWEIGHT_EPOCHS)

    att_cost = 1_000.0  # Registration burn
    att_rev = 0.0
    hon_rev = 0.0
    hon_zeros = 0
    borrow_rate_per_period = 0.004  # 0.4% per 14d (~10% APR opportunity cost of capital)

    for _ in range(8):
        swa.record_fee_burn(h1, 12_000.0)
        # Attacker burns 12k FIL/period (well inside 4% budget ~30.7k FIL) under burn-anchored signals
        wash_burn = 12_000.0 if signal_name in ("pure_fee_burn", "weir_ba_flf") else 0.0
        if wash_burn > 0:
            swa.record_fee_burn(att, wash_burn)
        att_cost += wash_burn + 120_000.0 * borrow_rate_per_period

        swa.execute_reweight(ep)
        payouts = _advance_and_allocate(swa, ep + SWA_TIMELOCK_EPOCHS)
        att_rev += payouts.get(att, 0.0)
        h_pay = payouts.get(h1, 0.0)
        hon_rev += h_pay
        if h_pay <= 1.0:
            hon_zeros += 1
        ep += DEFAULT_REWEIGHT_EPOCHS

    roi = ((att_rev - att_cost) / max(1.0, att_cost)) * 100.0
    return AttackOutcome(
        attack="1_wash_trading",
        signal=signal_name,
        attacker_cost_fil=round(att_cost, 1),
        attacker_revenue_fil=round(att_rev, 1),
        attacker_roi_pct=round(roi, 1),
        honest_revenue_fil=round(hon_rev, 1),
        honest_zero_periods=hon_zeros,
        burned_to_f099_fil=round(swa.ledger.total_burned / DENOM, 1),
        passed_defense=(roi < 0.0),
        note="Strictly negative ROI requires burn-anchor k < 1.0",
    )


def run_attack_2_negative_ema_death_spiral(signal_name: str) -> AttackOutcome:
    """Attack 2: Bittensor Spec 440 Negative-EMA Griefing (whale dumps 300k FIL out of honest H1)."""
    swa = _make_swa(signal_name)
    ep = ACTIVATION_EPOCH + 2 * 262_974 + 10_000
    h1 = swa.open_stream("honest_victim", ep, burn_paid_fil=500.0, bond_paid_fil=1_000.0)
    ep += 10
    h2 = swa.open_stream("honest_peer", ep, burn_paid_fil=1_000.0, bond_paid_fil=1_000.0)
    ep += SWA_TIMELOCK_EPOCHS + 100

    swa.lock_fil("honest_victim", h1, 100_000.0, ep, duration_epochs=20 * DEFAULT_REWEIGHT_EPOCHS)
    swa.lock_fil("honest_peer", h2, 100_000.0, ep, duration_epochs=20 * DEFAULT_REWEIGHT_EPOCHS)

    hon_rev = 0.0
    hon_zeros = 0
    grief_cost = 0.0

    for period in range(10):
        # Whale pumps H1 in period 1, then abruptly withdraws 300k FIL in period 3
        if period == 1:
            swa.lock_fil("whale_griefer", h1, 300_000.0, ep, duration_epochs=2 * DEFAULT_REWEIGHT_EPOCHS)
            grief_cost += 300_000.0 * 0.008  # 28-day capital cost
        swa.unlock_expired(ep)

        swa.record_fee_burn(h1, 10_000.0)
        swa.record_fee_burn(h2, 10_000.0)
        swa.execute_reweight(ep)
        payouts = _advance_and_allocate(swa, ep + SWA_TIMELOCK_EPOCHS)
        if period >= 3:
            h1_pay = payouts.get(h1, 0.0)
            hon_rev += h1_pay
            if h1_pay <= 1.0:
                hon_zeros += 1
        ep += DEFAULT_REWEIGHT_EPOCHS

    # Defense passes only if honest victim suffers 0 zero-emission death-spiral periods post-dump
    return AttackOutcome(
        attack="2_negative_ema_griefing",
        signal=signal_name,
        attacker_cost_fil=round(grief_cost, 1),
        attacker_revenue_fil=0.0,
        attacker_roi_pct=-100.0 if hon_zeros == 0 else 100.0,  # +100% indicates griefing succeeded
        honest_revenue_fil=round(hon_rev, 1),
        honest_zero_periods=hon_zeros,
        burned_to_f099_fil=round(swa.ledger.total_burned / DENOM, 1),
        passed_defense=(hon_zeros == 0 and hon_rev > 10_000.0),
        note=f"Honest victim starved for {hon_zeros}/7 post-dump periods",
    )


def run_attack_3_flash_lock(signal_name: str) -> AttackOutcome:
    """Attack 3: Flash-Lock / Timelock Boundary Front-Running (500k FIL locked 2 days across snapshot)."""
    swa = _make_swa(signal_name)
    ep = ACTIVATION_EPOCH + 2 * 262_974 + 10_000
    h1 = swa.open_stream("honest_1", ep, burn_paid_fil=500.0, bond_paid_fil=1_000.0)
    ep += 10
    att = swa.open_stream("flash_attacker", ep, burn_paid_fil=1_000.0, bond_paid_fil=1_000.0)
    ep += SWA_TIMELOCK_EPOCHS + 100

    swa.lock_fil("honest_1", h1, 100_000.0, ep, duration_epochs=20 * DEFAULT_REWEIGHT_EPOCHS)

    att_cost = 1_000.0
    att_rev = 0.0
    hon_rev = 0.0
    rejected_count = 0

    for _ in range(6):
        swa.record_fee_burn(h1, 10_000.0)
        # Try a 2-day flash lock across snapshot (2 * 2880 epochs < 14d min_lock)
        try:
            swa.lock_fil("flash_attacker", att, 500_000.0, ep, duration_epochs=2 * EPOCHS_PER_DAY)
            att_cost += 500_000.0 * 0.001  # 0.1% 2-day flash borrow cost = 500 FIL
        except WeirError:
            rejected_count += 1

        swa.execute_reweight(ep)
        # Unlock right after snapshot (during 7-day timelock hold!)
        swa.unlock_expired(ep + 2 * EPOCHS_PER_DAY + 1)
        payouts = _advance_and_allocate(swa, ep + SWA_TIMELOCK_EPOCHS)
        att_rev += payouts.get(att, 0.0)
        hon_rev += payouts.get(h1, 0.0)
        ep += DEFAULT_REWEIGHT_EPOCHS

    roi = ((att_rev - att_cost) / max(1.0, att_cost)) * 100.0
    return AttackOutcome(
        attack="3_flash_lock_frontrun",
        signal=signal_name,
        attacker_cost_fil=round(att_cost, 1),
        attacker_revenue_fil=round(att_rev, 1),
        attacker_roi_pct=round(roi, 1),
        honest_revenue_fil=round(hon_rev, 1),
        honest_zero_periods=0,
        burned_to_f099_fil=round(swa.ledger.total_burned / DENOM, 1),
        passed_defense=(roi < 0.0),
        note=f"Flash locks rejected on-chain: {rejected_count}/6",
    )


def run_attack_4_sybil_slot_squatting(signal_name: str) -> AttackOutcome:
    """Attack 4: Sybil Flooding (attacker opens all 4 auto-slots back-to-back with 0 real fees)."""
    swa = _make_swa(signal_name)
    ep = ACTIVATION_EPOCH + 2 * 262_974 + 10_000

    sybils: List[int] = []
    att_cost = 0.0
    for i in range(4):
        req = swa.current_registration_burn(ep)
        sid = swa.open_stream(f"sybil_{i}", ep, burn_paid_fil=req, bond_paid_fil=1_000.0)
        sybils.append(sid)
        att_cost += req
        ep += 5  # Back-to-back burst triggers dynamic burn doubling: 500 + 1000 + 2000 + 4000 = 7,500 FIL

    ep += SWA_TIMELOCK_EPOCHS + 100
    for sid in sybils:
        swa.lock_fil("sybil_whale", sid, 25_000.0, ep, duration_epochs=20 * DEFAULT_REWEIGHT_EPOCHS)

    att_rev = 0.0
    for _ in range(6):
        att_cost += 100_000.0 * 0.004  # Capital cost on 100k locked FIL
        swa.execute_reweight(ep)
        payouts = _advance_and_allocate(swa, ep + SWA_TIMELOCK_EPOCHS)
        att_rev += sum(payouts.get(sid, 0.0) for sid in sybils)
        ep += DEFAULT_REWEIGHT_EPOCHS

    roi = ((att_rev - att_cost) / max(1.0, att_cost)) * 100.0
    return AttackOutcome(
        attack="4_sybil_slot_squat",
        signal=signal_name,
        attacker_cost_fil=round(att_cost, 1),
        attacker_revenue_fil=round(att_rev, 1),
        attacker_roi_pct=round(roi, 1),
        honest_revenue_fil=0.0,
        honest_zero_periods=0,
        burned_to_f099_fil=round(swa.ledger.total_burned / DENOM, 1),
        passed_defense=(roi < 0.0),
        note=f"Dynamic reg burn totaled {swa.total_reg_burned_fil:.0f} FIL",
    )


def run_attack_5_cartel_bribery(signal_name: str) -> AttackOutcome:
    """Attack 5: Cartel Staking & Vote Bribery (cartel controls 75% of lock weight with tiny 2k real fees)."""
    swa = _make_swa(signal_name)
    ep = ACTIVATION_EPOCH + 2 * 262_974 + 10_000
    h1 = swa.open_stream("honest_1", ep, burn_paid_fil=500.0, bond_paid_fil=1_000.0)
    ep += 10
    cartel = swa.open_stream("cartel", ep, burn_paid_fil=1_000.0, bond_paid_fil=1_000.0)
    ep += SWA_TIMELOCK_EPOCHS + 100

    swa.lock_fil("honest_1", h1, 200_000.0, ep, duration_epochs=20 * DEFAULT_REWEIGHT_EPOCHS)
    swa.lock_fil("cartel_bribers", cartel, 600_000.0, ep, duration_epochs=20 * DEFAULT_REWEIGHT_EPOCHS)

    att_cost = 1_000.0
    att_rev = 0.0
    hon_rev = 0.0

    for _ in range(8):
        swa.record_fee_burn(h1, 20_000.0)
        swa.record_fee_burn(cartel, 2_000.0)  # Minimal genuine usage
        # Bribe cost: 0.8% per period to rent 600k FIL lock weight = 4,800 FIL/period + 2,000 burn
        att_cost += 4_800.0 + 2_000.0

        swa.execute_reweight(ep)
        payouts = _advance_and_allocate(swa, ep + SWA_TIMELOCK_EPOCHS)
        att_rev += payouts.get(cartel, 0.0)
        hon_rev += payouts.get(h1, 0.0)
        ep += DEFAULT_REWEIGHT_EPOCHS

    roi = ((att_rev - att_cost) / max(1.0, att_cost)) * 100.0
    return AttackOutcome(
        attack="5_cartel_bribery",
        signal=signal_name,
        attacker_cost_fil=round(att_cost, 1),
        attacker_revenue_fil=round(att_rev, 1),
        attacker_roi_pct=round(roi, 1),
        honest_revenue_fil=round(hon_rev, 1),
        honest_zero_periods=0,
        burned_to_f099_fil=round(swa.ledger.total_burned / DENOM, 1),
        passed_defense=(roi < 0.0),
        note="Burn-anchor caps cartel to 0.85x real fees regardless of 75% lock share",
    )


def run_attack_6_cold_start_honest(signal_name: str) -> AttackOutcome:
    """Scenario 6: Honest Cold-Start Builder Survival (0 fees in P1-P2, ramping to 15k FIL by P6)."""
    swa = _make_swa(signal_name)
    ep = ACTIVATION_EPOCH + 2 * 262_974 + 10_000
    new_stream = swa.open_stream("honest_builder", ep, burn_paid_fil=500.0, bond_paid_fil=1_000.0)
    ep += SWA_TIMELOCK_EPOCHS + 100

    swa.lock_fil("early_supporters", new_stream, 120_000.0, ep, duration_epochs=20 * DEFAULT_REWEIGHT_EPOCHS)

    fee_ramp = [0.0, 0.0, 2_000.0, 6_000.0, 10_000.0, 15_000.0]
    early_rev = 0.0
    total_rev = 0.0
    zero_periods = 0

    for idx, fees in enumerate(fee_ramp):
        if fees > 0:
            swa.record_fee_burn(new_stream, fees)
        swa.execute_reweight(ep)
        payouts = _advance_and_allocate(swa, ep + SWA_TIMELOCK_EPOCHS)
        pay = payouts.get(new_stream, 0.0)
        total_rev += pay
        if idx < 2:
            early_rev += pay
        if pay <= 1.0:
            zero_periods += 1
        ep += DEFAULT_REWEIGHT_EPOCHS

    # Passes if new honest stream is NOT starved to 0 during P1-P2 AND never exceeds safe bootstrap
    return AttackOutcome(
        attack="6_cold_start_survival",
        signal=signal_name,
        attacker_cost_fil=500.0,
        attacker_revenue_fil=round(early_rev, 1),
        attacker_roi_pct=round(((early_rev - 500.0) / 500.0) * 100.0, 1),
        honest_revenue_fil=round(total_rev, 1),
        honest_zero_periods=zero_periods,
        burned_to_f099_fil=round(swa.ledger.total_burned / DENOM, 1),
        passed_defense=(zero_periods == 0 and early_rev <= 250.0),  # Positive early support, <= 40% burn (anti-Sybil)
        note=f"P1-P2 bootstrap={early_rev:.1f} FIL, zero_periods={zero_periods}/6",
    )


def run_all_attacks() -> List[AttackOutcome]:
    runners = [
        run_attack_1_wash_trading,
        run_attack_2_negative_ema_death_spiral,
        run_attack_3_flash_lock,
        run_attack_4_sybil_slot_squatting,
        run_attack_5_cartel_bribery,
        run_attack_6_cold_start_honest,
    ]
    out: List[AttackOutcome] = []
    for fn in runners:
        for sig in SIGNALS:
            out.append(fn(sig))
    return out


def run_parameter_sweep() -> List[Dict[str, float]]:
    """Sweep Weir burn multiple k and bootstrap fraction inside unconstrained budget to map exact safety boundary."""
    rows: List[Dict[str, float]] = []
    for k in (0.60, 0.75, 0.85, 0.95, 1.15, 1.40):
        for boot in (0.0, 0.25, 0.40, 1.50):
            params = SignalParams(burn_multiple_k=k, bootstrap_fraction=boot, alpha_burn=0.80)
            # Wash test: burn 8k FIL/period with large lock so lock-share does not bind before burn-cap
            swa_w = _make_swa("weir_ba_flf", signal_params=params, ramp_epochs=0)
            ep = ACTIVATION_EPOCH + 2 * 262_974 + 10_000
            att = swa_w.open_stream("a", ep, 500.0, 1_000.0)
            ep += SWA_TIMELOCK_EPOCHS + 100
            swa_w.lock_fil("a", att, 1_000_000.0, ep, 20 * DEFAULT_REWEIGHT_EPOCHS)
            cost = 500.0
            rev = 0.0
            for _ in range(10):
                swa_w.record_fee_burn(att, 8_000.0)
                cost += 8_000.0 + 200.0  # Burn + low 0.02% financing
                swa_w.execute_reweight(ep)
                rev += _advance_and_allocate(swa_w, ep + SWA_TIMELOCK_EPOCHS).get(att, 0.0)
                ep += DEFAULT_REWEIGHT_EPOCHS
            wash_roi = ((rev - cost) / cost) * 100.0

            # Sybil test: 4 streams opened back-to-back with 0 real fees
            swa_s = _make_swa("weir_ba_flf", signal_params=params, ramp_epochs=0)
            ep = ACTIVATION_EPOCH + 2 * 262_974 + 10_000
            sids = []
            scost = 0.0
            for i in range(4):
                rb = swa_s.current_registration_burn(ep)
                sids.append(swa_s.open_stream(f"s{i}", ep, rb, 1_000.0))
                scost += rb
                ep += 5
            ep += SWA_TIMELOCK_EPOCHS + 100
            for sid in sids:
                swa_s.lock_fil("sw", sid, 250_000.0, ep, 20 * DEFAULT_REWEIGHT_EPOCHS)
            srev = 0.0
            for _ in range(6):
                scost += 100.0
                swa_s.execute_reweight(ep)
                p = _advance_and_allocate(swa_s, ep + SWA_TIMELOCK_EPOCHS)
                srev += sum(p.get(sid, 0.0) for sid in sids)
                ep += DEFAULT_REWEIGHT_EPOCHS
            sybil_roi = ((srev - scost) / scost) * 100.0

            rows.append(
                {
                    "k_burn_multiple": k,
                    "bootstrap_fraction": boot,
                    "wash_attacker_roi_pct": round(wash_roi, 2),
                    "sybil_attacker_roi_pct": round(sybil_roi, 2),
                    "safe_region": 1.0 if (wash_roi < 0.0 and sybil_roi < 0.0) else 0.0,
                }
            )
    return rows


def export_results(results_dir: Path) -> Tuple[List[AttackOutcome], List[Dict[str, float]]]:
    results_dir.mkdir(parents=True, exist_ok=True)
    attacks = run_all_attacks()
    budgets = standard_budget_scenarios(12)
    sweep = run_parameter_sweep()

    # 1. Write CSVs
    with (results_dir / "attack_comparison.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "attack", "signal", "attacker_cost_fil", "attacker_revenue_fil",
            "attacker_roi_pct", "honest_revenue_fil", "honest_zero_periods",
            "burned_to_f099_fil", "passed_defense", "note",
        ])
        for a in attacks:
            w.writerow([
                a.attack, a.signal, a.attacker_cost_fil, a.attacker_revenue_fil,
                a.attacker_roi_pct, a.honest_revenue_fil, a.honest_zero_periods,
                a.burned_to_f099_fil, a.passed_defense, a.note,
            ])

    with (results_dir / "budget_regimes.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "scenario", "quarter", "gate_passed", "steps_after",
            "w1_start_pct", "w1_end_pct", "w2_pct",
            "burn_residual_min_pct", "burn_residual_max_pct",
            "regime_a_usable_pct", "regime_b_usable_pct",
        ])
        for b in budgets:
            w.writerow([
                b.scenario, b.quarter, b.gate_passed, b.steps_after,
                b.w1_start_pct, b.w1_end_pct, b.w2_pct,
                b.burn_residual_min_pct, b.burn_residual_max_pct,
                b.regime_a_usable_pct, b.regime_b_usable_pct,
            ])

    with (results_dir / "parameter_sweep.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(sweep[0].keys()))
        w.writeheader()
        w.writerows(sweep)

    # 2. Generate SVG Charts
    _plot_attack_matrix(attacks, results_dir / "attack_matrix.svg")
    _plot_budget_regimes(budgets, results_dir / "budget_regimes.svg")
    return attacks, sweep


def _plot_attack_matrix(attacks: List[AttackOutcome], out_path: Path) -> None:
    attack_names = [
        ("1_wash_trading", "1. Wash-Trading"),
        ("2_negative_ema_griefing", "2. Neg-EMA Spiral\n(Taoflow Bug)"),
        ("3_flash_lock_frontrun", "3. Flash-Lock\n(7d Hold)"),
        ("4_sybil_slot_squat", "4. Sybil 4-Slot\nSquatting"),
        ("5_cartel_bribery", "5. 75% Cartel\nBribery"),
        ("6_cold_start_survival", "6. Honest Cold-\nStart Survival"),
    ]
    lookup = {(a.attack, a.signal): a for a in attacks}
    grid = np.zeros((len(attack_names), len(SIGNALS)))
    labels = [["" for _ in SIGNALS] for _ in attack_names]

    for r, (ak, _) in enumerate(attack_names):
        for c, sig in enumerate(SIGNALS):
            item = lookup[(ak, sig)]
            grid[r, c] = 1.0 if item.passed_defense else 0.0
            if ak == "2_negative_ema_griefing":
                labels[r][c] = f"{'PASS' if item.passed_defense else 'FAIL'}\n({item.honest_zero_periods}/7 dead)"
            elif ak == "6_cold_start_survival":
                labels[r][c] = f"{'PASS' if item.passed_defense else 'FAIL'}\n({item.honest_zero_periods}/6 zero)"
            else:
                labels[r][c] = f"{'PASS' if item.passed_defense else 'FAIL'}\n(ROI {item.attacker_roi_pct:+.0f}%)"

    fig, ax = plt.subplots(figsize=(10.5, 5.4))
    cmap = matplotlib.colors.ListedColormap(["#f8d7da", "#d1e7dd"])
    ax.imshow(grid, cmap=cmap, aspect="auto", vmin=0, vmax=1)

    ax.set_xticks(range(len(SIGNALS)))
    ax.set_xticklabels([SIGNAL_LABELS[s] for s in SIGNALS], fontsize=9.5, fontweight="bold")
    ax.set_yticks(range(len(attack_names)))
    ax.set_yticklabels([lbl for _, lbl in attack_names], fontsize=9.5, fontweight="bold")

    for r in range(len(attack_names)):
        for c in range(len(SIGNALS)):
            color = "#0f5132" if grid[r, c] == 1.0 else "#842029"
            ax.text(c, r, labels[r][c], ha="center", va="center", color=color, fontsize=8.5, fontweight="bold")

    ax.set_title("Weir vs. Baseline Signal Families Across 6 Adversarial Scenarios (Exact f02 Rules)", fontsize=12, fontweight="bold", pad=14)
    ax.set_xticks(np.arange(-0.5, len(SIGNALS), 1), minor=True)
    ax.set_yticks(np.arange(-0.5, len(attack_names), 1), minor=True)
    ax.grid(which="minor", color="#ffffff", linestyle="-", linewidth=2)
    ax.tick_params(which="minor", bottom=False, left=False)
    fig.tight_layout()
    fig.savefig(out_path, format="svg")
    plt.close(fig)


def _plot_budget_regimes(budgets, out_path: Path) -> None:
    scenarios = [
        ("all_gates_pass", "All Gates Pass (Burn-Residual Paradox)"),
        ("every_other_gate", "Every Other Gate Passes"),
        ("no_gates_pass", "No Gates Pass"),
    ]
    fig, axes = plt.subplots(1, 3, figsize=(13.5, 4.0), sharey=True)
    for ax, (key, title) in zip(axes, scenarios):
        sub = [b for b in budgets if b.scenario == key]
        qs = [b.quarter for b in sub]
        ax.plot(qs, [b.burn_residual_max_pct for b in sub], "--", color="#6c757d", label="Raw burn residual (max)")
        ax.plot(qs, [b.regime_a_usable_pct for b in sub], "-o", color="#dc3545", linewidth=2, label="Regime A (pure residual)")
        ax.plot(qs, [b.regime_b_usable_pct for b in sub], "-s", color="#198754", linewidth=2, label="Regime B (4pp carve-out)")
        ax.set_title(title, fontsize=10, fontweight="bold")
        ax.set_xlabel("Solstice Quarter")
        ax.set_xticks(qs)
        ax.grid(True, alpha=0.25)
    axes[0].set_ylabel("Usable Auto-Stream Budget (% of Block Reward)")
    axes[0].legend(fontsize=8, loc="upper left")
    fig.suptitle("FIP-0118 Headroom: Regime A Starves at 0% When Filecoin Succeeds; Regime B Preserves Sandbox", fontsize=11.5, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_path, format="svg")
    plt.close(fig)
