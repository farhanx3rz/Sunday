"""Standalone CLI test runner and report generator for Sunday Phase 1 E2E tests.

Usage:
    python tests/e2e/runner.py [--tier {1,2,3,4,5,all}] [--verbose] [--failfast] [-k EXPRESSION]
    python -m tests.e2e.runner --tier 1 --verbose

Arguments:
    --tier        Run specific test tier (1, 2, 3, 4, 5, or all) [default: all]
    -v, --verbose Enable verbose test output
    -x, --failfast Stop immediately on first test failure
    -k EXPR       Only run tests matching given substring expression
    --report-json Path to save JSON summary report
    --xml         Path to save JUnit XML test report
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


REPO_ROOT = Path(__file__).resolve().parents[2]


def build_pytest_command(
    tier: str = "all",
    verbose: bool = False,
    failfast: bool = False,
    keyword: Optional[str] = None,
    xml_path: Optional[str] = None,
    tb_style: str = "short",
    extra_args: Optional[List[str]] = None,
) -> List[str]:
    """Build the pytest command list for subprocess execution."""
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        str(REPO_ROOT / "tests" / "e2e"),
        f"--tb={tb_style}",
    ]

    # Tier selection via marker
    if tier != "all":
        cmd.extend(["-m", f"tier{tier}"])

    if verbose:
        cmd.append("-v")
    else:
        cmd.append("-q")

    if failfast:
        cmd.append("-x")

    if keyword:
        cmd.extend(["-k", keyword])

    if xml_path:
        cmd.append(f"--junitxml={xml_path}")

    if extra_args:
        cmd.extend(extra_args)

    return cmd


def parse_pytest_output(stdout: str) -> Dict[str, Any]:
    """Extract pass/fail/skip/error counts and execution time from pytest stdout."""
    summary: Dict[str, Any] = {
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "errors": 0,
        "total": 0,
        "execution_time_seconds": 0.0,
    }

    # Search lines from bottom up for the final summary line containing "in X.XXs"
    for line in reversed(stdout.splitlines()):
        line_clean = line.strip("= ")
        time_match = re.search(r"in\s+([\d\.]+)\s*s", line_clean, re.IGNORECASE)
        if time_match and any(k in line_clean for k in ("passed", "failed", "error", "skipped")):
            summary["execution_time_seconds"] = float(time_match.group(1))

            passed_m = re.search(r"(\d+)\s+passed", line_clean)
            if passed_m:
                summary["passed"] = int(passed_m.group(1))

            failed_m = re.search(r"(\d+)\s+failed", line_clean)
            if failed_m:
                summary["failed"] = int(failed_m.group(1))

            skipped_m = re.search(r"(\d+)\s+skipped", line_clean)
            if skipped_m:
                summary["skipped"] = int(skipped_m.group(1))

            error_m = re.search(r"(\d+)\s+errors?", line_clean)
            if error_m:
                summary["errors"] = int(error_m.group(1))

            break

    summary["total"] = (
        summary["passed"] + summary["failed"] + summary["skipped"] + summary["errors"]
    )
    return summary


def format_report_box(
    tier: str,
    summary: Dict[str, Any],
    wall_clock_time: float,
    exit_code: int,
) -> str:
    """Format an attractive ASCII summary report."""
    total = summary["total"]
    passed = summary["passed"]
    failed = summary["failed"]
    skipped = summary["skipped"]
    errors = summary["errors"]
    pass_rate = (passed / total * 100.0) if total > 0 else (100.0 if exit_code == 0 else 0.0)
    status_str = "PASSED" if exit_code == 0 and failed == 0 and errors == 0 else "FAILED"

    lines = [
        "=" * 70,
        "              SUNDAY PHASE 1: E2E TEST SUITE REPORT",
        "=" * 70,
        f"Tier Target:         Tier {tier.upper()}",
        f"Execution Status:    {status_str}",
        f"Pytest Exit Code:    {exit_code}",
        f"Execution Time:      {summary['execution_time_seconds']:.2f}s (wall-clock: {wall_clock_time:.2f}s)",
        "-" * 70,
        f"Total Tests Run:     {total}",
        f"Passed:              {passed}",
        f"Failed:              {failed}",
        f"Errors:              {errors}",
        f"Skipped:             {skipped}",
        f"Pass Rate:           {pass_rate:.1f}%",
        "=" * 70,
    ]
    return "\n".join(lines)


def run_e2e(
    tier: str = "all",
    verbose: bool = False,
    failfast: bool = False,
    keyword: Optional[str] = None,
    report_json_path: Optional[str] = None,
    xml_path: Optional[str] = None,
    extra_args: Optional[List[str]] = None,
) -> int:
    """Execute E2E test suite and print formatted report.

    Returns:
        0 if all tests pass, 1 if any fail.
    """
    cmd = build_pytest_command(
        tier=tier,
        verbose=verbose,
        failfast=failfast,
        keyword=keyword,
        xml_path=xml_path,
        extra_args=extra_args,
    )

    print(f"\n[Sunday E2E Runner] Executing: {' '.join(cmd)}\n")
    start_time = time.time()

    process = subprocess.Popen(
        cmd,
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    stdout_lines: List[str] = []
    assert process.stdout is not None
    for line in iter(process.stdout.readline, ""):
        print(line, end="")
        stdout_lines.append(line)
    process.stdout.close()
    return_code = process.wait()

    wall_clock = time.time() - start_time
    full_output = "".join(stdout_lines)
    summary = parse_pytest_output(full_output)

    # Format and print report
    report_box = format_report_box(tier, summary, wall_clock, return_code)
    print("\n" + report_box + "\n")

    # Optional JSON report export
    if report_json_path:
        json_report = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tier": tier,
            "status": "PASSED" if return_code == 0 and summary["failed"] == 0 else "FAILED",
            "exit_code": return_code,
            "wall_clock_seconds": round(wall_clock, 2),
            "summary": summary,
        }
        out_p = Path(report_json_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(json_report, indent=2), encoding="utf-8")
        print(f"[Sunday E2E Runner] JSON report written to: {out_p}")

    # Return 0 only if pytest returned 0 and no failures/errors occurred
    if return_code == 0 and summary["failed"] == 0 and summary["errors"] == 0:
        return 0
    return 1


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Sunday Phase 1 E2E Test Suite Runner",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--tier",
        choices=["1", "2", "3", "4", "5", "all"],
        default="all",
        help="Test tier to run (1: Feature, 2: Boundary, 3: Combos, 4: Scenarios, 5: Adversarial, all: All)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose pytest output",
    )
    parser.add_argument(
        "-x",
        "--failfast",
        action="store_true",
        help="Stop on first test failure",
    )
    parser.add_argument(
        "-k",
        "--keyword",
        type=str,
        default=None,
        help="Only run tests matching expression",
    )
    parser.add_argument(
        "--report-json",
        type=str,
        default=None,
        help="Path to save JSON execution report",
    )
    parser.add_argument(
        "--xml",
        type=str,
        default=None,
        help="Path to save JUnit XML report",
    )

    args, unknown = parser.parse_known_args()

    exit_code = run_e2e(
        tier=args.tier,
        verbose=args.verbose,
        failfast=args.failfast,
        keyword=args.keyword,
        report_json_path=args.report_json,
        xml_path=args.xml,
        extra_args=unknown,
    )
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
