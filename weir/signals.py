"""Five weight-signal families compared head-to-head in the Weir simulator.

1. dtao_price_ema:   Bittensor v1 dTAO analogue (AMM alpha-price EMA).
2. taoflow_net_flow: Bittensor Nov 2025 Taoflow analogue (unfloored net-flow EMA,
                     reproducing the real Spec 440 negative-EMA death spiral).
3. vefil_gauge:      Time-locked veFIL gauge voting (vulnerable to bribe/cartel capture).
4. pure_fee_burn:    Strict fee-burn indexed (k * EMA(burn) / M_period; stops wash trading
                     but starves honest cold-start networks).
5. weir_ba_flf:      Proposed Weir Burn-Anchored Floored Lock-Flow hybrid:
                     - Zero-floored net-flow EMA + stock-retention term (no death spiral)
                     - Mandatory min_lock >= 2 * HOLD (kills flash-locking)
                     - Hard burn-anchor cap k <= 0.85 + bounded reg-burn bootstrap (kills wash & cartel)
                     - Per-stream cap w_max + clamped linear ramp delta_max + exact integer floor scaling.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

from .constants import (
    DEFAULT_BOOTSTRAP_FRACTION,
    DEFAULT_BURN_MULTIPLE_K,
    DEFAULT_DELTA_MAX,
    DEFAULT_STREAM_CAP,
    DENOM,
)


@dataclass
class StreamSignalState:
    stream_id: int
    age_periods: int = 0
    immunity_periods: int = 6  # ~90 days at 14-day periods
    init_reg_burn_fil: float = 500.0
    active_locked_fil: float = 0.0
    eligible_locked_fil: float = 0.0  # Locked with duration >= min_lock
    net_flow_fil: float = 0.0
    eligible_net_flow_fil: float = 0.0
    fee_burn_fil: float = 0.0
    # Internal EMAs
    amm_price_ema: float = 1.0
    unfloored_flow_ema: float = 0.0
    floored_flow_ema: float = 0.0
    burn_ema: float = 0.0
    bootstrap_used_fil: float = 0.0
    current_weight: int = 0


@dataclass
class SignalParams:
    alpha_flow: float = 0.25         # ~38-day half-life at 14-day ticks
    alpha_burn: float = 0.35
    alpha_price: float = 0.30
    stock_retention_beta: float = 0.15
    burn_multiple_k: float = DEFAULT_BURN_MULTIPLE_K
    bootstrap_fraction: float = DEFAULT_BOOTSTRAP_FRACTION
    virtual_sink_fil: float = 25_000.0  # Prevents trivial lock claiming 100% of budget
    stream_cap: int = DEFAULT_STREAM_CAP
    delta_max: int = DEFAULT_DELTA_MAX
    amm_base_liquidity: float = 40_000.0


def _scale_to_budget_int(raw_weights: Dict[int, int], budget: int) -> Dict[int, int]:
    """Exact integer floor scaling guaranteeing sum(weights) <= budget (remainder burns to f099)."""
    if budget <= 0 or not raw_weights:
        return {sid: 0 for sid in raw_weights}
    total = sum(raw_weights.values())
    if total <= budget:
        return dict(raw_weights)
    if total == 0:
        return {sid: 0 for sid in raw_weights}
    return {sid: (w * budget) // total for sid, w in raw_weights.items()}


def step_signal_weights(
    signal_name: str,
    states: List[StreamSignalState],
    budget: int,
    period_issuance_fil: float,
    params: SignalParams,
) -> Dict[int, int]:
    """Advance EMAs by one reweight period and compute exact 1e18 integer target weights."""
    if not states or budget <= 0:
        return {s.stream_id: 0 for s in states}

    raw_float_scores: Dict[int, float] = {}

    if signal_name == "dtao_price_ema":
        # Bittensor v1 dTAO: constant-product pool price responds sharply to inflows on shallow liquidity
        for s in states:
            liq = max(5_000.0, params.amm_base_liquidity)
            # Spot price ratio grows quadratically with net buy pressure on thin pool
            spot_price = max(0.05, ((liq + max(0.0, s.active_locked_fil)) / liq) ** 1.35)
            s.amm_price_ema = params.alpha_price * spot_price + (1.0 - params.alpha_price) * s.amm_price_ema
            raw_float_scores[s.stream_id] = max(0.0, s.amm_price_ema)
        total_score = sum(raw_float_scores.values())
        if total_score <= 0:
            return {s.stream_id: 0 for s in states}
        targets = {
            s.stream_id: int(budget * (raw_float_scores[s.stream_id] / total_score))
            for s in states
        }
        return _scale_to_budget_int(targets, budget)

    if signal_name == "taoflow_net_flow":
        # Bittensor Nov 2025 Taoflow: unfloored EMA of net staking flows (alpha ~ 0.25)
        # Negative EMA gets clamped to 0 emission ONLY at output, leaving internal EMA deeply negative!
        for s in states:
            s.unfloored_flow_ema = (
                params.alpha_flow * s.net_flow_fil + (1.0 - params.alpha_flow) * s.unfloored_flow_ema
            )
            raw_float_scores[s.stream_id] = max(0.0, s.unfloored_flow_ema)
        total_score = sum(raw_float_scores.values())
        if total_score <= 0:
            return {s.stream_id: 0 for s in states}
        targets = {
            s.stream_id: int(budget * (raw_float_scores[s.stream_id] / total_score))
            for s in states
        }
        return _scale_to_budget_int(targets, budget)

    if signal_name == "vefil_gauge":
        # Time-locked gauge voting: proportional to total active locked capital (no burn anchor)
        for s in states:
            raw_float_scores[s.stream_id] = max(0.0, s.active_locked_fil)
        total_score = sum(raw_float_scores.values())
        if total_score <= 0:
            return {s.stream_id: 0 for s in states}
        targets = {
            s.stream_id: int(budget * (raw_float_scores[s.stream_id] / total_score))
            for s in states
        }
        return _scale_to_budget_int(targets, budget)

    if signal_name == "pure_fee_burn":
        # Pure fee-burn indexed: emission_i <= k * EMA(burn_i) with zero bootstrap allowance
        targets: Dict[int, int] = {}
        for s in states:
            s.burn_ema = params.alpha_burn * s.fee_burn_fil + (1.0 - params.alpha_burn) * s.burn_ema
            max_fil = params.burn_multiple_k * max(0.0, s.burn_ema)
            w = int((max_fil / period_issuance_fil) * DENOM) if period_issuance_fil > 0 else 0
            targets[s.stream_id] = min(w, params.stream_cap, budget)
        return _scale_to_budget_int(targets, budget)

    if signal_name == "weir_ba_flf":
        # Proposed Weir Burn-Anchored Floored Lock-Flow (BA-FLF)
        lock_scores: Dict[int, float] = {}
        for s in states:
            # 1. Zero-floored EMA on duration-eligible net flows (prevents Spec 440 negative death spiral)
            s.floored_flow_ema = max(
                0.0,
                params.alpha_flow * s.eligible_net_flow_fil
                + (1.0 - params.alpha_flow) * s.floored_flow_ema,
            )
            # 2. Stock-retention anchor prevents mature streams from dying when net inflows plateau
            lock_scores[s.stream_id] = s.floored_flow_ema + params.stock_retention_beta * max(
                0.0, s.eligible_locked_fil
            )
            # 3. Verified fee-burn EMA
            s.burn_ema = params.alpha_burn * s.fee_burn_fil + (1.0 - params.alpha_burn) * s.burn_ema

        denom_score = sum(lock_scores.values()) + params.virtual_sink_fil
        per_stream_cap = min(params.stream_cap, budget // 2 if len(states) >= 2 else budget)
        targets = {}

        for s in states:
            # Provisional share from floored lock-flow + stock retention
            w_lock = int(budget * (lock_scores[s.stream_id] / denom_score))

            # Decaying bootstrap allowance ONLY during immunity, strictly bounded by bootstrap_fraction * reg_burn
            remaining_boot = max(0.0, params.bootstrap_fraction * s.init_reg_burn_fil - s.bootstrap_used_fil)
            if s.age_periods < s.immunity_periods and remaining_boot > 0.0 and s.eligible_locked_fil > 0.0:
                decay = max(0.0, 1.0 - (s.age_periods / float(s.immunity_periods)))
                # Spread across immunity periods so single period cannot dump entire bootstrap
                period_boot = min(
                    remaining_boot,
                    (2.0 * params.bootstrap_fraction * s.init_reg_burn_fil / float(s.immunity_periods)) * decay,
                )
            else:
                period_boot = 0.0

            # Hard anti-wash-trading burn ceiling: k * burn_ema + bounded bootstrap
            max_fil = params.burn_multiple_k * max(0.0, s.burn_ema) + period_boot
            w_burn_cap = int((max_fil / period_issuance_fil) * DENOM) if period_issuance_fil > 0 else 0

            # Combine lock demand, burn anchor, and per-stream cap
            w_raw = min(w_lock, w_burn_cap, per_stream_cap)

            # Clamped rate limit (delta_max per 14-day period)
            lo = max(0, s.current_weight - params.delta_max)
            hi = s.current_weight + params.delta_max
            w_clamped = max(lo, min(hi, w_raw))
            targets[s.stream_id] = w_clamped

        scaled = _scale_to_budget_int(targets, budget)

        # Account for any bootstrap actually consumed above pure burn anchor
        for s in states:
            emitted_fil = (scaled[s.stream_id] / DENOM) * period_issuance_fil
            burn_backed = params.burn_multiple_k * max(0.0, s.burn_ema)
            if emitted_fil > burn_backed:
                s.bootstrap_used_fil += emitted_fil - burn_backed
            s.current_weight = scaled[s.stream_id]
        return scaled

    raise ValueError(f"Unknown signal family: {signal_name}")
