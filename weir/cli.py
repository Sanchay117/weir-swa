"""Reproducible CLI runner for Weir constraint verification, attacks, and CSV/SVG generation."""

from __future__ import annotations

import argparse
from pathlib import Path

from .sim import SIGNAL_LABELS, SIGNALS, export_results


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Weir RFP 5 simulations and export results.")
    parser.add_argument("--out", type=Path, default=Path("results"), help="Output directory for CSV/SVG files")
    args = parser.parse_args()

    attacks, sweep = export_results(args.out)

    print("\n=== Weir RFP 5 Adversarial Matrix (Exact f02 Schedule Enforcement) ===")
    header = f"{'Scenario':<26} | " + " | ".join(f"{SIGNAL_LABELS[s]:<18}" for s in SIGNALS)
    print(header)
    print("-" * len(header))

    by_attack = {}
    for a in attacks:
        by_attack.setdefault(a.attack, {})[a.signal] = a

    for attack_name, row in by_attack.items():
        cells = []
        for s in SIGNALS:
            item = row[s]
            tag = "PASS" if item.passed_defense else "FAIL"
            if attack_name == "2_negative_ema_griefing":
                cells.append(f"{tag} ({item.honest_zero_periods}/7 dead)".ljust(18))
            elif attack_name == "6_cold_start_survival":
                cells.append(f"{tag} ({item.honest_zero_periods}/6 zero)".ljust(18))
            else:
                cells.append(f"{tag} ({item.attacker_roi_pct:+.0f}%)".ljust(18))
        print(f"{attack_name:<26} | " + " | ".join(cells))

    safe_pts = sum(1 for r in sweep if r["safe_region"] == 1.0)
    print(f"\nParameter sweep safe region: {safe_pts}/{len(sweep)} (k, bootstrap) pairs strictly negative-EV for wash + Sybil.")
    print(f"Exported CSVs and SVGs to: {args.out.resolve()}")


if __name__ == "__main__":
    main()
