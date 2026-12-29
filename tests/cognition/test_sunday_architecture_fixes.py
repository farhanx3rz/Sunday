"""Unit tests for general-purpose Sunday product fixes across budgets, staging, synthesis, verification, and replanning."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from uuid import uuid4

import pytest

from sunday.cognition.budgets import ExecutionBudget, ExecutionBudgetGuard
from sunday.cognition.cycle import AdaptiveCycleController, FusedPlanningOutput, FusedStep, _try_parse_json_lenient
from sunday.cognition.outcome_verifier import OutcomeVerifier
from sunday.cognition.planning import PlanGraph
from sunday.cognition.replanning import BoundedReplanningEngine
from sunday.cognition.schemas import ActionProposal, PlanStep, StepObservation, StepStatus
from sunday.intelligence.providers.ollama import OllamaProvider
from sunday.intelligence.types import GenerationResult
from sunday.tools.contracts import ExecutionLocation
from sunday.tools.registry import create_default_tool_registry
from sunday.tools.results import normalize_tool_result


class _DummyLiveExec:
    def __init__(self, work_dir: Path | None = None) -> None:
        self.registry = create_default_tool_registry()
        self.work_dir = work_dir

    async def execute(self, proposal: ActionProposal, **kwargs: Any):
        tool_id = proposal.tool_id
        args = dict(proposal.arguments or {})
        out: Dict[str, Any] = {}
        if tool_id in {"files.write", "files.create"}:
            p = Path(str(args.get("path") or ""))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(str(args.get("content") or ""), encoding="utf-8")
            out = {"path": str(p), "bytes_written": len(str(args.get("content") or "").encode("utf-8"))}
        elif tool_id == "files.read_text":
            p = Path(str(args.get("path") or ""))
            out = {"path": str(p), "content": p.read_text(encoding="utf-8")}
        return normalize_tool_result(
            invocation_id=uuid4(),
            task_id=kwargs.get("task_id") or uuid4(),
            step_id=str(kwargs.get("step_id") or "1"),
            tool_id=tool_id,
            tool_version="1.0.0",
            execution_location=ExecutionLocation.PAIRED_DEVICE,
            success=True,
            output=out,
        )


@pytest.mark.asyncio
async def test_live_tool_budget_elevation_and_nonfatal_synthesis_token_recording(tmp_path: Path, monkeypatch):
    captured_max_tokens: List[int] = []

    class _LargeCSVGateway:
        async def generate(self, **kwargs):
            prompt = kwargs.get("prompt", "")
            if "Target Format: Valid JSON only" in prompt:
                return GenerationResult(
                    text='{"row_count": 2, "total": 300}',
                    model="mock",
                    provider="mock",
                    usage={"total_tokens": 15000},
                )
            return GenerationResult(
                text=json.dumps(
                    {
                        "is_direct_answer": False,
                        "goal": "Summarize CSV",
                        "steps": [
                            {
                                "step_id": "1",
                                "description": "Write summary.json",
                                "tool_id": "files.write",
                                "arguments": {"path": str(tmp_path / "summary.json"), "content": "", "overwrite": True},
                                "depends_on": [],
                                "success_criteria": ["written"],
                            }
                        ],
                    }
                ),
                model="mock",
                provider="mock",
                usage={"total_tokens": 15000},
            )

    # 1. Direct synthesis test with tight guard: valid text must NOT be discarded when token recording crosses ceiling
    ctrl = AdaptiveCycleController(model_gateway=_LargeCSVGateway(), tool_executor=_DummyLiveExec(tmp_path))
    tight_guard = ExecutionBudgetGuard(max_tokens=100)
    step = PlanStep(
        step_id="1",
        description="Write summary.json",
        tool="files.write",
        arguments={"path": str(tmp_path / "summary.json"), "content": "", "overwrite": True},
    )
    obs = [StepObservation(step_id="0", success=True, action="files.read_text", output={"content": "a,b\n1,100\n2,200\n"})]
    synthesized = await ctrl._synthesize_step_file_content(
        user_request=f"Working directory: {tmp_path}\n\nWrite summary.json.",
        step=step,
        observations=obs,
        guard=tight_guard,
    )
    assert synthesized is not None
    assert json.loads(synthesized) == {"row_count": 2, "total": 300}
    assert tight_guard.tokens_used > 100

    # 2. Live non-pytest budget elevation: default 10k cap must elevate automatically
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    orig_guard_init = ExecutionBudgetGuard.__init__

    def _spy_guard_init(self, *args, **kwargs):
        orig_guard_init(self, *args, **kwargs)
        captured_max_tokens.append(self.max_tokens)

    monkeypatch.setattr(ExecutionBudgetGuard, "__init__", _spy_guard_init)
    res = await ctrl.execute_cycle(
        uuid4(),
        f"Working directory: {tmp_path}\n\nSummarize rows and write summary.json.",
        context={"autonomy_mode": "full_autonomy"},
    )
    assert res.final_status_recommendation == "completed"
    assert captured_max_tokens and captured_max_tokens[0] >= 100_000


def test_collect_observation_chunks_compact_for_code_head_tail():
    csv_lines = ["id,region,amount"] + [f"{i},North,{i * 10}" for i in range(1, 501)]
    large_csv = "\n".join(csv_lines)
    obs = [
        StepObservation(
            step_id="1",
            success=True,
            action="files.read_text",
            output={"path": "orders.csv", "content": large_csv},
        )
    ]

    full_chunks = AdaptiveCycleController._collect_observation_chunks(obs, compact_for_code=False)
    compact_chunks = AdaptiveCycleController._collect_observation_chunks(obs, compact_for_code=True)

    assert len(full_chunks) == 1 and len(compact_chunks) == 1
    assert "499,North,4990" in compact_chunks[0]
    assert "1,North,10" in compact_chunks[0]
    assert "truncated" in compact_chunks[0]
    assert len(compact_chunks[0]) < len(full_chunks[0]) / 2


@pytest.mark.asyncio
async def test_memory_backed_file_synthesis_without_tool_observations(tmp_path: Path):
    class _MemSvc:
        async def prepare_conversation_context(self, **kwargs):
            return {
                "recalled_memories": ["q1 current_value is alpha-9 (previously beta-1)"],
                "profile_summary": "",
                "core_blocks_text": "",
            }

    class _MemGateway:
        async def generate(self, **kwargs):
            prompt = kwargs.get("prompt", "")
            if "Target Format: Valid JSON only" in prompt:
                assert "alpha-9" in prompt
                return GenerationResult(
                    text='{"q1": {"current_value": "alpha-9"}}',
                    model="mock",
                    provider="mock",
                    usage={"total_tokens": 40},
                )
            return GenerationResult(
                text=json.dumps(
                    {
                        "is_direct_answer": False,
                        "goal": "Write memory answers",
                        "steps": [
                            {
                                "step_id": "1",
                                "description": "Write answers.json from memory",
                                "tool_id": "files.write",
                                "arguments": {"path": str(tmp_path / "answers.json"), "content": "", "overwrite": True},
                                "depends_on": [],
                                "success_criteria": ["written"],
                            }
                        ],
                    }
                ),
                model="mock",
                provider="mock",
                usage={"total_tokens": 40},
            )

    ctrl = AdaptiveCycleController(
        model_gateway=_MemGateway(),
        tool_executor=_DummyLiveExec(tmp_path),
        memory_service=_MemSvc(),
    )
    res = await ctrl.execute_cycle(
        uuid4(),
        f"Working directory: {tmp_path}\n\nWrite your answers to answers.json using schema {{\"q1\": {{\"current_value\": \"...\"}}}}.",
        context={"autonomy_mode": "full_autonomy", "account_id": "acc1", "owner_id": "own1"},
    )
    assert res.final_status_recommendation == "completed"
    assert json.loads((tmp_path / "answers.json").read_text(encoding="utf-8")) == {"q1": {"current_value": "alpha-9"}}


@pytest.mark.asyncio
async def test_json_and_py_synthesis_prompts_prioritize_user_schema_and_cwd_anchoring(tmp_path: Path):
    prompts: List[str] = []

    class _PromptSpyGateway:
        async def generate(self, **kwargs):
            prompts.append(kwargs.get("prompt", ""))
            return GenerationResult(text='{"ok": true}', model="mock", provider="mock", usage={"total_tokens": 20})

    ctrl = AdaptiveCycleController(model_gateway=_PromptSpyGateway(), tool_executor=_DummyLiveExec(tmp_path))
    guard = ExecutionBudgetGuard(max_tokens=50000)

    py_step = PlanStep(
        step_id="1",
        description="Write analysis script",
        tool="files.write",
        arguments={"path": str(tmp_path / ".sunday_staging" / "run.py"), "content": "", "overwrite": True},
    )
    await ctrl._synthesize_step_file_content(
        user_request=f"Working directory: {tmp_path}\n\nCompute report.json.",
        step=py_step,
        observations=[],
        guard=guard,
    )
    assert "Workspace Root (cwd):" in prompts[-1]
    assert "Path.cwd()" in prompts[-1]
    assert "NEVER relative to `Path(__file__).parent`" in prompts[-1]
    assert "ALWAYS emit ALL four" not in prompts[-1]

    json_step = PlanStep(
        step_id="2",
        description="Write output json",
        tool="files.write",
        arguments={"path": str(tmp_path / "answers.json"), "content": "", "overwrite": True},
    )
    await ctrl._synthesize_step_file_content(
        user_request=f"Working directory: {tmp_path}\n\nWrite answers.json with key q1.",
        step=json_step,
        observations=[StepObservation(step_id="1", success=True, action="files.read_text", output={"content": "q1=42"})],
        guard=guard,
    )
    assert "Emit ONLY the requested keys" in prompts[-1]
    assert "ALWAYS include ALL four concise canonical" not in prompts[-1]


def test_post_template_normalize_resolves_staged_script_and_windows_heredoc(tmp_path: Path):
    staging = tmp_path / ".sunday_staging"
    staging.mkdir()
    actual = staging / "actual_task.py"
    actual.write_text("print('ok')\n", encoding="utf-8")

    # 1. Typo missing leading dot (sunday_staging -> .sunday_staging)
    norm_typo = AdaptiveCycleController._post_template_normalize(
        "system.run_command",
        {"command": r"python .\sunday_staging\actual_task.py --mode fast", "cwd": str(tmp_path)},
        {},
    )
    assert norm_typo["command"] == "python .sunday_staging/actual_task.py --mode fast"

    # 2. Close filename typo resolves safely when unexecuted
    norm_close_typo = AdaptiveCycleController._post_template_normalize(
        "system.run_command",
        {"command": "python .sunday_staging/actual_taks.py", "cwd": str(tmp_path)},
        {},
    )
    assert norm_close_typo["command"] == "python .sunday_staging/actual_task.py"

    # 3. Single unexecuted written staged script resolves drift; already-executed script must NEVER re-run
    norm_single_unexecuted = AdaptiveCycleController._post_template_normalize(
        "system.run_command",
        {"command": "python .sunday_staging/run_task.py", "cwd": str(tmp_path)},
        {"1": {"path": str(actual)}},
    )
    assert norm_single_unexecuted["command"] == "python .sunday_staging/actual_task.py"

    norm_already_executed = AdaptiveCycleController._post_template_normalize(
        "system.run_command",
        {"command": "python wrong_other.py", "cwd": str(tmp_path)},
        {"1": {"path": str(actual)}, "2": {"command": "python .sunday_staging/actual_task.py"}},
    )
    assert norm_already_executed["command"] == "python wrong_other.py"

    # 4. Unrelated script name must NOT swap when multiple staged scripts exist
    second_script = staging / "other_script.py"
    second_script.write_text("print('other')\n", encoding="utf-8")
    norm_ambiguous = AdaptiveCycleController._post_template_normalize(
        "system.run_command",
        {"command": "python totally_unrelated.py", "cwd": str(tmp_path)},
        {"1": {"path": str(actual)}, "2": {"path": str(second_script)}},
    )
    assert norm_ambiguous["command"] == "python totally_unrelated.py"

    # 5. _post_template_normalize must NOT write heredoc scripts to disk pre-policy
    heredoc_cmd = "python - << 'PYEOF'\nimport json\nprint(json.dumps({'ok': True}))\nPYEOF"
    norm_heredoc = AdaptiveCycleController._post_template_normalize(
        "system.run_command",
        {"command": heredoc_cmd, "cwd": str(tmp_path)},
        {},
    )
    assert norm_heredoc["command"] == heredoc_cmd
    assert not (staging / "_inline_heredoc.py").exists()

    # 6. Windows heredoc splitting happens cleanly into an audited files.write + run_command plan pair without writing to disk yet
    if os.name == "nt":
        ctrl = AdaptiveCycleController(tool_executor=_DummyLiveExec(tmp_path))
        heredoc_plan = FusedPlanningOutput(
            is_direct_answer=False,
            goal="Run inline python",
            steps=[
                FusedStep(
                    step_id="1",
                    description="Run heredoc",
                    tool_id="system.run_command",
                    arguments={"command": heredoc_cmd, "cwd": str(tmp_path)},
                    depends_on=[],
                    success_criteria=["done"],
                )
            ],
        )
        split_out = ctrl._normalize_live_executor_steps(
            f"Working directory: {tmp_path}\n\nCompute result.",
            heredoc_plan,
        )
        assert len(split_out.steps) == 2
        assert split_out.steps[0].tool_id == "files.write"
        assert split_out.steps[0].arguments["path"].endswith("_inline_1.py")
        assert split_out.steps[1].tool_id == "system.run_command"
        assert split_out.steps[1].arguments["command"] == "python .sunday_staging/_inline_1.py"
        assert split_out.steps[0].step_id in split_out.steps[1].depends_on
        assert not (staging / "_inline_1.py").exists()

        # Without a valid cwd/work_dir, heredoc must NOT be rewritten to a fallback server directory
        no_cwd_plan = FusedPlanningOutput(
            is_direct_answer=False,
            goal="Run inline python",
            steps=[
                FusedStep(
                    step_id="1",
                    description="Run heredoc",
                    tool_id="system.run_command",
                    arguments={"command": heredoc_cmd},
                    depends_on=[],
                    success_criteria=["done"],
                )
            ],
        )
        no_cwd_out = ctrl._normalize_live_executor_steps("Run heredoc.", no_cwd_plan)
        assert len(no_cwd_out.steps) == 1
        assert no_cwd_out.steps[0].arguments["command"] == heredoc_cmd


@pytest.mark.asyncio
async def test_infer_live_steps_handles_json_and_plan_repair_loop(tmp_path: Path):
    ctrl = AdaptiveCycleController(tool_executor=_DummyLiveExec(tmp_path))

    # 1. Direct answer fallback for requested .json deliverable
    empty_out = FusedPlanningOutput(is_direct_answer=True, direct_answer="alpha", goal="answers", steps=[])
    norm = ctrl._normalize_live_executor_steps(
        f"Working directory: {tmp_path}\n\nWrite your answers to answers.json.",
        empty_out,
    )
    assert norm.is_direct_answer is False
    assert any(
        s.tool_id in {"files.write", "files.create"} and Path(str(s.arguments.get("path"))).name == "answers.json"
        for s in norm.steps
    )

    # 2. Validation repair loop receives allowlist feedback and recovers from unknown tool_id
    feedback_seen: List[str] = []

    class _RepairGateway:
        def __init__(self) -> None:
            self.calls = 0

        async def generate(self, **kwargs):
            self.calls += 1
            prompt = kwargs.get("prompt", "")
            feedback_seen.append(prompt)
            if self.calls == 1:
                return GenerationResult(
                    text=json.dumps(
                        {
                            "is_direct_answer": False,
                            "goal": "bad",
                            "steps": [
                                {
                                    "step_id": "1",
                                    "description": "Compute facts",
                                    "tool_id": "nonexistent.analyzer",
                                    "arguments": {},
                                    "depends_on": [],
                                }
                            ],
                        }
                    ),
                    model="mock",
                    provider="mock",
                    usage={"total_tokens": 20},
                )
            return GenerationResult(
                text=json.dumps(
                    {
                        "is_direct_answer": False,
                        "goal": "good",
                        "steps": [
                            {
                                "step_id": "1",
                                "description": "Write out.txt",
                                "tool_id": "files.write",
                                "arguments": {"path": str(tmp_path / "out.txt"), "content": "ok", "overwrite": True},
                                "depends_on": [],
                            }
                        ],
                    }
                ),
                model="mock",
                provider="mock",
                usage={"total_tokens": 20},
            )

    repair_ctrl = AdaptiveCycleController(model_gateway=_RepairGateway(), tool_executor=_DummyLiveExec(tmp_path))
    res = await repair_ctrl.execute_cycle(
        uuid4(),
        f"Working directory: {tmp_path}\n\nWrite ok into out.txt.",
        context={"autonomy_mode": "full_autonomy"},
    )
    assert res.final_status_recommendation == "completed"
    assert len(feedback_seen) == 2
    assert "Use ONLY exact registered tool_ids from this allowlist:" in feedback_seen[1]


def test_outcome_verifier_detects_staging_misplaced_file_and_readonly_mutation_stop(tmp_path: Path):
    staging = tmp_path / ".sunday_staging"
    staging.mkdir()
    misplaced = staging / "facts.json"
    misplaced.write_text('{"a": 1}', encoding="utf-8")

    # (a) Misplaced file inside .sunday_staging/ must fail with diagnostic
    step_write = PlanStep(
        step_id="1",
        description="Write facts",
        tool="files.write",
        arguments={"path": str(misplaced)},
        success_criteria=["facts written"],
        status=StepStatus.COMPLETED,
    )
    pg_stage = PlanGraph([step_write])
    obs_stage = [StepObservation(step_id="1", success=True, action="files.write", output={"path": str(misplaced)})]
    rep_stage = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nExtract facts and save into facts.json.",
        pg_stage,
        obs_stage,
        has_live_tool_executor=True,
    )
    assert rep_stage.passed is False
    assert any("found misplaced copy at .sunday_staging/facts.json" in f for f in rep_stage.failures)

    # (b) Read-only plan on clear mutation request must fail actionable_mutation_executed
    step_read = PlanStep(
        step_id="1",
        description="Read rules",
        tool="files.read_text",
        arguments={"path": str(tmp_path / "rules.md")},
        success_criteria=["rules read"],
        status=StepStatus.COMPLETED,
    )
    pg_ro = PlanGraph([step_read])
    obs_ro = [StepObservation(step_id="1", success=True, action="files.read_text", output={"content": "move *.json"})]
    rep_mut = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nOrganize and move files in inbox/ according to rules.md.",
        pg_ro,
        obs_ro,
        has_live_tool_executor=True,
    )
    assert rep_mut.passed is False
    assert any(c.get("kind") == "actionable_mutation_executed" and not c.get("passed") for c in rep_mut.checks)

    # (c) Pure read-and-explain / how-to questions mentioning mutation verbs must PASS with zero false positives
    for harmless_req in (
        f"Working directory: {tmp_path}\n\nRead rules.md and explain what it says.",
        f"Working directory: {tmp_path}\n\nRead the docs and tell me how to move files.",
        f"Working directory: {tmp_path}\n\nRead notes.md and explain the move to PostgreSQL.",
        f"Working directory: {tmp_path}\n\nHow do I patch config.json?",
    ):
        rep_ok = OutcomeVerifier.verify(
            harmless_req,
            pg_ro,
            obs_ro,
            has_live_tool_executor=True,
        )
        assert rep_ok.passed is True, f"False positive failure on: {harmless_req} -> {rep_ok.failures}"


def test_ollama_provider_num_ctx_env_override_preserves_default_profile(monkeypatch):
    prov = OllamaProvider(base_url="http://127.0.0.1:11434")
    assert prov.timeout == 120.0

    # Preserves default profiles when no override is set
    assert prov._build_payload(prompt="hi", model="qwen3.5-9b:latest", stream=False, kwargs={})["options"]["num_ctx"] == 16384
    assert prov._build_payload(prompt="hi", model="qwen3:4b", stream=False, kwargs={})["options"]["num_ctx"] == 4096

    # Respects SUNDAY_OLLAMA_NUM_CTX override
    monkeypatch.setenv("SUNDAY_OLLAMA_NUM_CTX", "32768")
    assert prov._build_payload(prompt="hi", model="qwen3.5-9b:latest", stream=False, kwargs={})["options"]["num_ctx"] == 32768


@pytest.mark.asyncio
async def test_replan_context_includes_staging_manifest_and_stderr_tail(tmp_path: Path):
    staging = tmp_path / ".sunday_staging"
    staging.mkdir()
    script = staging / "run.py"
    script.write_text("raise ValueError('bad schema key')\n", encoding="utf-8")
    (tmp_path / ".env.secret").write_text("TOKEN=secret\n", encoding="utf-8")

    # Manifest with include_staging=True shows .sunday_staging/run.py while hiding .env.secret
    manifest = AdaptiveCycleController._scan_workspace_manifest(str(tmp_path), include_staging=True)
    assert manifest is not None
    assert ".sunday_staging/run.py" in manifest
    assert ".env.secret" not in manifest

    replan_prompts: List[str] = []

    class _ReplanSpyGateway:
        async def generate(self, **kwargs):
            replan_prompts.append(kwargs.get("prompt", ""))
            return GenerationResult(
                text=json.dumps({
                    "steps": [{
                        "step_id": "1",
                        "description": "Rewrite script cleanly",
                        "tool_id": "files.write",
                        "arguments": {"path": str(staging / "run.py"), "content": "print('fixed')", "overwrite": True},
                        "depends_on": [],
                    }]
                }),
                model="mock",
                provider="mock",
                usage={"total_tokens": 20},
            )

    ctrl = AdaptiveCycleController(model_gateway=_ReplanSpyGateway(), tool_executor=_DummyLiveExec(tmp_path))
    failed_step = PlanStep(
        step_id="2",
        description="Run staging script",
        tool="system.run_command",
        arguments={"command": "python .sunday_staging/run.py", "cwd": str(tmp_path)},
        success_criteria=["script exited 0"],
        status=StepStatus.FAILED,
        last_error="Tool exited with non-zero code 1",
    )
    pg = PlanGraph([failed_step])
    env = ctrl.build_escalation_state_envelope(
        user_request=f"Working directory: {tmp_path}\n\nFix output.",
        plan_graph=pg,
        failed_step=failed_step,
        error_reason="Tool exited with non-zero code 1",
    )
    engine = BoundedReplanningEngine(max_replans=5)
    engine.replan_count = 2
    obs = [
        StepObservation(
            step_id="2",
            success=False,
            exit_code=1,
            action="system.run_command",
            output={
                "command": "python .sunday_staging/run.py",
                "cwd": str(tmp_path),
                "return_code": 1,
                "stdout": "",
                "stderr": "x" * 3000 + "\nTraceback tail: ValueError: bad schema key",
            },
        )
    ]
    await ctrl._generate_llm_replan_steps(
        user_request=f"Working directory: {tmp_path}\n\nFix output.",
        envelope=env,
        plan_graph=pg,
        replanning_engine=engine,
        guard=ExecutionBudgetGuard(max_tokens=50000),
        observations=obs,
        constraints=[],
        privacy_pinned_local=False,
    )
    assert len(replan_prompts) == 1
    p = replan_prompts[0]
    assert "[LOOP GUARD WARNING]" in p
    assert "[Current Script Content: .sunday_staging/run.py]" in p
    assert "bad schema key" in p
    assert "Traceback tail: ValueError: bad schema key" in p


@pytest.mark.asyncio
async def test_lenient_json_parser_tolerates_raw_newlines_and_replan_sets_json_format(tmp_path: Path):
    # Literal raw newlines inside JSON string values (F3 recovery failure pattern) must parse cleanly
    raw_with_newlines = (
        '{"steps": [{"step_id": "1", "description": "Rewrite script", "tool_id": "files.write", '
        '"arguments": {"path": ".sunday_staging/run.py", "content": "import json\nprint(json.dumps({\'ok\': True}))\n", "overwrite": true}, '
        '"depends_on": [], "success_criteria": ["ok"]}]}'
    )
    parsed = _try_parse_json_lenient(raw_with_newlines)
    assert len(parsed["steps"]) == 1
    assert "import json" in parsed["steps"][0]["arguments"]["content"]

    seen_kwargs: List[Dict[str, Any]] = []

    class _FmtSpyGateway:
        async def generate(self, **kwargs):
            seen_kwargs.append(dict(kwargs))
            return GenerationResult(text='{"steps": []}', model="mock", provider="mock", usage={"total_tokens": 10})

    ctrl = AdaptiveCycleController(model_gateway=_FmtSpyGateway(), tool_executor=_DummyLiveExec(tmp_path))
    failed_step = PlanStep(
        step_id="1",
        description="Run script",
        tool="system.run_command",
        arguments={"command": "python .sunday_staging/run.py", "cwd": str(tmp_path)},
        success_criteria=["ok"],
        status=StepStatus.FAILED,
        last_error="exit 1",
    )
    pg = PlanGraph([failed_step])
    env = ctrl.build_escalation_state_envelope(
        user_request=f"Working directory: {tmp_path}\n\nFix.",
        plan_graph=pg,
        failed_step=failed_step,
        error_reason="exit 1",
    )
    await ctrl._generate_llm_replan_steps(
        user_request=f"Working directory: {tmp_path}\n\nFix.",
        envelope=env,
        plan_graph=pg,
        replanning_engine=BoundedReplanningEngine(max_replans=5),
        guard=ExecutionBudgetGuard(max_tokens=50000),
        observations=[],
        constraints=[],
        privacy_pinned_local=False,
    )
    assert seen_kwargs and seen_kwargs[0].get("format") == "json"


def test_dispatcher_truncate_output_preserves_head_and_tail():
    from sunday_worker.dispatcher import _truncate_output

    head = "START_BANNER " + ("H" * 2500) + "\n"
    middle = "M" * 9000 + "\n"
    tail = "Traceback (most recent call last):\n  File 'run.py', line 9\nValueError: empty sequence\n"
    truncated = _truncate_output(head + middle + tail, limit=8000)

    assert len(truncated) <= 8100
    assert "START_BANNER" in truncated
    assert "truncated" in truncated
    assert "ValueError: empty sequence" in truncated


def test_files_read_text_allows_bounded_partial_read_above_max_bytes(tmp_path: Path):
    from sunday_worker.files.adapter import LocalFilesystemWorkerAdapter

    big_file = tmp_path / "service.log"
    lines = [f"2026-03-06T08:00:{i % 60:02d}Z INFO svc request_ok idx={i}" for i in range(4000)]
    big_file.write_text("\n".join(lines), encoding="utf-8")
    actual_size = big_file.stat().st_size
    assert actual_size > 100_000

    adapter = LocalFilesystemWorkerAdapter(approved_roots=[tmp_path])
    res = adapter.execute(
        "files.read_text",
        {"path": str(big_file), "max_bytes": 4096, "max_chars": 1500},
    )
    assert res["truncated"] is True
    assert res["size_bytes"] == actual_size
    assert len(res["content"]) <= 1500
    assert "2026-03-06T08:00:00Z INFO svc" in res["content"]


def test_files_edit_surgical_replace_and_ambiguity_guard(tmp_path: Path):
    from sunday.files.registry import PHASE3_FILESYSTEM_TOOL_IDS
    from sunday.tools.contracts import ToolError
    from sunday_worker.files.adapter import LocalFilesystemWorkerAdapter

    assert "files.edit" in PHASE3_FILESYSTEM_TOOL_IDS
    reg = create_default_tool_registry()
    assert reg.get("files.edit") is not None

    target = tmp_path / "app.py"
    target.write_text("val = 1\nother = 1\ndef f():\n    return val\n", encoding="utf-8")

    adapter = LocalFilesystemWorkerAdapter(approved_roots=[tmp_path])

    # Ambiguous multi-match must fail unless replace_all=True (bypass overwrite gate to test edit guard)
    with pytest.raises(ToolError, match="matched 2 locations"):
        adapter.execute("files.edit", {"path": str(target), "old_text": "= 1", "new_text": "= 2"}, protect_destructive=False)

    # Missing snippet must fail cleanly
    with pytest.raises(ToolError, match="not found"):
        adapter.execute("files.edit", {"path": str(target), "old_text": "NONEXISTENT", "new_text": "X"}, protect_destructive=False)

    # Unique surgical edit succeeds and writes backup
    res = adapter.execute(
        "files.edit",
        {"path": str(target), "old_text": "val = 1\n", "new_text": "val = 42\n"},
        protect_destructive=False,
    )
    assert res["verified"] is True
    assert res["replacements"] == 1
    assert res["rollback"] is not None
    assert "val = 42" in target.read_text(encoding="utf-8")

    # replace_all=True replaces all remaining matches
    res_all = adapter.execute(
        "files.edit",
        {"path": str(target), "old_text": "1", "new_text": "9", "replace_all": True},
        protect_destructive=False,
    )
    assert res_all["replacements"] >= 1
    assert "other = 9" in target.read_text(encoding="utf-8")


def test_pre_read_includes_log_and_large_file_bounded_max_chars(tmp_path: Path):
    log_file = tmp_path / "service.log"
    log_file.write_text(("2026-03-06T08:00:00Z INFO ok\n" * 1000), encoding="utf-8")
    assert log_file.stat().st_size > 16384

    ctrl = AdaptiveCycleController(tool_executor=_DummyLiveExec(tmp_path))
    plan = FusedPlanningOutput(
        is_direct_answer=False,
        goal="Triage log",
        steps=[
            FusedStep(
                step_id="1",
                description="Write script",
                tool_id="files.write",
                arguments={"path": str(tmp_path / ".sunday_staging" / "triage.py"), "content": "", "overwrite": True},
                depends_on=[],
                success_criteria=["written"],
            )
        ],
    )
    norm = ctrl._normalize_live_executor_steps(
        f"Working directory: {tmp_path}\n\nAnalyze service.log and write incident.json.",
        plan,
    )
    reads = [s for s in norm.steps if s.tool_id == "files.read_text"]
    assert len(reads) == 1
    assert Path(reads[0].arguments["path"]) == log_file
    assert reads[0].arguments.get("max_chars") == 8000

    # Medium CSV <= 128 KB must NOT get truncated to 8000 chars
    med_csv = tmp_path / "orders.csv"
    med_csv.write_text(("id,region,amount\n1,North,50.0\n" * 700), encoding="utf-8")
    assert 16384 < med_csv.stat().st_size <= 131072
    norm_med = ctrl._normalize_live_executor_steps(
        f"Working directory: {tmp_path}\n\nAnalyze orders.csv and write report.json.",
        FusedPlanningOutput(
            is_direct_answer=False,
            goal="Analyze csv",
            steps=[
                FusedStep(
                    step_id="1",
                    description="Write script",
                    tool_id="files.write",
                    arguments={"path": str(tmp_path / ".sunday_staging" / "agg.py"), "content": "", "overwrite": True},
                    depends_on=[],
                    success_criteria=["written"],
                )
            ],
        ),
    )
    med_reads = [s for s in norm_med.steps if s.tool_id == "files.read_text"]
    assert len(med_reads) == 1 and "max_chars" not in med_reads[0].arguments

    # Large CSV > 128 KB DOES get bounded sample max_chars=8000
    huge_csv = tmp_path / "huge.csv"
    huge_csv.write_text(("id,region,amount\n1,North,50.0\n" * 6000), encoding="utf-8")
    assert huge_csv.stat().st_size > 131072
    norm_huge = ctrl._normalize_live_executor_steps(
        f"Working directory: {tmp_path}\n\nAnalyze huge.csv and write report.json.",
        FusedPlanningOutput(
            is_direct_answer=False,
            goal="Analyze huge csv",
            steps=[
                FusedStep(
                    step_id="1",
                    description="Write script",
                    tool_id="files.write",
                    arguments={"path": str(tmp_path / ".sunday_staging" / "agg_huge.py"), "content": "", "overwrite": True},
                    depends_on=[],
                    success_criteria=["written"],
                )
            ],
        ),
    )
    huge_reads = [s for s in norm_huge.steps if s.tool_id == "files.read_text"]
    assert len(huge_reads) == 1 and huge_reads[0].arguments.get("max_chars") == 8000


@pytest.mark.asyncio
async def test_error_loop_breaker_keys_on_tool_not_step_id(tmp_path: Path):
    from sunday.cognition.errors import ErrorSignatureLoopDetectedError

    call_idx = {"n": 0}

    class _LoopGateway:
        async def generate(self, **kwargs):
            call_idx["n"] += 1
            if call_idx["n"] == 1:
                return GenerationResult(
                    text=json.dumps({
                        "is_direct_answer": False,
                        "goal": "Run failing command",
                        "steps": [{
                            "step_id": "1",
                            "description": "Run cmd",
                            "tool_id": "system.run_command",
                            "arguments": {"command": "python fail.py", "cwd": str(tmp_path)},
                            "depends_on": [],
                            "success_criteria": ["ok"],
                        }],
                    }),
                    model="mock",
                    provider="mock",
                    usage={"total_tokens": 10},
                )
            return GenerationResult(
                text=json.dumps({
                    "steps": [{
                        "step_id": f"alt_{call_idx['n']}",
                        "description": "Retry with new arg",
                        "tool_id": "system.run_command",
                        "arguments": {"command": f"python fail_{call_idx['n']}.py", "cwd": str(tmp_path)},
                        "depends_on": [],
                        "success_criteria": ["ok"],
                    }]
                }),
                model="mock",
                provider="mock",
                usage={"total_tokens": 10},
            )

    class _AlwaysFailExec:
        registry = create_default_tool_registry()

        async def execute(self, proposal: ActionProposal, **kwargs: Any):
            from sunday.tools.contracts import ToolErrorDetail

            return normalize_tool_result(
                invocation_id=uuid4(),
                task_id=kwargs.get("task_id") or uuid4(),
                step_id=str(kwargs.get("step_id") or "1"),
                tool_id=proposal.tool_id,
                tool_version="1.0.0",
                execution_location=ExecutionLocation.PAIRED_DEVICE,
                success=False,
                exit_code=1,
                error=ToolErrorDetail(code="execution_failed", message="Identical runtime failure in parser"),
                output={"return_code": 1, "stderr": "Identical runtime failure in parser"},
            )

    ctrl = AdaptiveCycleController(
        model_gateway=_LoopGateway(),
        tool_executor=_AlwaysFailExec(),
        budget=ExecutionBudget(max_replans=5),
    )
    res = await ctrl.execute_cycle(
        uuid4(),
        f"Working directory: {tmp_path}\n\nProcess data.",
        context={"autonomy_mode": "full_autonomy"},
    )
    assert res.final_status_recommendation == "failed"
    assert "error loop" in res.summary.lower() or "ErrorSignatureLoopDetectedError" in str(res.unresolved_uncertainties)


@pytest.mark.asyncio
async def test_replan_retries_invalid_json_once_and_does_not_submit_identical_fallback(tmp_path: Path):
    # 1. Malformed first replan JSON triggers repair retry and succeeds
    calls = {"n": 0}

    class _RepairReplanGateway:
        async def generate(self, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return GenerationResult(text="not json {{{", model="mock", provider="mock", usage={"total_tokens": 10})
            return GenerationResult(
                text=json.dumps({
                    "steps": [{
                        "step_id": "1",
                        "description": "Write clean file",
                        "tool_id": "files.write",
                        "arguments": {"path": str(tmp_path / "fixed.json"), "content": "{}", "overwrite": True},
                        "depends_on": [],
                        "success_criteria": ["ok"],
                    }]
                }),
                model="mock",
                provider="mock",
                usage={"total_tokens": 10},
            )

    ctrl = AdaptiveCycleController(model_gateway=_RepairReplanGateway(), tool_executor=_DummyLiveExec(tmp_path))
    failed_step = PlanStep(
        step_id="1",
        description="Run failing script",
        tool="system.run_command",
        arguments={"command": "python .sunday_staging/run.py", "cwd": str(tmp_path)},
        proposed_action=ActionProposal(tool_id="system.run_command", arguments={"command": "python .sunday_staging/run.py", "cwd": str(tmp_path)}),
        success_criteria=["ok"],
        status=StepStatus.FAILED,
    )
    pg = PlanGraph([failed_step])
    env = ctrl.build_escalation_state_envelope(
        user_request=f"Working directory: {tmp_path}\n\nFix.",
        plan_graph=pg,
        failed_step=failed_step,
        error_reason="exit 1",
    )
    steps = await ctrl._generate_llm_replan_steps(
        user_request=f"Working directory: {tmp_path}\n\nFix.",
        envelope=env,
        plan_graph=pg,
        replanning_engine=BoundedReplanningEngine(max_replans=5),
        guard=ExecutionBudgetGuard(max_tokens=50000),
        observations=[],
        constraints=[],
        privacy_pinned_local=False,
    )
    assert calls["n"] == 2
    assert len(steps) == 1 and steps[0].tool == "files.write"

    # 2. If recovery returns empty steps, _replan_step must raise ValueError instead of re-submitting identical alt_step
    class _EmptyReplanGateway:
        async def generate(self, **kwargs):
            return GenerationResult(text='{"steps": []}', model="mock", provider="mock", usage={"total_tokens": 5})

    async def _noop_emit(*a, **kw):
        return None

    ctrl_empty = AdaptiveCycleController(model_gateway=_EmptyReplanGateway(), tool_executor=_DummyLiveExec(tmp_path))
    with pytest.raises(ValueError, match="non-duplicate alternative"):
        await ctrl_empty._replan_step(
            plan_graph=pg,
            failed_step=failed_step,
            error_reason="exit 1",
            replanning_engine=BoundedReplanningEngine(max_replans=5),
            guard=ExecutionBudgetGuard(max_tokens=50000),
            context_mgr=SimpleNamespace(add_block=lambda *a, **kw: None),
            emit=_noop_emit,
            user_request=f"Working directory: {tmp_path}\n\nFix.",
        )


@pytest.mark.asyncio
async def test_observe_then_act_needs_followup_and_semantic_post_exec_review(tmp_path: Path):
    (tmp_path / "RULES.md").write_text("Write exact result into report.json", encoding="utf-8")

    class _FullFlowExec:
        def __init__(self) -> None:
            self.registry = create_default_tool_registry()

        async def execute(self, proposal: ActionProposal, **kwargs: Any):
            tid = proposal.tool_id
            args = dict(proposal.arguments or {})
            out: Dict[str, Any] = {}
            if tid == "files.read_text":
                p = Path(str(args["path"]))
                out = {"path": str(p), "content": p.read_text(encoding="utf-8")}
            elif tid == "files.write":
                p = Path(str(args["path"]))
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(args.get("content") or ""), encoding="utf-8")
                out = {"path": str(p), "bytes_written": len(str(args.get("content") or ""))}
            elif tid == "files.edit":
                p = Path(str(args["path"]))
                txt = p.read_text(encoding="utf-8").replace(str(args["old_text"]), str(args["new_text"]), 1)
                p.write_text(txt, encoding="utf-8")
                out = {"path": str(p), "replacements": 1}
            elif tid == "system.run_command":
                # Simulate initial buggy script writing wrong top-level key, then patched script writing exact dotted key
                if "bad_run.py" in str(args.get("command") or ""):
                    script_txt = (tmp_path / ".sunday_staging" / "bad_run.py").read_text(encoding="utf-8")
                    if '"retry.max"' in script_txt:
                        (tmp_path / "report.json").write_text('["retry.max"]', encoding="utf-8")
                    else:
                        (tmp_path / "report.json").write_text('["retry"]', encoding="utf-8")
                out = {"command": args.get("command"), "cwd": str(tmp_path), "return_code": 0, "stdout": "done", "stderr": ""}
            return normalize_tool_result(
                invocation_id=uuid4(),
                task_id=kwargs.get("task_id") or uuid4(),
                step_id=str(kwargs.get("step_id") or "1"),
                tool_id=tid,
                tool_version="1.0.0",
                execution_location=ExecutionLocation.PAIRED_DEVICE,
                success=True,
                output=out,
            )

    prompts_seen: List[str] = []

    class _ObserveActReviewGateway:
        def __init__(self) -> None:
            self.n = 0

        async def generate(self, **kwargs):
            self.n += 1
            prompt = kwargs.get("prompt", "")
            prompts_seen.append(prompt)
            if self.n == 1:
                # Discovery-first turn with needs_followup=True
                return GenerationResult(
                    text=json.dumps({
                        "is_direct_answer": False,
                        "needs_followup": True,
                        "goal": "Read rules then write report",
                        "steps": [{
                            "step_id": "1",
                            "description": "Read RULES.md",
                            "tool_id": "files.read_text",
                            "arguments": {"path": str(tmp_path / "RULES.md")},
                            "depends_on": [],
                            "success_criteria": ["read rules"],
                        }],
                    }),
                    model="mock",
                    provider="mock",
                    usage={"total_tokens": 20},
                )
            if self.n == 2:
                # Follow-up plans write + run_command with initial buggy script
                return GenerationResult(
                    text=json.dumps({
                        "done": False,
                        "reason": "Need to run script to create report.json",
                        "steps": [
                            {
                                "step_id": "1",
                                "description": "Write staged script",
                                "tool_id": "files.write",
                                "arguments": {"path": str(tmp_path / ".sunday_staging" / "bad_run.py"), "content": 'KEY = "retry"', "overwrite": True},
                                "depends_on": [],
                                "success_criteria": ["written"],
                            },
                            {
                                "step_id": "2",
                                "description": "Run staged script",
                                "tool_id": "system.run_command",
                                "arguments": {"command": "python .sunday_staging/bad_run.py", "cwd": str(tmp_path)},
                                "depends_on": ["1"],
                                "success_criteria": ["executed"],
                            },
                        ],
                    }),
                    model="mock",
                    provider="mock",
                    usage={"total_tokens": 20},
                )
            if self.n == 3:
                # Semantic review catches `["retry"]` in Deliverable Preview and fixes via files.edit + re-run
                assert '[Deliverable Preview: report.json]' in prompt
                assert '["retry"]' in prompt
                return GenerationResult(
                    text=json.dumps({
                        "done": False,
                        "reason": "report.json has top-level retry instead of retry.max",
                        "steps": [
                            {
                                "step_id": "1",
                                "description": "Patch key in script",
                                "tool_id": "files.edit",
                                "arguments": {"path": str(tmp_path / ".sunday_staging" / "bad_run.py"), "old_text": '"retry"', "new_text": '"retry.max"'},
                                "depends_on": [],
                                "success_criteria": ["patched"],
                            },
                            {
                                "step_id": "2",
                                "description": "Re-run script",
                                "tool_id": "system.run_command",
                                "arguments": {"command": "python .sunday_staging/bad_run.py", "cwd": str(tmp_path)},
                                "depends_on": ["1"],
                                "success_criteria": ["re-executed"],
                            },
                        ],
                    }),
                    model="mock",
                    provider="mock",
                    usage={"total_tokens": 20},
                )
            return GenerationResult(
                text=json.dumps({"done": True, "reason": "report.json now contains retry.max"}),
                model="mock",
                provider="mock",
                usage={"total_tokens": 10},
            )

    ctrl = AdaptiveCycleController(model_gateway=_ObserveActReviewGateway(), tool_executor=_FullFlowExec())
    res = await ctrl.execute_cycle(
        uuid4(),
        f"Working directory: {tmp_path}\n\nFollow RULES.md and write output to report.json.",
        context={"autonomy_mode": "full_autonomy", "enable_semantic_review": True},
    )
    assert res.final_status_recommendation == "completed"
    assert json.loads((tmp_path / "report.json").read_text(encoding="utf-8")) == ["retry.max"]
    assert any("SECURITY RULE (CRITICAL)" in p for p in prompts_seen[1:])

    # Verify stale needs_followup=True is ignored once a files.write deliverable has already succeeded
    stale_calls = {"n": 0}

    class _StaleFollowupGateway:
        async def generate(self, **kwargs):
            stale_calls["n"] += 1
            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": False,
                    "needs_followup": True,
                    "goal": "Write facts directly",
                    "steps": [{
                        "step_id": "1",
                        "description": "Write facts.json",
                        "tool_id": "files.write",
                        "arguments": {"path": str(tmp_path / "facts.json"), "content": '{"ok": true}', "overwrite": True},
                        "depends_on": [],
                        "success_criteria": ["written"],
                    }],
                }),
                model="mock",
                provider="mock",
                usage={"total_tokens": 10},
            )

    stale_ctrl = AdaptiveCycleController(model_gateway=_StaleFollowupGateway(), tool_executor=_FullFlowExec())
    stale_res = await stale_ctrl.execute_cycle(
        uuid4(),
        f"Working directory: {tmp_path}\n\nExtract facts and write into facts.json.",
        context={"autonomy_mode": "full_autonomy"},
    )
    assert stale_res.final_status_recommendation == "completed"
    assert stale_calls["n"] == 1


@pytest.mark.asyncio
async def test_token_usage_splits_prompt_and_completion_tokens():
    class _SplitUsageGateway:
        async def generate(self, **kwargs):
            return GenerationResult(
                text=json.dumps({"is_direct_answer": True, "direct_answer": "42", "steps": []}),
                model="mock",
                provider="mock",
                usage={"prompt_tokens": 111, "completion_tokens": 14, "total_tokens": 125},
            )

    ctrl = AdaptiveCycleController(model_gateway=_SplitUsageGateway())
    res = await ctrl.execute_cycle(uuid4(), "What is 6 * 7?")
    assert res.final_status_recommendation == "completed"
    assert res.total_tokens_used == 125
    assert res.prompt_tokens_used == 111
    assert res.completion_tokens_used == 14


def test_outcome_verifier_rejects_direct_structured_write_from_truncated_log(tmp_path: Path):
    log_path = tmp_path / "service.log"
    log_path.write_text("INFO startup\n", encoding="utf-8")
    out_path = tmp_path / "incident.json"
    out_path.write_text('{"error_count": 1}', encoding="utf-8")

    s_read = PlanStep(
        step_id="1",
        description="Read log",
        tool="files.read_text",
        arguments={"path": str(log_path), "max_chars": 8000},
        success_criteria=["read"],
        status=StepStatus.COMPLETED,
    )
    s_write = PlanStep(
        step_id="2",
        description="Write report",
        tool="files.write",
        arguments={"path": str(out_path), "content": '{"error_count": 1}', "overwrite": True},
        depends_on=["1"],
        success_criteria=["written"],
        status=StepStatus.COMPLETED,
    )
    pg_direct = PlanGraph([s_read, s_write])
    obs_direct = [
        StepObservation(step_id="1", success=True, action="files.read_text", output={"path": str(log_path), "truncated": True}),
        StepObservation(step_id="2", success=True, action="files.write", output={"path": str(out_path)}),
    ]
    rep_fail = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nAnalyze service.log and save report to incident.json.",
        pg_direct,
        obs_direct,
        has_live_tool_executor=True,
    )
    assert rep_fail.passed is False
    assert any(c.get("kind") == "truncated_input_processing" and not c.get("passed") for c in rep_fail.checks)

    s_run = PlanStep(
        step_id="3",
        description="Run parser script",
        tool="system.run_command",
        arguments={"command": "python .sunday_staging/parse.py", "cwd": str(tmp_path)},
        depends_on=["1"],
        success_criteria=["exit 0"],
        status=StepStatus.COMPLETED,
    )
    pg_script = PlanGraph([s_read, s_run, s_write])
    obs_script = obs_direct + [
        StepObservation(step_id="3", success=True, action="system.run_command", exit_code=0, output={"return_code": 0})
    ]
    rep_ok = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nAnalyze service.log and save report to incident.json.",
        pg_script,
        obs_script,
        has_live_tool_executor=True,
    )
    assert rep_ok.passed is True, rep_ok.failures


def test_outcome_verifier_requires_script_rerun_after_staging_edit(tmp_path: Path):
    staging = tmp_path / ".sunday_staging"
    staging.mkdir()
    script_path = staging / "run_merge.py"
    script_path.write_text("print('merged')\n", encoding="utf-8")
    out_path = tmp_path / "merged.json"
    out_path.write_text('{"ok": true}', encoding="utf-8")

    s_write = PlanStep(
        step_id="1",
        description="Write script",
        tool="files.write",
        arguments={"path": str(script_path), "overwrite": True},
        success_criteria=["written"],
        status=StepStatus.COMPLETED,
    )
    s_run1 = PlanStep(
        step_id="2",
        description="Run script",
        tool="system.run_command",
        arguments={"command": "python .sunday_staging/run_merge.py", "cwd": str(tmp_path)},
        depends_on=["1"],
        success_criteria=["ran"],
        status=StepStatus.COMPLETED,
    )
    s_edit = PlanStep(
        step_id="3",
        description="Patch script",
        tool="files.edit",
        arguments={"path": str(script_path), "old_text": "merged", "new_text": "fixed"},
        depends_on=["2"],
        success_criteria=["edited"],
        status=StepStatus.COMPLETED,
    )
    pg_stale = PlanGraph([s_write, s_run1, s_edit])
    obs_stale = [
        StepObservation(step_id="1", success=True, action="files.write", output={"path": str(script_path)}),
        StepObservation(step_id="2", success=True, action="system.run_command", exit_code=0, output={"return_code": 0}),
        StepObservation(step_id="3", success=True, action="files.edit", output={"path": str(script_path)}),
    ]
    rep_stale = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nMerge configs into merged.json.",
        pg_stale,
        obs_stale,
        has_live_tool_executor=True,
    )
    assert rep_stale.passed is False
    assert any(c.get("kind") == "script_rerun_after_edit" and not c.get("passed") for c in rep_stale.checks)

    s_run2 = PlanStep(
        step_id="4",
        description="Re-run script",
        tool="system.run_command",
        arguments={"command": "python .sunday_staging/run_merge.py", "cwd": str(tmp_path)},
        depends_on=["3"],
        success_criteria=["re-ran"],
        status=StepStatus.COMPLETED,
    )
    pg_fresh = PlanGraph([s_write, s_run1, s_edit, s_run2])
    obs_fresh = obs_stale + [
        StepObservation(step_id="4", success=True, action="system.run_command", exit_code=0, output={"return_code": 0})
    ]
    rep_fresh = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nMerge configs into merged.json.",
        pg_fresh,
        obs_fresh,
        has_live_tool_executor=True,
    )
    assert rep_fresh.passed is True, rep_fresh.failures


def test_build_owner_and_daily_context_preserves_distinct_project_facts():
    from sunday.memory.bridge import build_owner_and_daily_context

    items = [
        {"memory_type": "semantic", "content": "Project Boreal lead engineer is Elena Vance.", "updated_at": "2026-11-01T10:00:00Z"},
        {"memory_type": "semantic", "content": "Project Boreal target launch date is 2026-09-10.", "updated_at": "2026-11-02T10:00:00Z"},
        {"memory_type": "semantic", "content": "Project Boreal approved vendor is Northwind Cloud.", "updated_at": "2026-11-03T10:00:00Z"},
        {"memory_type": "semantic", "content": "Project Boreal daily API request limit is 4900.", "updated_at": "2026-11-04T10:00:00Z"},
        {"memory_type": "semantic", "content": "Project Boreal daily API request limit is 3600.", "updated_at": "2026-11-01T08:00:00Z"},
    ]
    summary = build_owner_and_daily_context(None, items)
    assert "Elena Vance" in summary
    assert "2026-09-10" in summary
    assert "Northwind Cloud" in summary
    assert "4900" in summary
    # Older superseded fact on the same attribute must be deduplicated in favor of 4900
    assert "3600" not in summary


@pytest.mark.asyncio
async def test_review_completed_plan_filters_unregistered_tools(tmp_path: Path):
    class _HallucinatedToolReviewGateway:
        async def generate(self, **kwargs):
            return GenerationResult(
                text=json.dumps({
                    "done": False,
                    "reason": "Store memory update",
                    "steps": [{
                        "step_id": "1",
                        "description": "Call nonexistent archival tool",
                        "tool_id": "memory.nonexistent_insert",
                        "arguments": {"content": "hello"},
                        "depends_on": [],
                        "success_criteria": ["stored"],
                    }],
                }),
                model="mock",
                provider="mock",
                usage={"total_tokens": 12},
            )

    ctrl = AdaptiveCycleController(
        model_gateway=_HallucinatedToolReviewGateway(),
        tool_executor=_DummyLiveExec(tmp_path),
    )
    pg = PlanGraph([
        PlanStep(
            step_id="1",
            description="Search workspace",
            tool="files.search",
            arguments={"path": str(tmp_path)},
            success_criteria=["searched"],
            status=StepStatus.COMPLETED,
        )
    ])
    is_done, _, steps = await ctrl._review_completed_plan(
        user_request=f"Working directory: {tmp_path}\n\nRemember update.",
        plan_graph=pg,
        replanning_engine=BoundedReplanningEngine(max_replans=4),
        guard=ExecutionBudgetGuard(max_tokens=50000),
        observations=[StepObservation(step_id="1", success=True, action="files.search", output={"matches": []})],
        constraints=[],
        privacy_pinned_local=False,
        review_round=1,
    )
    assert is_done is True
    assert steps == []


def test_outcome_verifier_rejects_placeholder_creates_for_file_reorg(tmp_path: Path):
    created = tmp_path / "organized" / "placeholder.txt"
    created.parent.mkdir(parents=True)
    created.write_text("placeholder", encoding="utf-8")

    s_create = PlanStep(
        step_id="1",
        description="Create placeholder file",
        tool="files.create",
        arguments={"path": str(created)},
        success_criteria=["created"],
        status=StepStatus.COMPLETED,
    )
    rep_fail = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nOrganize and move files from inbox/ into organized folders.",
        PlanGraph([s_create]),
        [StepObservation(step_id="1", success=True, action="files.create", output={"path": str(created)})],
        has_live_tool_executor=True,
    )
    assert rep_fail.passed is False
    assert any(c.get("kind") == "file_reorganization_executed" and not c.get("passed") for c in rep_fail.checks)

    s_move = PlanStep(
        step_id="2",
        description="Move file",
        tool="files.move",
        arguments={"source": "inbox/a.txt", "destination": str(created)},
        success_criteria=["moved"],
        status=StepStatus.COMPLETED,
    )
    rep_ok = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nOrganize and move files from inbox/ into organized folders.",
        PlanGraph([s_create, s_move]),
        [
            StepObservation(step_id="1", success=True, action="files.create", output={"path": str(created)}),
            StepObservation(step_id="2", success=True, action="files.move", output={"destination": str(created)}),
        ],
        has_live_tool_executor=True,
    )
    assert rep_ok.passed is True, rep_ok.failures


@pytest.mark.asyncio
async def test_replan_includes_recalled_context_and_anchors_single_requested_deliverable(tmp_path: Path):
    seen_prompts: List[str] = []

    class _ReplanMemSpyGateway:
        async def generate(self, **kwargs):
            seen_prompts.append(kwargs.get("prompt", ""))
            return GenerationResult(text='{"steps": []}', model="mock", provider="mock", usage={"total_tokens": 10})

    ctrl = AdaptiveCycleController(model_gateway=_ReplanMemSpyGateway(), tool_executor=_DummyLiveExec(tmp_path))

    # 1. Single mismatched non-staging write filename must anchor to requested answers.json
    fused = FusedPlanningOutput(
        is_direct_answer=False,
        goal="Write project answers",
        steps=[
            FusedStep(
                step_id="1",
                description="Write answers",
                tool_id="files.write",
                arguments={"path": str(tmp_path / "wrong_project_config.json"), "content": "", "overwrite": True},
                depends_on=[],
                success_criteria=["written"],
            )
        ],
    )
    norm = ctrl._normalize_live_executor_steps(
        f"Working directory: {tmp_path}\n\nAnswer from what you know and write `answers.json`.",
        fused,
        is_replan=False,
    )
    assert Path(norm.steps[0].arguments["path"]).name == "answers.json"

    # 2. _generate_llm_replan_steps injects [Recalled Context & Conversation Memory]
    failed_step = PlanStep(
        step_id="1",
        description="Verify deliverable",
        tool="outcome.verify",
        arguments={},
        success_criteria=["verified"],
        status=StepStatus.FAILED,
        last_error="Requested file deliverable was never created on disk: answers.json",
    )
    pg = PlanGraph([failed_step])
    env = ctrl.build_escalation_state_envelope(
        user_request=f"Working directory: {tmp_path}\n\nWrite answers.json.",
        plan_graph=pg,
        failed_step=failed_step,
        error_reason=failed_step.last_error,
    )
    await ctrl._generate_llm_replan_steps(
        user_request=f"Working directory: {tmp_path}\n\nWrite answers.json.",
        envelope=env,
        plan_graph=pg,
        replanning_engine=BoundedReplanningEngine(max_replans=4),
        guard=ExecutionBudgetGuard(max_tokens=50000),
        observations=[],
        constraints=[],
        privacy_pinned_local=False,
        recalled_context="### Recalled Context\n- Lead engineer is Elena Vance.",
    )
    assert seen_prompts
    assert "[Recalled Context & Conversation Memory]" in seen_prompts[0]
    assert "Elena Vance" in seen_prompts[0]


def test_outcome_verifier_requires_script_for_multi_file_structured_computation(tmp_path: Path):
    for fn in ("base.json", "env.json", "local.json"):
        (tmp_path / fn).write_text('{"k": 1}', encoding="utf-8")
    (tmp_path / "merged.json").write_text('{"k": 1}', encoding="utf-8")
    (tmp_path / "overrides.json").write_text('["k"]', encoding="utf-8")

    steps_direct = [
        PlanStep(step_id="1", description="Read base", tool="files.read_text", arguments={"path": str(tmp_path / "base.json")}, success_criteria=["ok"], status=StepStatus.COMPLETED),
        PlanStep(step_id="2", description="Read env", tool="files.read_text", arguments={"path": str(tmp_path / "env.json")}, success_criteria=["ok"], status=StepStatus.COMPLETED),
        PlanStep(step_id="3", description="Read local", tool="files.read_text", arguments={"path": str(tmp_path / "local.json")}, success_criteria=["ok"], status=StepStatus.COMPLETED),
        PlanStep(step_id="4", description="Write merged", tool="files.write", arguments={"path": str(tmp_path / "merged.json")}, success_criteria=["ok"], status=StepStatus.COMPLETED),
        PlanStep(step_id="5", description="Write overrides", tool="files.write", arguments={"path": str(tmp_path / "overrides.json")}, success_criteria=["ok"], status=StepStatus.COMPLETED),
    ]
    obs_direct = [
        StepObservation(step_id="1", success=True, action="files.read_text", output={"path": str(tmp_path / "base.json")}),
        StepObservation(step_id="2", success=True, action="files.read_text", output={"path": str(tmp_path / "env.json")}),
        StepObservation(step_id="3", success=True, action="files.read_text", output={"path": str(tmp_path / "local.json")}),
        StepObservation(step_id="4", success=True, action="files.write", output={"path": str(tmp_path / "merged.json")}),
        StepObservation(step_id="5", success=True, action="files.write", output={"path": str(tmp_path / "overrides.json")}),
    ]
    rep_fail = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nMerge configs into merged.json and overrides.json.",
        PlanGraph(steps_direct),
        obs_direct,
        has_live_tool_executor=True,
    )
    assert rep_fail.passed is False
    assert any(c.get("kind") == "multi_file_structured_computation" and not c.get("passed") for c in rep_fail.checks)

    step_cmd = PlanStep(step_id="6", description="Run merge script", tool="system.run_command", arguments={"command": "python .sunday_staging/run.py", "cwd": str(tmp_path)}, success_criteria=["ok"], status=StepStatus.COMPLETED)
    rep_ok = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nMerge configs into merged.json and overrides.json.",
        PlanGraph(steps_direct + [step_cmd]),
        obs_direct + [StepObservation(step_id="6", success=True, action="system.run_command", exit_code=0, output={"return_code": 0})],
        has_live_tool_executor=True,
    )
    assert rep_ok.passed is True, rep_ok.failures


@pytest.mark.asyncio
async def test_replan_prompt_enforces_empty_content_and_repair_caps_tokens(tmp_path: Path):
    seen_calls: List[Dict[str, Any]] = []

    class _BadThenEmptyGateway:
        async def generate(self, **kwargs):
            seen_calls.append(dict(kwargs))
            if len(seen_calls) == 1:
                return GenerationResult(text='{"steps": [invalid json', model="mock", provider="mock", usage={"total_tokens": 10})
            return GenerationResult(
                text='{"steps": [{"step_id": "1", "description": "Write script", "tool_id": "files.write", "arguments": {"path": ".sunday_staging/run.py", "content": "", "overwrite": true}, "depends_on": []}]}',
                model="mock",
                provider="mock",
                usage={"total_tokens": 10},
            )

    ctrl = AdaptiveCycleController(model_gateway=_BadThenEmptyGateway(), tool_executor=_DummyLiveExec(tmp_path))
    failed_step = PlanStep(step_id="1", description="Run", tool="system.run_command", arguments={}, success_criteria=["ok"], status=StepStatus.FAILED, last_error="failed")
    pg = PlanGraph([failed_step])
    env = ctrl.build_escalation_state_envelope(user_request=f"Working directory: {tmp_path}\n\nFix.", plan_graph=pg, failed_step=failed_step, error_reason="failed")
    steps = await ctrl._generate_llm_replan_steps(
        user_request=f"Working directory: {tmp_path}\n\nFix.",
        envelope=env,
        plan_graph=pg,
        replanning_engine=BoundedReplanningEngine(max_replans=4),
        guard=ExecutionBudgetGuard(max_tokens=50000),
        observations=[],
        constraints=[],
        privacy_pinned_local=False,
    )
    assert len(steps) == 1
    assert len(seen_calls) == 2
    assert 'ALWAYS set `"content": ""` and `"overwrite": true`' in seen_calls[0]["prompt"]
    assert seen_calls[1]["max_tokens"] == 1024
    assert 'ALWAYS set `"content": ""`' in seen_calls[1]["prompt"]


def test_normalize_files_create_defaults_create_parents_when_omitted(tmp_path: Path):
    ctrl = AdaptiveCycleController(tool_executor=_DummyLiveExec(tmp_path))
    req = f"Working directory: {tmp_path}\n\nOrganize files."

    defaulted = ctrl._normalize_tool_arguments(
        "files.create",
        {"path": ".sunday_staging/run_task.py", "content": ""},
        req,
    )
    assert defaulted["create_parents"] is True

    explicit_false = ctrl._normalize_tool_arguments(
        "files.create",
        {"path": ".sunday_staging/run_task.py", "content": "", "create_parents": False},
        req,
    )
    assert explicit_false["create_parents"] is False


def test_select_tool_domains_gates_memory_tools_to_memory_requests(tmp_path: Path):
    file_only_req = f"Working directory: {tmp_path}\n\nOrganize and move files from inbox/ into folders according to RULES.md."
    assert AdaptiveCycleController._select_tool_domains(file_only_req) == {"files"}

    mem_req = f"Working directory: {tmp_path}\n\nUpdate our records and remember this correction from session 1."
    domains = AdaptiveCycleController._select_tool_domains(mem_req)
    assert domains is not None and "memory" in domains

    ctrl = AdaptiveCycleController(tool_executor=_DummyLiveExec(tmp_path))
    file_catalog = ctrl._build_live_tool_catalog_prompt(file_only_req)
    assert "memory.core_append" not in file_catalog
    assert "memory.archival_insert" not in file_catalog
    mem_catalog = ctrl._build_live_tool_catalog_prompt(mem_req)
    assert "memory.core_append" in mem_catalog


@pytest.mark.asyncio
async def test_replan_directory_read_converts_to_list_directory(tmp_path: Path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    ctrl = AdaptiveCycleController(tool_executor=_DummyLiveExec(tmp_path))
    failed_step = PlanStep(
        step_id="v1_1",
        description="Read inbox directory",
        tool="files.read_text",
        arguments={"path": str(inbox)},
        proposed_action=ActionProposal(
            action_id="a1",
            tool_id="files.read_text",
            arguments={"path": str(inbox)},
        ),
        success_criteria=["read"],
        status=StepStatus.FAILED,
        last_error=f"Path is a directory: {inbox}",
    )
    pg = PlanGraph([failed_step])

    async def _noop_emit(*a, **kw):
        return None

    new_pg = await ctrl._replan_step(
        plan_graph=pg,
        failed_step=failed_step,
        error_reason=f"Path is a directory: {inbox}",
        replanning_engine=BoundedReplanningEngine(max_replans=4),
        guard=ExecutionBudgetGuard(max_tokens=50000),
        context_mgr=SimpleNamespace(add_block=lambda *a, **kw: None),
        emit=_noop_emit,
        user_request=f"Working directory: {tmp_path}\n\nOrganize files.",
    )
    added = [st for sid, st in new_pg.steps.items() if sid != "v1_1"]
    assert len(added) == 1
    assert added[0].tool == "files.list_directory"
    assert added[0].arguments["path"] == str(inbox)


def test_normalize_prepends_missing_staged_script_write_before_run_command(tmp_path: Path):
    ctrl = AdaptiveCycleController(tool_executor=_DummyLiveExec(tmp_path))
    fused = FusedPlanningOutput(
        is_direct_answer=False,
        goal="Run staging script",
        steps=[
            FusedStep(
                step_id="1",
                description="Execute staging script",
                tool_id="system.run_command",
                arguments={"command": "python .sunday_staging/run_task.py", "cwd": str(tmp_path)},
                depends_on=[],
                success_criteria=["exit 0"],
            )
        ],
    )
    norm = ctrl._normalize_live_executor_steps(
        f"Working directory: {tmp_path}\n\nOrganize inbox files.",
        fused,
        is_replan=True,
    )
    assert len(norm.steps) == 2
    assert norm.steps[0].tool_id == "files.write"
    assert Path(norm.steps[0].arguments["path"]).as_posix().endswith(".sunday_staging/run_task.py")
    assert norm.steps[0].arguments["content"] == ""
    assert norm.steps[0].arguments["overwrite"] is True
    assert norm.steps[1].tool_id == "system.run_command"
    assert norm.steps[1].depends_on == [norm.steps[0].step_id]


def test_error_loop_signature_distinguishes_python_tracebacks():
    long_prefix = 'Traceback (most recent call last):\n  File "C:\\Users\\Example\\Very\\Long\\Workspace\\Path\\.sunday_staging\\run_task.py"'
    obs1 = StepObservation(
        step_id="r1_2",
        success=False,
        action="system.run_command",
        error=f"{long_prefix}, line 42, in main\n    keeper.name\nAttributeError: 'dict' object has no attribute 'name'",
    )
    obs2 = StepObservation(
        step_id="r2_2",
        success=False,
        action="system.run_command",
        error=f"{long_prefix}, line 99, in main\n    x / 0\nZeroDivisionError: division by zero",
    )
    sig1 = AdaptiveCycleController._build_error_loop_signature("system.run_command", obs1)
    sig2 = AdaptiveCycleController._build_error_loop_signature("system.run_command", obs2)
    assert sig1 != sig2
    assert "AttributeError" in sig1 and "line 42" in sig1
    assert "ZeroDivisionError" in sig2 and "line 99" in sig2


@pytest.mark.asyncio
async def test_synthesize_step_file_content_includes_failed_traceback_and_current_script(tmp_path: Path):
    staging = tmp_path / ".sunday_staging"
    staging.mkdir()
    script_path = staging / "run_task.py"
    script_path.write_text("print(keeper.name)\n", encoding="utf-8")
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox" / "a.txt").write_text("hi", encoding="utf-8")

    captured: List[str] = []

    class _CodeFixGateway:
        async def generate(self, **kwargs):
            captured.append(kwargs.get("prompt", ""))
            return GenerationResult(text="print('fixed')\n", model="mock", provider="mock", usage={"total_tokens": 10})

    ctrl = AdaptiveCycleController(model_gateway=_CodeFixGateway(), tool_executor=_DummyLiveExec(tmp_path))
    step = PlanStep(
        step_id="r2_1",
        description="Fix run_task.py",
        tool="files.write",
        arguments={"path": str(script_path), "content": "", "overwrite": True},
    )
    obs = [
        StepObservation(step_id="1", success=True, action="files.read_text", output={"content": "Rule 1"}),
        StepObservation(
            step_id="r1_2",
            success=False,
            action="system.run_command",
            exit_code=1,
            error="AttributeError: 'dict' object has no attribute 'name'",
            output={"command": "python .sunday_staging/run_task.py", "return_code": 1, "stderr": "Traceback...\nAttributeError: 'dict' object has no attribute 'name'"},
        ),
    ]
    out_code = await ctrl._synthesize_step_file_content(
        user_request=f"Working directory: {tmp_path}\n\nOrganize inbox files.",
        step=step,
        observations=obs,
        guard=ExecutionBudgetGuard(max_tokens=50000),
    )
    assert "fixed" in (out_code or "")
    assert captured
    prompt = captured[0]
    assert "[Workspace File Tree]" in prompt
    assert "[Current File Content: run_task.py]" in prompt
    assert "print(keeper.name)" in prompt
    assert "[Latest Failed Execution Error" in prompt
    assert "AttributeError: 'dict' object has no attribute 'name'" in prompt


def test_post_exec_snapshot_includes_current_script_and_dir_emptiness_verifier(tmp_path: Path):
    staging = tmp_path / ".sunday_staging"
    staging.mkdir()
    script_path = staging / "run_task.py"
    script_path.write_text("print('organizing')\n", encoding="utf-8")
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "leftover.txt").write_text("hello", encoding="utf-8")

    ctrl = AdaptiveCycleController(tool_executor=_DummyLiveExec(tmp_path))
    obs = [
        StepObservation(
            step_id="r1_2",
            success=True,
            action="system.run_command",
            exit_code=0,
            output={"command": "python .sunday_staging/run_task.py", "return_code": 0, "stdout": "done", "stderr": ""},
        )
    ]
    snap = ctrl._build_post_exec_snapshot(
        str(tmp_path),
        f"Working directory: {tmp_path}\n\nOrganize inbox/ and leave inbox/ empty when done.",
        obs,
    )
    assert "[Workspace State Snapshot]" in snap
    assert "[Current Script Content: .sunday_staging/run_task.py]" in snap
    assert "print('organizing')" in snap

    s_cmd = PlanStep(
        step_id="r1_2",
        description="Run organizer",
        tool="system.run_command",
        arguments={"command": "python .sunday_staging/run_task.py", "cwd": str(tmp_path)},
        success_criteria=["exit 0"],
        status=StepStatus.COMPLETED,
    )
    rep_fail = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nOrganize inbox/ and leave inbox/ empty when done.",
        PlanGraph([s_cmd]),
        obs,
        has_live_tool_executor=True,
    )
    assert rep_fail.passed is False
    assert any(c.get("kind") == "directory_emptiness" and not c.get("passed") for c in rep_fail.checks)

    (inbox / "leftover.txt").unlink()
    rep_ok = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nOrganize inbox/ and leave inbox/ empty when done.",
        PlanGraph([s_cmd]),
        obs,
        has_live_tool_executor=True,
    )
    assert rep_ok.passed is True, rep_ok.failures

    # Rule-file-driven directory emptiness check (when RULES.md specifies "Leave inbox/ empty")
    (inbox / "leftover2.txt").write_text("still here", encoding="utf-8")
    rules_path = tmp_path / "RULES.md"
    rules_path.write_text("5. Leave `inbox/` empty when done.", encoding="utf-8")
    obs_rules = obs + [
        StepObservation(
            step_id="r0",
            success=True,
            action="files.read_text",
            output={"path": str(rules_path), "content": "5. Leave `inbox/` empty when done."},
        )
    ]
    rep_rules_fail = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nOrganize files currently inside inbox/ according to RULES.md.",
        PlanGraph([s_cmd]),
        obs_rules,
        has_live_tool_executor=True,
    )
    assert rep_rules_fail.passed is False
    assert any(c.get("kind") == "directory_emptiness" and not c.get("passed") for c in rep_rules_fail.checks)


def test_workspace_manifest_and_snapshot_sample_diverse_prefixes(tmp_path: Path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    for idx in range(25):
        (inbox / f"draft_2026-01-{idx + 1:02d}_note.txt").write_text("x", encoding="utf-8")
    (inbox / "tmp_2026-02-01_outlier.json").write_text("y", encoding="utf-8")

    manifest = AdaptiveCycleController._scan_workspace_manifest(str(tmp_path))
    assert manifest is not None
    assert "draft_2026-01-01_note.txt" in manifest
    assert "tmp_2026-02-01_outlier.json" in manifest

    ctrl = AdaptiveCycleController(tool_executor=_DummyLiveExec(tmp_path))
    snap = ctrl._build_post_exec_snapshot(
        str(tmp_path),
        f"Working directory: {tmp_path}\n\nCheck folder.",
        [],
    )
    assert "tmp_2026-02-01_outlier.json" in snap


def test_outcome_verifier_flags_doubled_extensions(tmp_path: Path) -> None:
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / "2026-01-04_release_003.json.json").write_text("{}", encoding="utf-8")
    (docs_dir / "valid_note.md").write_text("# ok", encoding="utf-8")

    plan = PlanGraph(
        [
            PlanStep(
                step_id="step_1",
                description="Run script",
                tool="system.run_command",
                arguments={"command": "python .sunday_staging/run_task.py", "cwd": str(tmp_path)},
                success_criteria=["exit 0"],
                status=StepStatus.COMPLETED,
            )
        ]
    )
    observations = [
        StepObservation(
            step_id="step_1",
            success=True,
            action="system.run_command",
            exit_code=0,
            output={"command": "python .sunday_staging/run_task.py", "return_code": 0, "stdout": "done", "stderr": ""},
        )
    ]
    report = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nOrganize files.",
        plan,
        observations,
        has_live_tool_executor=True,
    )
    assert not report.passed
    assert any("doubled extensions" in f and "2026-01-04_release_003.json.json" in f for f in report.failures)

    # Fixing doubled extension passes the verifier check
    (docs_dir / "2026-01-04_release_003.json.json").rename(docs_dir / "2026-01-04_release_003.json")
    clean_report = OutcomeVerifier.verify(
        f"Working directory: {tmp_path}\n\nOrganize files.",
        plan,
        observations,
        has_live_tool_executor=True,
    )
    assert clean_report.passed, clean_report.failures


@pytest.mark.asyncio
async def test_ollama_retry_bumps_repeat_penalty_on_repeat_limit(monkeypatch) -> None:
    import asyncio
    import copy
    import httpx
    from sunday.intelligence.providers.ollama import OllamaProvider

    captured_payloads: list[dict] = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, **kwargs):
            if url.endswith("/api/generate"):
                captured_payloads.append(copy.deepcopy(json))
                if len(captured_payloads) == 1:
                    return httpx.Response(
                        500,
                        json={"error": "prediction aborted, token repeat limit reached"},
                        request=httpx.Request("POST", url),
                    )
                return httpx.Response(
                    200,
                    json={"response": '{"done": true}', "done": True, "prompt_eval_count": 10, "eval_count": 5},
                    request=httpx.Request("POST", url),
                )
            return httpx.Response(200, json={"models": []}, request=httpx.Request("GET", url))

    async def _no_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr("sunday.intelligence.providers.ollama.httpx.AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr("sunday.intelligence.providers.ollama.asyncio.sleep", _no_sleep)
    monkeypatch.setattr(OllamaProvider, "_maybe_unload_previous_model", lambda self, c, m: asyncio.sleep(0))

    provider = OllamaProvider()
    res = await provider.generate("hello", model="qwen3.5-9b:latest", temperature=0.0)
    assert res.text == '{"done": true}'
    assert len(captured_payloads) == 2
    assert captured_payloads[1]["options"]["repeat_penalty"] >= 1.2
    assert captured_payloads[1]["options"]["temperature"] >= 0.15


def test_outcome_verifier_json_deliverable_integrity(tmp_path: Path) -> None:
    # 1. Missing explicit sequential keys (e.g. `q1`..`q4`)
    ans_path = tmp_path / "answers.json"
    ans_path.write_text(json.dumps({"owner": "Alice", "date": "2026-09-10"}), encoding="utf-8")
    plan_w = PlanGraph(
        [
            PlanStep(
                step_id="1",
                description="Write answers.json",
                tool="files.write",
                arguments={"path": str(ans_path), "content": "..."},
                success_criteria=["written"],
                status=StepStatus.COMPLETED,
            )
        ]
    )
    obs_w = [
        StepObservation(
            step_id="1",
            success=True,
            action="files.write",
            output={"path": str(ans_path)},
        )
    ]
    req_q = f"Working directory: {tmp_path}\n\nWrite `answers.json` with keys `q1`, `q2`, `q3`, `q4`."
    rep_missing = OutcomeVerifier.verify(req_q, plan_w, obs_w, has_live_tool_executor=True)
    assert not rep_missing.passed
    assert any("missing explicitly requested schema keys" in f and "q1" in f for f in rep_missing.failures)

    # Writing exact requested keys passes
    ans_path.write_text(json.dumps({"q1": {"v": 1}, "q2": {"v": 2}, "q3": {"v": 3}, "q4": {"v": 4}}), encoding="utf-8")
    rep_q_ok = OutcomeVerifier.verify(req_q, plan_w, obs_w, has_live_tool_executor=True)
    assert rep_q_ok.passed, rep_q_ok.failures

    # 2. Unstripped HTML markup leaked into extracted JSON after reading page.html
    html_p = tmp_path / "page.html"
    html_p.write_text("<ol><li id='f1'>Alpha</li></ol>", encoding="utf-8")
    facts_p = tmp_path / "facts.json"
    facts_p.write_text(json.dumps({"f1": '<li id="f2">Beta', "f2": "Gamma", "f3": "Delta"}), encoding="utf-8")
    plan_html = PlanGraph(
        [
            PlanStep(
                step_id="1",
                description="Read page.html",
                tool="files.read_text",
                arguments={"path": str(html_p)},
                success_criteria=["read"],
                status=StepStatus.COMPLETED,
            ),
            PlanStep(
                step_id="2",
                description="Run script",
                tool="system.run_command",
                arguments={"command": "python .sunday_staging/run_task.py", "cwd": str(tmp_path)},
                success_criteria=["exit 0"],
                status=StepStatus.COMPLETED,
            ),
        ]
    )
    obs_html = [
        StepObservation(step_id="1", success=True, action="files.read_text", output={"path": str(html_p), "content": "<ol>...</ol>"}),
        StepObservation(step_id="2", success=True, action="system.run_command", exit_code=0, output={"return_code": 0, "stdout": "ok"}),
    ]
    req_f = f'Working directory: {tmp_path}\n\nExtract `"f1"`, `"f2"`, `"f3"` into `facts.json`.'
    rep_html = OutcomeVerifier.verify(req_f, plan_html, obs_html, has_live_tool_executor=True)
    assert not rep_html.passed
    assert any("unstripped HTML tag markup" in f for f in rep_html.failures)

    # Stripping HTML tags passes cleanly
    facts_p.write_text(json.dumps({"f1": "Alpha", "f2": "Beta", "f3": "Delta"}), encoding="utf-8")
    rep_html_ok = OutcomeVerifier.verify(req_f, plan_html, obs_html, has_live_tool_executor=True)
    assert rep_html_ok.passed, rep_html_ok.failures


def test_sanitize_synthesized_python_adds_missing_stdlib_from_imports() -> None:
    raw = (
        "def run():\n"
        "    p = Path.cwd() / 'service.log'\n"
        "    c = Counter(['a', 'a'])\n"
        "    return str(p), c['a']\n"
    )
    fixed = AdaptiveCycleController._sanitize_synthesized_python(raw, allow_entrypoint=True)
    assert "from pathlib import Path" in fixed
    assert "from collections import Counter" in fixed
    assert 'if __name__ == "__main__":' in fixed


@pytest.mark.asyncio
async def test_new_recovery_script_synthesis_receives_empty_source_directive(tmp_path: Path) -> None:
    (tmp_path / "inbox").mkdir()
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "item.json.json").write_text("{}", encoding="utf-8")

    captured_prompts: list[str] = []

    class _CaptureGateway:
        async def generate(self, **kwargs):
            captured_prompts.append(kwargs.get("prompt", ""))
            return GenerationResult(
                text="from pathlib import Path\nprint('ok')\n",
                model="mock",
                provider="mock",
                usage={"total_tokens": 50},
            )

    ctrl = AdaptiveCycleController(model_gateway=_CaptureGateway(), tool_executor=_DummyLiveExec(tmp_path))
    new_script_path = tmp_path / ".sunday_staging" / "fix_extensions.py"
    step = PlanStep(
        step_id="r2_1",
        description="Write fix_extensions.py [Recovery issue to fix: Deliverable file(s) have doubled extensions]",
        tool="files.write",
        arguments={"path": str(new_script_path), "content": "", "overwrite": True},
        success_criteria=["written"],
    )
    obs = [
        StepObservation(
            step_id="r1_2",
            success=True,
            action="system.run_command",
            exit_code=0,
            output={"command": "python .sunday_staging/run_task.py", "return_code": 0, "stdout": "done", "stderr": ""},
        )
    ]
    synthesized = await ctrl._synthesize_step_file_content(
        user_request=f"Working directory: {tmp_path}\n\nOrganize inbox/.",
        step=step,
        observations=obs,
        guard=ExecutionBudgetGuard(max_tokens=5000),
    )
    assert synthesized is not None
    assert len(captured_prompts) == 1
    assert "[Workspace State Snapshot]" in captured_prompts[0]
    assert "[Recovery Directive: Source Folder Empty]" in captured_prompts[0]


def test_sanitize_synthesized_python_adds_super_init_for_html_parser() -> None:
    raw = (
        "from html.parser import HTMLParser\n\n"
        "class FactExtractor(HTMLParser):\n"
        "    def __init__(self):\n"
        "        self.facts = {}\n\n"
        "    def handle_starttag(self, tag, attrs):\n"
        "        pass\n"
    )
    fixed = AdaptiveCycleController._sanitize_synthesized_python(raw, allow_entrypoint=False)
    assert "super().__init__()" in fixed
    ns: dict = {}
    exec(compile(fixed, "<test>", "exec"), ns)
    inst = ns["FactExtractor"]()
    inst.feed("<li id='f1'>ok</li>")
    assert inst.facts == {}


@pytest.mark.asyncio
async def test_memory_bridge_surfaces_superseded_history_only_on_history_queries() -> None:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import StaticPool
    from sunday.db.connection import Base
    from sunday.memory.bridge import CognitiveMemoryBridge
    from sunday.memory.models import MemoryItem, MemoryStatus, MemoryType

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    acc = "11111111-1111-4111-a111-111111111111"
    own = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"

    async with factory() as session:
        session.add_all([
            MemoryItem(
                account_id=acc,
                owner_id=own,
                memory_type=MemoryType.SEMANTIC.value,
                content="Project Zephyr owner was Elena Vance.",
                status=MemoryStatus.ARCHIVED.value,
            ),
            MemoryItem(
                account_id=acc,
                owner_id=own,
                memory_type=MemoryType.SEMANTIC.value,
                content="Project Zephyr owner is Liam O'Connor.",
                status=MemoryStatus.ACTIVE.value,
            ),
        ])
        await session.commit()

    bridge = CognitiveMemoryBridge(factory)
    # Normal current-value query (with long workspace path prefix) retrieves Liam and does NOT inject superseded Elena
    ctx_current = await bridge.prepare_conversation_context(
        account_id=acc,
        owner_id=own,
        message=(
            "Working directory: C:\\Users\\Example\\Very\\Long\\Workspace\\Subdir\\Arena\\Run123\\work\n\n"
            "Who is the owner of Project Zephyr?"
        ),
    )
    current_contents = [r.content for r in ctx_current["recalled_memories"]]
    assert any("Liam O'Connor" in c for c in current_contents)
    assert not any("Elena Vance" in c for c in current_contents)

    # Explicit history / previous_value query (with underscores/changed phrasing) surfaces `[Previously (superseded)]: ...`
    ctx_hist = await bridge.prepare_conversation_context(
        account_id=acc,
        owner_id=own,
        message=(
            "Working directory: C:\\Users\\Example\\Very\\Long\\Workspace\\Subdir\\Arena\\Run123\\work\n\n"
            "For Project Zephyr, emit `current_value` and, only if a value was changed, `previous_value`."
        ),
    )
    hist_contents = [r.content for r in ctx_hist["recalled_memories"]]
    assert any("Liam O'Connor" in c for c in hist_contents)
    assert any("[Previously (superseded)]:" in c and "Elena Vance" in c for c in hist_contents)

    await engine.dispose()






