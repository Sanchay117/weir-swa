"""FIP-0118 headroom calculator and Weir Two-Regime Budget model.

Quantifies the Burn-Residual Paradox:
- Under Regime A (pure burn residual reserving 5pp for w2's next gate step),
  if Filecoin succeeds and every quarterly gate passes, usable automatic-stream
  headroom is 0.0% in EVERY quarter (Q1..Q12+).
- Under Regime B (burn residual + explicit governance Sandbox Carve-Out of c pp
  once w1+w2 approaches 100%), automatic streams retain guaranteed exploratory
  oxygen without ever blocking w2's volume gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence

from .constants import (
    ACTIVATION_EPOCH,
    DEFAULT_CARVEOUT_WEIGHT,
    DENOM,
    EPOCHS_PER_QUARTER,
    GATE_STEPS,
    W1_FLOOR,
    W1_SLOPE,
    W1_START,
    W2_BASE,
    W2_CAP,
    W2_START,
    W2_STEP,
)
from .f02_model import WeightRecord


def consensus_record(activation_epoch: int = ACTIVATION_EPOCH) -> WeightRecord:
    return WeightRecord(
        v_start=W1_START,
        slope=W1_SLOPE,
        t_start=activation_epoch,
        floor=W1_FLOOR,
        cap=W1_START,
    )


def service_weight_for_steps(steps: int, quarter: int, carveout: int = 0) -> int:
    """Exact w2 weight matching StreamWeightActor.sol line 82.

    Q1 starts at W2_START (5%), Q2 transitions to W2_BASE (10%), and each passed gate
    increments `steps` (0..7 -> 1..8) setting next = (old_steps + 3) * 5% up to W2_CAP - carveout.
    """
    cap = W2_CAP - carveout
    if quarter <= 1 and steps == 0:
        return min(W2_START, cap)
    if steps == 0:
        return min(W2_BASE, cap)
    return min((steps + 2) * W2_STEP, cap)


def reserved_w2_next_step(current_w2: int, steps: int, carveout: int = 0) -> int:
    """Upper bound on w2 including one reserved 5pp gate step so automatic streams never block w2."""
    cap = W2_CAP - carveout
    if steps >= GATE_STEPS or current_w2 >= cap:
        return min(current_w2, cap)
    return min(cap, max(current_w2, W2_BASE) + W2_STEP)


@dataclass(frozen=True)
class QuarterBudget:
    scenario: str
    quarter: int
    epoch_start: int
    epoch_end: int
    gate_passed: bool
    steps_after: int
    w1_start_pct: float
    w1_end_pct: float
    w2_pct: float
    burn_residual_min_pct: float
    burn_residual_max_pct: float
    regime_a_usable_pct: float  # Pure burn residual minus 5pp w2 reservation (rho=1.0)
    regime_b_usable_pct: float  # With governance 4pp sandbox carve-out once w1+w2 tightens


def compute_fip0118_schedule(
    scenario_name: str,
    gate_outcomes: Sequence[bool],
    carveout: int = DEFAULT_CARVEOUT_WEIGHT,
    rho: float = 0.80,
) -> List[QuarterBudget]:
    """Compute exact quarter-by-quarter FIP-0118 burn residual and usable Weir budgets."""
    w1_rec = consensus_record()
    rows: List[QuarterBudget] = []
    steps = 0

    for idx, passed in enumerate(gate_outcomes, start=1):
        ep_start = ACTIVATION_EPOCH + (idx - 1) * EPOCHS_PER_QUARTER
        ep_end = ACTIVATION_EPOCH + idx * EPOCHS_PER_QUARTER

        w1_start = w1_rec.evaluate(ep_start)
        w1_end = w1_rec.evaluate(ep_end)
        # Gate check happens after quarter close; during quarter idx, prior steps apply
        w2_now = service_weight_for_steps(steps, idx, carveout=0)
        w2_res_a = reserved_w2_next_step(w2_now, steps, carveout=0)

        # Conservative worst-case residual across the quarter occurs at ep_start (highest w1)
        res_min = max(0, DENOM - w1_start - w2_now)
        res_max = max(0, DENOM - w1_end - w2_now)

        # Regime A: zero f02 change, pure residual above w2_res_a
        usable_a = int(max(0, DENOM - w1_start - w2_res_a) * rho)

        # Regime B: governance trims w2 cap by `carveout` (e.g., 46% instead of 50%) -> guaranteed sandbox floor
        w2_now_b = service_weight_for_steps(steps, idx, carveout=carveout)
        w2_res_b = reserved_w2_next_step(w2_now_b, steps, carveout=carveout)
        usable_b = int(max(0, DENOM - w1_start - w2_res_b) * rho)
        # Once w1 drops enough for carve-out to exist cleanly, ensure floor up to carveout
        if idx >= 2 and (DENOM - w1_start - w2_now_b) >= carveout:
            usable_b = max(usable_b, min(carveout, max(0, DENOM - w1_start - w2_res_b)))

        if passed and steps < GATE_STEPS:
            steps += 1

        rows.append(
            QuarterBudget(
                scenario=scenario_name,
                quarter=idx,
                epoch_start=ep_start,
                epoch_end=ep_end,
                gate_passed=passed,
                steps_after=steps,
                w1_start_pct=round(w1_start / DENOM * 100.0, 3),
                w1_end_pct=round(w1_end / DENOM * 100.0, 3),
                w2_pct=round(w2_now / DENOM * 100.0, 3),
                burn_residual_min_pct=round(res_min / DENOM * 100.0, 3),
                burn_residual_max_pct=round(res_max / DENOM * 100.0, 3),
                regime_a_usable_pct=round(usable_a / DENOM * 100.0, 3),
                regime_b_usable_pct=round(usable_b / DENOM * 100.0, 3),
            )
        )

    return rows


def standard_budget_scenarios(quarters: int = 12) -> List[QuarterBudget]:
    all_pass = compute_fip0118_schedule("all_gates_pass", [True] * quarters)
    alternating = compute_fip0118_schedule(
        "every_other_gate", [i % 2 == 1 for i in range(quarters)]
    )
    none_pass = compute_fip0118_schedule("no_gates_pass", [False] * quarters)
    return all_pass + alternating + none_pass
