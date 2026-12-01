"""Native Sunday pane runner for workspace inspection and optional local Ollama execution."""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path


def _summarize_workspace(cwd: Path, prompt: str) -> str:
    entries = []
    try:
        for item in sorted(cwd.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:25]:
            suffix = "/" if item.is_dir() else ""
            entries.append(f"{item.name}{suffix}")
    except Exception:
        entries = []
    return (
        f"[sunday-pane] workspace={cwd}\n"
        f"[sunday-pane] brief={prompt}\n"
        f"[sunday-pane] top_entries={', '.join(entries) if entries else '(empty)'}"
    )


def main() -> int:
    prompt = sys.argv[1] if len(sys.argv) > 1 else ""
    pane_id = sys.argv[2] if len(sys.argv) > 2 else "pane"
    cwd = Path(os.getcwd())
    print(f"[sunday-pane] pane={pane_id} cwd={cwd}")
    print(f"[sunday-pane] brief={prompt}")

    # Skip network calls during pytest or offline fast runs unless opted in
    if os.environ.get("SUNDAY_NATIVE_OLLAMA", "0") == "1":
        try:
            body = json.dumps(
                {
                    "model": os.environ.get("SUNDAY_NATIVE_MODEL", "qwen3.5:9b"),
                    "prompt": f"Workspace: {cwd}\nBrief: {prompt}\nGive a concise engineering plan (max 5 bullets).",
                    "stream": False,
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                "http://127.0.0.1:11434/api/generate",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                answer = str(data.get("response") or "").strip()
                if answer:
                    print(answer)
                    return 0
        except Exception as exc:
            print(f"[sunday-pane] local ollama unavailable ({exc}); returning workspace inspection")

    print(_summarize_workspace(cwd, prompt))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
