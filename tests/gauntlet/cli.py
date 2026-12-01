"""CLI entrypoint for Sunday Gauntlet v2."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import List, Optional

from .runner import get_registered_scenarios, run_gauntlet


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run Sunday Gauntlet v2 full-system benchmark")
    parser.add_argument("--scenarios", nargs="*", help="Specific scenario IDs to run")
    parser.add_argument("--repeats", type=int, default=None, help="Override repeat count N")
    parser.add_argument("--seed", type=int, default=20261128, help="Base deterministic seed")
    parser.add_argument("--pool", choices=["public", "held_out"], default="public", help="Task pool")
    parser.add_argument("--held-out-dir", type=Path, default=None, help="External held-out pool directory")
    parser.add_argument("--output-dir", type=Path, default=Path("reports/gauntlet"), help="Report output directory")
    parser.add_argument("--keep-artifacts", action="store_true", help="Preserve isolated temp workspaces")
    parser.add_argument("--mode", choices=["local", "auto"], default="local", help="Sunday operating mode")
    parser.add_argument("--list", action="store_true", help="List available scenarios and exit")
    args = parser.parse_args(argv)

    if args.list:
        for s in get_registered_scenarios():
            print(f"{s.spec.id} ({s.spec.level.value}): {s.spec.title}")
        return 0

    report = asyncio.run(
        run_gauntlet(
            scenario_ids=args.scenarios,
            repeats=args.repeats,
            base_seed=args.seed,
            pool=args.pool,
            held_out_dir=args.held_out_dir,
            output_dir=args.output_dir,
            keep_artifacts=args.keep_artifacts,
            operating_mode=args.mode,
        )
    )
    for mode, ts in report.tier_summaries.items():
        avg = f"{ts.scored_average:.2f}/100" if ts.scored_average is not None else "N/A"
        print(f"Tier [{mode}]: {ts.status_counts} | Scored Mean: {avg}")
    print(f"Status Counts: {report.status_counts}")
    print(f"Report written to: {args.output_dir / 'gauntlet_report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
