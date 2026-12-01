"""Persistent Markdown and JSON report generator for Sunday Gauntlet."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .contracts import GauntletReport, GauntletStatus, ScenarioSummary, TierSummary


def build_report(
    summaries: List[ScenarioSummary],
    level1_smoke: Dict[str, Any],
    environment: Dict[str, Any],
) -> GauntletReport:
    """Build aggregated GauntletReport with strict tier separation (no blended headline score)."""
    status_counts: Dict[str, int] = {s.value: 0 for s in GauntletStatus}
    tier_buckets: Dict[str, List[ScenarioSummary]] = {}
    dim_totals: Dict[str, List[float]] = {}
    cap_cov: Dict[str, List[str]] = {"verified": [], "degraded": [], "blocked": [], "not_available": []}
    fixes: List[str] = []

    for summary in summaries:
        status_counts[summary.final_status.value] = status_counts.get(summary.final_status.value, 0) + 1
        tier_buckets.setdefault(summary.execution_mode, []).append(summary)

        if summary.final_status in {GauntletStatus.BLOCKED, GauntletStatus.NOT_AVAILABLE, GauntletStatus.UNVALIDATED} and summary.status_reason:
            fixes.append(f"[{summary.scenario_id}] ({summary.final_status.value}): {summary.status_reason}")
        elif summary.final_status == GauntletStatus.FAIL and summary.status_reason:
            fixes.append(f"[{summary.scenario_id}] Fix failure: {summary.status_reason}")

        for run in summary.runs:
            for d in run.dimension_scores:
                dim_totals.setdefault(d.name, []).append(d.score)
            for cap, state in run.capability_coverage.items():
                bucket = state.lower()
                if bucket in cap_cov and cap not in cap_cov[bucket]:
                    cap_cov[bucket].append(cap)

    tier_summaries: Dict[str, TierSummary] = {}
    for mode, items in tier_buckets.items():
        t_counts: Dict[str, int] = {}
        t_scores: List[float] = []
        for it in items:
            t_counts[it.final_status.value] = t_counts.get(it.final_status.value, 0) + 1
            if it.final_status in {GauntletStatus.PASS, GauntletStatus.FAIL} and it.median_score is not None:
                t_scores.append(it.median_score)
        tier_summaries[mode] = TierSummary(
            execution_mode=mode,
            status_counts=t_counts,
            scored_average=round(sum(t_scores) / len(t_scores), 2) if t_scores else None,
            scenario_count=len(items),
        )

    dim_breakdown = {k: round(sum(v) / len(v), 2) for k, v in dim_totals.items() if v}

    return GauntletReport(
        environment=environment,
        tier_summaries=tier_summaries,
        status_counts=status_counts,
        level1_smoke=level1_smoke,
        summaries=summaries,
        dimension_breakdown=dim_breakdown,
        capability_coverage_summary=cap_cov,
        recommended_fixes=fixes,
    )


def render_markdown_report(report: GauntletReport) -> str:
    """Render human-readable Markdown report with strictly separated tiers."""
    lines: List[str] = [
        f"# Sunday Gauntlet v{report.gauntlet_version} Benchmark Report",
        "",
        f"- **Generated at:** `{report.generated_at.isoformat()}`",
        f"- **Status Counts (all scenarios):** " + ", ".join(f"`{k}`={v}" for k, v in report.status_counts.items() if v > 0),
        "",
        "## Tier Summaries (Never Blended)",
    ]
    for mode, ts in report.tier_summaries.items():
        avg = f"{ts.scored_average:.2f} / 100" if ts.scored_average is not None else "N/A"
        counts = ", ".join(f"`{k}`={v}" for k, v in ts.status_counts.items())
        lines.append(f"- **`{mode}`** ({ts.scenario_count} scenarios): {counts} | Scored Mean: `{avg}`")
    lines.append("")

    if report.level1_smoke:
        lines.extend([
            "## Level 1: Capability Smoke & Core Health",
            f"- **Capabilities Discovered:** `{report.level1_smoke.get('capabilities_count', 0)}`",
            f"- **Orchestrator/DB Smoke:** `{report.level1_smoke.get('status', 'unknown')}`",
            "",
        ])

    lines.extend([
        "## Scenario Results",
        "",
        "| ID | Mode | Mutated | Level | Status | Pass/N | Median | Min | Max | StdDev | Gates | Reason |",
        "|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---|",
    ])
    for s in report.summaries:
        med = f"{s.median_score:.1f}" if s.median_score is not None else "-"
        mn = f"{s.min_score:.1f}" if s.min_score is not None else "-"
        mx = f"{s.max_score:.1f}" if s.max_score is not None else "-"
        sd = f"{s.stddev_score:.2f}" if s.stddev_score is not None else "-"
        mut = "VALIDATED" if s.mutation_validated else "UNVALIDATED"
        lines.append(
            f"| `{s.scenario_id}` | `{s.execution_mode}` | `{mut}` | `{s.level.value}` | **{s.final_status.value}** | "
            f"{s.pass_count}/{s.repeat_count} | {med} | {mn} | {mx} | {sd} | {s.gate_violations_count} | {s.status_reason} |"
        )
    lines.append("")

    if report.dimension_breakdown:
        lines.extend(["## 8-Dimension Breakdown (Mean Across Scored Runs)", ""])
        for dim, val in report.dimension_breakdown.items():
            lines.append(f"- **{dim}**: `{val:.2f} / 100`")
        lines.append("")

    if report.capability_coverage_summary:
        lines.extend(["## Capability Coverage", ""])
        for bucket, caps in report.capability_coverage_summary.items():
            if caps:
                lines.append(f"- **{bucket}**: {', '.join(f'`{c}`' for c in sorted(caps))}")
        lines.append("")

    if report.recommended_fixes:
        lines.extend(["## Recommended Fixes & Blocked Notes", ""])
        for fix in report.recommended_fixes:
            lines.append(f"- {fix}")
        lines.append("")

    return "\n".join(lines)


def write_report_files(report: GauntletReport, output_dir: Path) -> Tuple[Path, Path]:
    """Write report.json and report.md to output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "gauntlet_report.json"
    md_path = output_dir / "gauntlet_report.md"
    json_path.write_text(json.dumps(report.model_dump(mode="json"), indent=2), encoding="utf-8")
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    return md_path, json_path
