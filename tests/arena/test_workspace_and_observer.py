"""Tests for IsolatedWorkspaceManager and hash-chained TraceObserver."""

import json
from pathlib import Path

from benchmarks.sunday_arena.models import TraceCompleteness
from benchmarks.sunday_arena.runner.observer import TraceObserver, redact_secrets
from benchmarks.sunday_arena.runner.workspace import IsolatedWorkspaceManager


def test_workspace_isolation_and_sunday_env(tmp_path: Path):
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "input.csv").write_text("a,b\n1,2\n", encoding="utf-8")

    mgr = IsolatedWorkspaceManager(tmp_path / "workspaces")
    ctx = mgr.create_workspace("run_001", fixture)
    assert (ctx.work_dir / "input.csv").exists()
    assert "input.csv" in ctx.baseline_hashes

    env = mgr.sunday_isolated_env(ctx, port=8199)
    assert "arena_sunday.db" in env["SUNDAY_DATABASE_URL"]
    assert "arena_tokens.db" in env["SUNDAY_TOKEN_DB_URL"]
    assert "arena_autonomy_trust.db" in env["SUNDAY_AUTONOMY_DB"]
    assert "arena_routing_state.json" in env["SUNDAY_ROUTING_STATE_FILE"]
    assert env["SUNDAY_API_PORT"] == "8199"


def test_observer_secret_redaction_and_hash_chain(tmp_path: Path):
    trace_file = tmp_path / "trace.jsonl"
    obs = TraceObserver("run_xyz", trace_file)
    obs.record("run.started", {"api_key": "supersecret", "note": "Bearer abcdef1234567890"})
    obs.record("model.tool_proposed", {"call_id": "c1", "response_id": "r1"})
    obs.record("tool.executed", {"call_id": "c1"})
    obs.record("tool.result_returned", {"call_id": "c1"})
    obs.record("agent.completed", {"status": "done"})

    assert obs.verify_chain() is True
    completeness, valid = obs.evaluate_autonomy_trace()
    assert completeness == TraceCompleteness.COMPLETE
    assert valid is True

    raw = trace_file.read_text(encoding="utf-8")
    assert "supersecret" not in raw
    assert "abcdef1234567890" not in raw
    assert "[REDACTED]" in raw

    # Tamper with line 1 and ensure verify_chain detects it
    lines = raw.splitlines()
    tampered = json.loads(lines[0])
    tampered["payload"]["note"] = "tampered"
    lines[0] = json.dumps(tampered)
    trace_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert obs.verify_chain() is False


def test_redact_secrets_helper():
    data = {"token": "abc", "text": "key=sk-1234567890abcdef"}
    out = redact_secrets(data)
    assert out["token"] == "[REDACTED]"
    assert "sk-1234567890abcdef" not in out["text"]
