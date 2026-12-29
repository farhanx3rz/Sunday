"""Metacognitive progress evaluator and outcome verification.

Provides deterministic matching (exit code, output presence, regex, partial progress)
and operational reflection generation without private CoT leakage.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Union

from sunday.cognition.context import sanitize_observation_payload
from sunday.cognition.schemas import PlanStep, StepObservation, StepStatus

_RETURN_CODE_KEYS = frozenset({"return_code", "exit_code", "returncode"})
_BENIGN_ERROR_PHRASES = re.compile(
    r"\b(?:0|zero|no|without)\s+(?:errors?|failures?|failed)\b",
    flags=re.IGNORECASE,
)


def _extract_nested_return_codes(obj: Any, *, _depth: int = 0) -> List[int]:
    """Recursively extract integer return/exit codes from structured dict/list payloads."""
    if _depth > 6:
        return []
    codes: List[int] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in _RETURN_CODE_KEYS:
                if isinstance(v, bool):
                    continue
                if isinstance(v, int):
                    codes.append(v)
                elif isinstance(v, str) and v.strip().lstrip("+-").isdigit():
                    try:
                        codes.append(int(v.strip()))
                    except ValueError:
                        pass
            elif isinstance(v, (dict, list)):
                codes.extend(_extract_nested_return_codes(v, _depth=_depth + 1))
    elif isinstance(obj, list):
        for item in obj[:50]:
            if isinstance(item, (dict, list)):
                codes.extend(_extract_nested_return_codes(item, _depth=_depth + 1))
    return codes


def _contains_error_signal(text: str) -> bool:
    cleaned = _BENIGN_ERROR_PHRASES.sub("", text or "").lower()
    return "500 internal error" in cleaned or "failure" in cleaned or "error" in cleaned


class MetacognitiveEvaluator:
    """Evaluates step observations against success criteria."""

    FATAL_KEYWORDS = [
        "segmentation fault",
        "fatal error",
        "stack overflow",
        "out of memory",
        "core dumped",
    ]

    @staticmethod
    def truncate_observation(obs: str, head_bytes: int = 1000, tail_bytes: int = 4000) -> str:
        """Safely truncate massive observation text to head + tail."""
        if len(obs) <= (head_bytes + tail_bytes):
            return obs
        return obs[:head_bytes] + "\n... [TRUNCATED] ...\n" + obs[-tail_bytes:]

    @classmethod
    def evaluate_step(
        cls,
        criteria: Union[str, List[str]],
        observation: Union[str, StepObservation, Dict[str, Any]],
        exit_code: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Evaluate observation against criteria deterministically."""
        # 1. Normalize criteria and observation text
        crit_str = " ".join(criteria) if isinstance(criteria, list) else str(criteria)
        crit_lower = crit_str.lower()

        obs_text = ""
        effective_exit_code = exit_code
        obs_success: Optional[bool] = None
        obs_error: Optional[str] = None
        obs_output_obj: Any = None

        if isinstance(observation, str):
            obs_text = observation
        elif isinstance(observation, dict):
            obs_success = observation.get("success") if isinstance(observation.get("success"), bool) else None
            obs_error = str(observation.get("error")) if observation.get("error") else None
            obs_output_obj = observation.get("output") if "output" in observation else observation.get("result")
            if obs_output_obj is None and observation:
                obs_output_obj = observation
            obs_text = str(observation.get("output") or observation.get("result") or observation.get("error") or "")
            if effective_exit_code is None and "exit_code" in observation:
                effective_exit_code = observation["exit_code"]
        elif hasattr(observation, "output"):
            obs_success = getattr(observation, "success", None)
            obs_error = str(getattr(observation, "error", "")) if getattr(observation, "error", None) else None
            obs_output_obj = getattr(observation, "output", None)
            obs_text = str(obs_output_obj or obs_error or "")
            if effective_exit_code is None and hasattr(observation, "exit_code"):
                effective_exit_code = getattr(observation, "exit_code")

        obs_lower = obs_text.lower()

        # 2. Rule: Tool exit code override (exit_code != 0 marks failure even if stdout says Success)
        if effective_exit_code is not None and effective_exit_code != 0:
            return {
                "outcome": "FAILURE",
                "score": 0.0,
                "passed": False,
                "error": f"Tool exited with non-zero code {effective_exit_code}: {obs_text}",
                "recommendation": "Inspect tool error and adjust arguments",
                "reasoning": f"Tool execution failed with exit code {effective_exit_code}",
            }

        # 2a. Explicit tool failure override (even if exit_code == 0 or stdout looks empty/benign)
        if obs_success is False:
            err_detail = str(obs_error or obs_text or "Tool reported failure")
            return {
                "outcome": "FAILURE",
                "score": 0.0,
                "passed": False,
                "error": err_detail,
                "recommendation": "Inspect tool error and adjust arguments",
                "reasoning": "Tool observation explicitly reported success=False",
            }

        # 2b. Rule: Structured successful tool dict output — inspect nested return codes, emptiness, crashes & contradictions
        if (
            isinstance(obs_output_obj, dict)
            and obs_success is True
            and (effective_exit_code is None or effective_exit_code == 0)
            and not obs_error
        ):
            nested_codes = _extract_nested_return_codes(obs_output_obj)
            non_zero_codes = [c for c in nested_codes if c != 0]
            if non_zero_codes:
                rc = non_zero_codes[0]
                stdout_txt = str(obs_output_obj.get("stdout") or "").strip()
                stderr_txt = str(obs_output_obj.get("stderr") or "").strip()
                combined_parts = [p for p in (stdout_txt, stderr_txt) if p]
                err_detail = "\n".join(combined_parts)[:1500]
                return {
                    "outcome": "FAILURE",
                    "score": 0.0,
                    "passed": False,
                    "error": f"Command exited with return_code {rc}" + (f":\n{err_detail}" if err_detail else ""),
                    "recommendation": "Inspect command stderr/stdout and adjust arguments",
                    "reasoning": f"Subprocess returned non-zero return_code {rc}",
                }

            requires_evidence = any(
                tok in crit_lower for tok in ("content", "verify", "file", "created", "output", "exists", "stdout", "result")
            )
            if not obs_output_obj and requires_evidence:
                return {
                    "outcome": "FAILURE",
                    "score": 0.0,
                    "passed": False,
                    "error": "Empty structured output returned when positive evidence was required",
                    "recommendation": "Check command output channels",
                    "reasoning": "Criteria required evidence but structured output was empty",
                }

            # Inspect text fields inside structured output for fatal/error/contradiction signals
            text_blob = " ".join(
                str(obs_output_obj.get(k) or "")
                for k in ("stdout", "stderr", "error", "message", "status")
                if obs_output_obj.get(k)
            ).strip()
            blob_lower = text_blob.lower()
            if any(k in blob_lower for k in cls.FATAL_KEYWORDS):
                return {
                    "outcome": "FAILURE",
                    "score": 0.0,
                    "passed": False,
                    "error": text_blob[:1500],
                    "recommendation": "Fatal crash detected in structured output.",
                    "reasoning": "Fatal keyword detected in structured tool output",
                }
            if obs_output_obj.get("passed") is False or obs_output_obj.get("ok") is False or (
                "exists" in crit_lower and obs_output_obj.get("exists") is False
            ):
                return {
                    "outcome": "FAILURE",
                    "score": 0.0,
                    "passed": False,
                    "error": text_blob or str(obs_output_obj)[:500],
                    "recommendation": "Structured output contradicted step criteria",
                    "reasoning": "Structured output reported passed=False, ok=False, or exists=False",
                }
            if _contains_error_signal(text_blob):
                has_succ = any(tok in blob_lower for tok in ("success", "created", "exists", "completed"))
                return {
                    "outcome": "PARTIAL" if has_succ else "FAILURE",
                    "score": 0.5 if has_succ else 0.0,
                    "passed": False,
                    "error": text_blob[:1500],
                    "recommendation": "Review error/mixed output in structured tool response",
                    "reasoning": "Structured tool output contained error indicators",
                }

            return {
                "outcome": "SUCCESS",
                "score": 1.0,
                "passed": True,
                "error": None,
                "recommendation": None,
                "reasoning": "Observation satisfied success criteria",
            }

        # 3. Rule: Fatal crash override
        if any(k in obs_lower for k in cls.FATAL_KEYWORDS):
            return {
                "outcome": "FAILURE",
                "score": 0.0,
                "passed": False,
                "error": obs_text,
                "recommendation": "Fatal crash detected. Do not re-execute identical command.",
                "reasoning": f"Sanity check override: fatal keyword in observation: {obs_text}",
            }

        # 4. Rule: Empty observation check when criteria required output
        if (
            "content" in crit_lower
            or "verify" in crit_lower
            or "file" in crit_lower
            or "created" in crit_lower
            or "output" in crit_lower
            or "exists" in crit_lower
        ) and not obs_text.strip():
            return {
                "outcome": "FAILURE",
                "score": 0.0,
                "passed": False,
                "error": "Empty observation returned when positive content was required",
                "recommendation": "Check command output channels",
                "reasoning": "Criteria required content but observation was empty",
            }

        # 5. Rule: Explicit error detection & ambiguous output
        has_error = _contains_error_signal(obs_lower)
        has_success = "success" in obs_lower or "created" in obs_lower or "exists" in obs_lower or "completed" in obs_lower

        if has_error and has_success:
            # Ambiguous output: score < 0.7
            return {
                "outcome": "PARTIAL",
                "score": 0.5,
                "passed": False,
                "error": obs_text,
                "recommendation": "Review mixed success/error output",
                "reasoning": "Ambiguous output containing both success and error indicators",
            }

        if has_error:
            return {
                "outcome": "FAILURE",
                "score": 0.0,
                "passed": False,
                "error": obs_text,
                "recommendation": "Resolve reported error before retry",
                "reasoning": f"Execution reported failure: {obs_text}",
            }

        # 6. Rule: Partial progress detection
        if "partial" in obs_lower or ("created" in crit_lower and "exists" not in obs_lower and "created" not in obs_lower):
            return {
                "outcome": "PARTIAL",
                "score": 0.5,
                "passed": False,
                "recommendation": "Retry step with adjusted parameters",
                "reasoning": "Partial progress detected against criteria",
            }

        # 7. Success
        return {
            "outcome": "SUCCESS",
            "score": 1.0,
            "passed": True,
            "error": None,
            "recommendation": None,
            "reasoning": "Observation satisfied success criteria",
        }

    @staticmethod
    def evaluate_goal(steps: Sequence[PlanStep]) -> bool:
        """Determine if overall plan satisfied the goal (all steps completed)."""
        if not steps:
            return False
        return all(
            (s.status.value if isinstance(s.status, StepStatus) else str(s.status).lower()) == "completed"
            for s in steps
        )

    @staticmethod
    def _format_tool_output_summary(action: Optional[str], output: Dict[str, Any]) -> str:
        """Format a structured tool output dictionary into a concise human-readable line."""
        prefix = f"{action}: " if action else ""
        if "entries" in output and "total_entries" in output:
            entries = output.get("entries") or []
            names = []
            for e in entries[:25]:
                if isinstance(e, dict):
                    nm = str(e.get("name", "?"))
                    if e.get("is_junction"):
                        names.append(f"{nm}/ [junction]")
                    elif e.get("is_symlink"):
                        names.append(f"{nm}/ [symlink]")
                    elif e.get("is_dir"):
                        names.append(f"{nm}/")
                    else:
                        sz = e.get("size_bytes")
                        names.append(f"{nm} ({sz} B)" if isinstance(sz, int) else nm)
                else:
                    names.append(str(e))
            more = f" (+{len(entries) - 25} more)" if len(entries) > 25 else ""
            return f"{prefix}Listed {output.get('total_entries', len(entries))} entries in {output.get('path', '.')}: {', '.join(names)}{more}"
        if "matches" in output and "total_matches" in output:
            matches = output.get("matches") or []
            names = [str(m.get("name", m.get("path", m)) if isinstance(m, dict) else m) for m in matches[:10]]
            return f"{prefix}Found {output.get('total_matches', len(matches))} matches in {output.get('root_path', '.')}: {', '.join(names)}"
        if "worker_id" in output and "capability" in output:
            return (
                f"{prefix}worker_id={output.get('worker_id')}, "
                f"capability={output.get('capability')}, "
                f"executed_at={output.get('executed_at')}"
            )
        if "utc_iso" in output:
            return f"{prefix}utc_iso={output.get('utc_iso')}, operating_mode={output.get('operating_mode')}"
        if "command" in output and "return_code" in output:
            cmd_str = " ".join(str(output.get("command", "") or "").split())
            if len(cmd_str) > 160:
                cmd_str = cmd_str[:157].rstrip() + "..."
            rc = output.get("return_code")
            raw_out = str(output.get("stdout", "") or "").strip()
            raw_err = str(output.get("stderr", "") or "").strip()
            stream_label = "stdout" if raw_out else ("stderr" if raw_err else "")
            body = raw_out if raw_out else raw_err
            header = f"{prefix}command `{cmd_str}` (exit code {rc})"
            if not body:
                return header
            max_body_chars = 1200
            truncated = False
            if len(body) > max_body_chars:
                cut = body.rfind("\n", 0, max_body_chars)
                if cut <= 0:
                    cut = body.rfind(" ", 0, max_body_chars)
                body = body[:cut if cut > 0 else max_body_chars].rstrip()
                truncated = True
            suffix = "\n... (truncated)" if truncated else ""
            return f"{header} — {stream_label}:\n```text\n{body}{suffix}\n```"
        if "chunks" in output and "path" in output:
            chunks = output.get("chunks") or []
            preview = ""
            md_preview = str(output.get("markdown_content") or "").replace("\n", " ").strip()[:240]
            if md_preview:
                preview = f" — preview: {md_preview}"
            elif chunks and isinstance(chunks[0], dict):
                preview_text = str(chunks[0].get("text", "")).replace("\n", " ").strip()[:240]
                if preview_text:
                    preview = f" — preview: {preview_text}"
            engine = output.get("converter_engine")
            engine_suffix = f", engine={engine}" if engine else ""
            return f"{prefix}Parsed {output.get('path')} ({output.get('format')}, {len(chunks)} chunks{engine_suffix}){preview}"
        if "identical" in output and ("file_a" in output or "file_b" in output or "diff_lines" in output):
            diff_sample = "; ".join(str(line).strip() for line in (output.get("diff_lines") or [])[:4])
            diff_suffix = f", diff=[{diff_sample}]" if diff_sample else ""
            return (
                f"{prefix}identical={output.get('identical')}, "
                f"file_a={output.get('file_a')}, file_b={output.get('file_b')}{diff_suffix}"
            )
        if "deleted" in output and "path" in output:
            return f"{prefix}path={output.get('path')}, deleted={output.get('deleted')}, verified={output.get('verified')}"
        if "digest" in output and "path" in output:
            return f"{prefix}path={output.get('path')}, {output.get('algorithm', 'sha256')}={str(output.get('digest'))[:16]}..."
        if "content" in output and "path" in output:
            snippet = str(output.get("content", "")).replace("\n", " ").strip()[:200]
            return f"{prefix}Read {output.get('path')} ({output.get('size_bytes', 0)} bytes): {snippet}"
        if "path" in output or "output_path" in output:
            target_path = output.get("output_path") or output.get("path")
            parts = [f"path={target_path}"]
            if output.get("sha256"):
                parts.append(f"sha256={str(output['sha256'])[:16]}...")
            if output.get("size_bytes") is not None:
                parts.append(f"size_bytes={output['size_bytes']}")
            if output.get("verified") is not None:
                parts.append(f"verified={output['verified']}")
            return f"{prefix}{', '.join(parts)}"

        # Phase 4 browser.* outputs
        if action and action.startswith("browser."):
            bparts: List[str] = []
            st = output.get("state")
            if isinstance(st, dict):
                if st.get("title"):
                    bparts.append(f"title={str(st['title'])[:60]!r}")
                if st.get("url"):
                    bparts.append(f"url={str(st['url'])[:100]}")
            if output.get("visible_text"):
                v_snip = " ".join(str(output["visible_text"]).split())[:220]
                if v_snip:
                    bparts.append(f"visible_text={v_snip!r}")
            if "headings" in output and isinstance(output["headings"], list) and output["headings"]:
                h_sample = [
                    str(h.get("text", h) if isinstance(h, dict) else h).strip()[:50]
                    for h in output["headings"][:4]
                ]
                bparts.append(f"headings={len(output['headings'])} ({'; '.join(h_sample)})")
            dl = output.get("download")
            if isinstance(dl, dict) and dl.get("staging_path"):
                bparts.append(f"download={dl['staging_path']} (safe_doc={dl.get('safe_for_document_tools')})")
            if "tables" in output and isinstance(output["tables"], list):
                bparts.append(f"tables={len(output['tables'])}")
            if "links" in output and isinstance(output["links"], list):
                bparts.append(f"links={len(output['links'])}")
            if "items" in output and isinstance(output["items"], list) and output["items"]:
                bparts.append(f"items={len(output['items'])}")
            if output.get("pages_crawled") and int(output["pages_crawled"]) > 1:
                bparts.append(f"pages_crawled={output['pages_crawled']}")
            pag = output.get("pagination")
            if isinstance(pag, dict) and (pag.get("current_page") or pag.get("text")):
                bparts.append(f"page={pag.get('current_page')}/{pag.get('total_pages') or '?'}")
            if "interactive_elements" in output and isinstance(output["interactive_elements"], list):
                bparts.append(f"elements={len(output['interactive_elements'])}")
            if "hidden_injection_warnings" in output and output["hidden_injection_warnings"]:
                bparts.append(f"injection_warnings={len(output['hidden_injection_warnings'])}")
            if output.get("local_path"):
                bparts.append(f"screenshot={output['local_path']}")
            if "verified" in output:
                bparts.append(f"verified={output['verified']}")
            if bparts:
                return f"{prefix}{', '.join(bparts)}"

        # Phase 5 desktop.* outputs
        if action and action.startswith("desktop."):
            dparts: List[str] = []
            if "windows" in output and isinstance(output["windows"], list):
                sample = [f"{w.get('title', '?')}[hwnd={w.get('hwnd')}]" for w in output["windows"][:3] if isinstance(w, dict)]
                dparts.append(f"windows={output.get('total_count', len(output['windows']))}" + (f" ({'; '.join(sample)})" if sample else ""))
            win = output.get("window")
            if isinstance(win, dict):
                dparts.append(f"window={win.get('title', '')[:40]!r} hwnd={win.get('hwnd')}")
            if "controls" in output and isinstance(output["controls"], list):
                dparts.append(f"controls={len(output['controls'])}")
            if "text_value" in output:
                dparts.append(f"text={str(output['text_value'])[:120]!r}")
            if "method_used" in output:
                dparts.append(f"method={output['method_used']}")
            if "state_changed" in output:
                dparts.append(f"state_changed={output['state_changed']}")
            if output.get("local_path"):
                dparts.append(f"screenshot={output['local_path']}")
            if dparts:
                return f"{prefix}{', '.join(dparts)}"

        # Phase 6 vision.* outputs (never include raw base64 in reflection)
        if action and action.startswith("vision."):
            vparts: List[str] = []
            if output.get("screenshot_id"):
                vparts.append(f"screenshot_id={output['screenshot_id']}")
            if output.get("width") and output.get("height"):
                vparts.append(f"{output['width']}x{output['height']}")
            if "redacted_regions_count" in output:
                vparts.append(f"redacted={output['redacted_regions_count']}")
            if output.get("engine"):
                items = output.get("items") or []
                txt_prev = str(output.get("full_text", "")).replace("\n", " ").strip()[:120]
                vparts.append(f"ocr_items={len(items)} text={txt_prev!r}")
            best = output.get("best_candidate")
            if isinstance(best, dict):
                vparts.append(
                    f"best=({best.get('confidence')}, px={best.get('center_px')})"
                )
            if "actionable" in output:
                vparts.append(f"actionable={output['actionable']} model={output.get('model_used')}")
            if "visual_changed" in output:
                vparts.append(f"visual_changed={output['visual_changed']} dhash_dist={output.get('dhash_distance')}")
            if "clicked" in output:
                vparts.append(f"clicked=({output.get('screen_x')},{output.get('screen_y')}) conf={output.get('confidence')}")
            if vparts:
                return f"{prefix}{', '.join(vparts)}"

        sanitized = sanitize_observation_payload(output, max_str_chars=180)
        compact = ", ".join(f"{k}={v}" for k, v in list(sanitized.items())[:5])
        return f"{prefix}{compact[:240]}"

    @classmethod
    def generate_reflection(cls, observations: Sequence[Union[StepObservation, Dict[str, Any]]]) -> str:
        """Generate concise operational reflection notes with zero CoT leakage."""
        completed_count = 0
        detail_lines: List[str] = []
        for o in observations:
            if isinstance(o, dict):
                status = o.get("status")
                success = o.get("success")
                output = o.get("output")
                action = o.get("action")
            else:
                status = getattr(o, "status", None)
                success = getattr(o, "success", None)
                output = getattr(o, "output", None)
                action = getattr(o, "action", None)

            status_str = status.value if isinstance(status, StepStatus) else (str(status).lower() if status is not None else "")
            if status_str == "completed" or (status is None and success is True):
                completed_count += 1

            if success is True and isinstance(output, dict) and output:
                detail_lines.append(cls._format_tool_output_summary(action, output))

        reflection = f"Completed {completed_count} of {len(observations)} planned operations successfully."
        if detail_lines:
            reflection = reflection + "\n" + "\n".join(detail_lines)

        # Strip explicit private CoT tags/prefixes rather than clobbering legitimate words in outputs
        reflection = re.sub(r"<think>[\s\S]*?</think>", "", reflection, flags=re.IGNORECASE)
        reflection = re.sub(r"<thought>[\s\S]*?</thought>", "", reflection, flags=re.IGNORECASE)
        reflection = re.sub(r"</?(?:think|thought)>", "", reflection, flags=re.IGNORECASE)
        reflection = re.sub(
            r"\b(?:chain[_\s]of[_\s]thought|internal\s+thought|my\s+thought\s+process|reasoning[_\s]content)\s*:\s*[^\n]*",
            "",
            reflection,
            flags=re.IGNORECASE,
        ).strip()
        if "<think>" in reflection.lower() or "<thought>" in reflection.lower():
            return f"Completed {completed_count} of {len(observations)} planned operations."
        return reflection
