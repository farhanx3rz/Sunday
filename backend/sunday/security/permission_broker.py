"""Central PermissionBroker extending ExecutionPolicy for Phase 2 tool authorization."""

from __future__ import annotations

import hmac
import logging
import os
from pathlib import Path, PurePath
import sqlite3
from typing import Any, Dict, Iterable, Optional, Set, Union
from uuid import UUID

from sunday.cognition.schemas import ActionProposal, compute_canonical_proposal_hash
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from sunday.tools.contracts import (
    ExecutionLocation,
    IdempotencyBehavior,
    OfflineBehavior,
    SideEffectClass,
    ToolContract,
    ToolError,
)
from sunday.tools.registry import ToolRegistry

from .approvals import ApprovalStore, compute_bound_proposal_hash

logger = logging.getLogger(__name__)


class PermissionBroker(ExecutionPolicy):
    """Central authorization service evaluating tool contracts, scope, mode, locks, and approvals."""

    def __init__(
        self,
        registry: ToolRegistry,
        approval_store: Optional[ApprovalStore] = None,
        *,
        denied_tools: Optional[Iterable[str]] = None,
        auto_approved_tools: Optional[Iterable[str]] = None,
        autonomy_ledger: Optional[Any] = None,
    ) -> None:
        self.registry = registry
        self.approval_store = approval_store or ApprovalStore()
        self.denied_tools: Set[str] = set(denied_tools or [])
        self.auto_approved_tools: Set[str] = set(auto_approved_tools or [])
        self.autonomy_ledger = autonomy_ledger

    def _evaluate_earned_autonomy(
        self,
        contract: Any,
        ctx: Dict[str, Any],
        account_id: str,
    ) -> Dict[str, Any]:
        """Deterministic policy relating A1 earned autonomy to category-level approvals.

        Invariant: Earned autonomy (L2/L3) may ONLY relax eligible non-destructive
        reversible category approvals; it NEVER overrides global policy, offline_lock,
        read_only, disabled tools, destructive/external-mutating safeguards, or
        explicit human approval requirements. Kill-switch (L0) forces approval.
        """
        if self.autonomy_ledger is None:
            return {"kill_switch": False, "relax_category_approval": False, "level": None}
        category = str(ctx.get("autonomy_category") or getattr(contract, "category", None) or (contract.tool_id.split(".")[0] if "." in contract.tool_id else "general")).lower()
        cat_map = {
            "files": "files_mutation",
            "browser": "browser_automation",
            "desktop": "desktop_ops",
            "vision": "desktop_ops",
            "system": "code_patch",
            "research": "research",
            "skills": "general",
        }
        mapped_cat = cat_map.get(category, category)
        try:
            st = self.autonomy_ledger.get_category_card(mapped_cat)
        except (sqlite3.Error, OSError, ValueError, KeyError, RuntimeError) as exc:
            logger.warning("Autonomy ledger lookup failed for %s: %s", mapped_cat, exc)
            return {"kill_switch": False, "relax_category_approval": False, "level": None}

        level = int(st.get("level", 1))
        reason = str(st.get("last_transition_reason", "") or "").lower()
        kill_switch = level == 0 and ("kill" in reason or "emergency" in reason or "demot" in reason)
        if kill_switch or level <= 1:
            return {"kill_switch": kill_switch, "relax_category_approval": False, "level": level}

        eligible_non_destructive = (
            contract.side_effect_class == SideEffectClass.REVERSIBLE
            and not contract.requires_explicit_approval
        )
        return {
            "kill_switch": False,
            "relax_category_approval": bool(level >= 2 and eligible_non_destructive),
            "level": level,
        }

    def check_task(self, task_type: str, context: Optional[Dict[str, Any]] = None) -> ApprovalDecision:
        ctx = context or {}
        if str(ctx.get("offline_lock", "unlocked")).lower() == "locked" and task_type == "web_research":
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason="OFFLINE LOCK blocks cloud/web research tasks",
            )
        return ApprovalDecision(decision=PolicyDecision.ALLOW, reason="Task permitted")

    def check_network(self, host: str) -> ApprovalDecision:
        return ApprovalDecision(decision=PolicyDecision.ALLOW, reason=f"Network host '{host}' permitted by default")

    def check_tool(
        self,
        tool_name: Union[str, ActionProposal],
        context: Optional[Dict[str, Any]] = None,
    ) -> ApprovalDecision:
        """Evaluate the 9 Phase 2 broker criteria and return ALLOW, REQUIRE_APPROVAL, or DENY."""
        ctx = context or {}
        if isinstance(tool_name, ActionProposal):
            proposal = tool_name
            tid = proposal.tool_id
            args = proposal.arguments
            target_binding = proposal.target_binding
            proposal_hash = proposal.proposal_hash or compute_canonical_proposal_hash(
                tool_id=tid, arguments=args, target_binding=target_binding
            )
            action_sensitivity = proposal.privacy_classification
        else:
            tid = str(tool_name)
            args = dict(ctx.get("arguments") or {})
            target_binding = ctx.get("target_binding")
            proposal_hash = compute_canonical_proposal_hash(
                tool_id=tid, arguments=args, target_binding=target_binding
            )
            action_sensitivity = str(ctx.get("privacy_classification", "internal"))

        # 1. Registry lookup & enabled status
        contract: Optional[ToolContract] = self.registry.get(tid)
        if contract is None:
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason=f"Tool '{tid}' is not registered in the allowlisted registry",
                metadata={"code": "tool_not_found", "proposal_hash": proposal_hash},
            )
        if not contract.enabled:
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason=f"Tool '{tid}' is centrally disabled",
                metadata={"code": "tool_disabled", "proposal_hash": proposal_hash},
            )

        # 7. User policy deny list
        if tid in self.denied_tools:
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason=f"Tool '{tid}' denied by user policy",
                metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
            )

        # Open Interpreter-inspired strict read-only inspection mode (supersedes full_autonomy)
        if bool(ctx.get("read_only")) and contract.side_effect_class != SideEffectClass.NONE:
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason=f"Tool '{tid}' ({contract.side_effect_class.value}) blocked in read-only inspection mode",
                metadata={"code": "read_only_mode_blocked", "proposal_hash": proposal_hash},
            )

        from sunday.autonomy.registry import FULL_AUTONOMY_ONLY_TOOLS

        autonomy_mode = str(ctx.get("autonomy_mode", "restricted")).lower()
        is_full_autonomy_only = (
            tid in FULL_AUTONOMY_ONLY_TOOLS
            or (tid == "system.services" and str(args.get("action", "")).lower() in {"start", "stop", "restart"})
            or (tid == "system.packages" and str(args.get("action", "")).lower() == "install")
            or (tid == "windows.registry" and str(args.get("action", "")).lower() in {"set", "delete"})
            or (tid == "windows.task_schedule" and str(args.get("action", "")).lower() in {"create", "delete"})
        )
        if is_full_autonomy_only and autonomy_mode != "full_autonomy":
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason=f"Tool '{tid}' requires Full Autonomy mode (blocked in Restricted mode)",
                metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
            )
        if tid == "system.packages" and str(args.get("action", "")).lower() == "install":
            from sunday.core.config import settings as pkg_settings

            eff_lock = str(ctx.get("offline_lock", getattr(pkg_settings, "offline_lock", "unlocked"))).lower()
            if eff_lock == "locked":
                return ApprovalDecision(
                    decision=PolicyDecision.DENY,
                    reason="OFFLINE LOCK blocks system.packages install",
                    metadata={"code": "offline_lock_blocked", "proposal_hash": proposal_hash},
                )

        # 2 & 4. Target binding & path/scope restrictions
        if target_binding and ".." in PurePath(str(target_binding)).parts:
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason="Path traversal in target_binding rejected",
                metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
            )
        allowed_roots = ctx.get("approved_roots") or ctx.get("allowed_roots")
        if autonomy_mode == "full_autonomy":
            from sunday.intelligence.modes import get_all_system_roots

            all_roots = get_all_system_roots(device_environment=ctx.get("device_environment"))
            if allowed_roots:
                existing_norm = {str(r) for r in allowed_roots}
                allowed_roots = list(allowed_roots) + [r for r in all_roots if r not in existing_norm]
            else:
                allowed_roots = all_roots
        if allowed_roots and target_binding:
            target_str = str(target_binding)
            first_seg = target_str.replace("\\", "/").split("/")[0]
            is_logical_scheme = ":" in first_seg and not (len(first_seg) == 2 and first_seg[1] == ":")
            if not is_logical_scheme and not tid.startswith("files."):
                try:
                    t_resolved = Path(target_str).resolve(strict=False)
                    in_scope = any(
                        t_resolved == Path(str(root)).resolve(strict=False)
                        or t_resolved.is_relative_to(Path(str(root)).resolve(strict=False))
                        for root in allowed_roots
                    )
                except (OSError, ValueError, TypeError) as exc:
                    logger.warning("Path scope check failed: %s", exc)
                    in_scope = False
                if not in_scope:
                    return ApprovalDecision(
                        decision=PolicyDecision.DENY,
                        reason=f"Target '{target_str}' outside allowed resource scope",
                        metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                    )

        out_of_root_requires_approval = False
        if tid.startswith("files."):
            from sunday.files.path_safety import (
                DEFAULT_DENIED_SYSTEM_PATHS,
                PathSafetyError,
                PathSafetyGuard,
                _is_sensitive_system_path,
                check_raw_path_syntax,
            )

            path_keys = (
                "path",
                "source_path",
                "destination_path",
                "root_path",
                "file_a",
                "file_b",
                "output_path",
                "archive_path",
                "output_dir",
            )
            new_name = args.get("new_name")
            if new_name is not None:
                if any(ch in str(new_name) for ch in ("/", "\\", ":", "\x00")) or str(new_name) in {".", ".."}:
                    return ApprovalDecision(
                        decision=PolicyDecision.DENY,
                        reason="Unsafe rename target filename rejected",
                        metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                    )

            effective_roots = list(allowed_roots) if allowed_roots else None
            if (
                effective_roots is not None
                and ctx.get("staging_dir")
                and tid in {"files.read_text", "files.read_metadata", "files.hash", "files.parse_document", "files.compare"}
            ):
                effective_roots.append(str(Path(str(ctx["staging_dir"])) / "browser_downloads"))
            guard = PathSafetyGuard(effective_roots) if effective_roots else None
            path_candidates: List[str] = []
            for pkey in path_keys:
                pval = args.get(pkey)
                if pval:
                    path_candidates.append(str(pval))
            for sp in args.get("source_paths") or []:
                if sp:
                    path_candidates.append(str(sp))
            for ed in args.get("edits") or []:
                if isinstance(ed, dict) and ed.get("path"):
                    path_candidates.append(str(ed["path"]))
            for pval in path_candidates:
                try:
                    check_raw_path_syntax(pval)
                    if _is_sensitive_system_path(Path(pval).resolve(strict=False), DEFAULT_DENIED_SYSTEM_PATHS):
                        return ApprovalDecision(
                            decision=PolicyDecision.DENY,
                            reason="Access to sensitive/system path denied",
                            metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                        )
                    if guard is not None:
                        guard.resolve_and_validate(pval, must_exist=None)
                except PathSafetyError as exc:
                    if (
                        "outside approved roots" in str(exc)
                        and ctx.get("allow_out_of_root_with_approval", False)
                        and tid in {"files.move", "files.copy"}
                    ):
                        out_of_root_requires_approval = True
                    else:
                        return ApprovalDecision(
                            decision=PolicyDecision.DENY,
                            reason=exc.detail.message,
                            metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                        )

            if tid == "files.parse_document":
                from sunday.core.config import settings as doc_settings

                if args.get("allow_ocr") and not (
                    bool(ctx.get("allow_ocr"))
                    or bool(getattr(doc_settings, "document_allow_ocr", False))
                ):
                    return ApprovalDecision(
                        decision=PolicyDecision.DENY,
                        reason="Image OCR document conversion requires explicit document_allow_ocr permission",
                        metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                    )
                if args.get("allow_audio_transcription") and not (
                    bool(ctx.get("allow_audio_transcription"))
                    or bool(getattr(doc_settings, "document_allow_audio_transcription", False))
                ):
                    return ApprovalDecision(
                        decision=PolicyDecision.DENY,
                        reason="Audio transcription requires explicit document_allow_audio_transcription permission",
                        metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                    )
                doc_url = args.get("url")
                if doc_url:
                    if not args.get("allow_network") or not (
                        bool(ctx.get("allow_network_conversion"))
                        or bool(getattr(doc_settings, "document_allow_network_conversion", False))
                    ):
                        return ApprovalDecision(
                            decision=PolicyDecision.DENY,
                            reason="Network URL/YouTube document conversion requires explicit allow_network permission",
                            metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                        )
                    eff_lock = str(ctx.get("offline_lock", getattr(doc_settings, "offline_lock", "unlocked"))).lower()
                    if eff_lock == "locked":
                        return ApprovalDecision(
                            decision=PolicyDecision.DENY,
                            reason="OFFLINE LOCK blocks outbound URL/YouTube document conversion",
                            metadata={"code": "offline_lock_blocked", "proposal_hash": proposal_hash},
                        )
                    eff_mode = str(ctx.get("operating_mode", getattr(doc_settings, "operating_mode", "local"))).lower()
                    if eff_mode == "local":
                        return ApprovalDecision(
                            decision=PolicyDecision.DENY,
                            reason="LOCAL operating mode blocks outbound URL/YouTube document conversion",
                            metadata={"code": "mode_blocked", "proposal_hash": proposal_hash},
                        )
                    from sunday.browser.network_guard import BrowserNetworkError, BrowserNetworkGuard

                    try:
                        BrowserNetworkGuard.validate_url_static(
                            str(doc_url),
                            allowed_domains=ctx.get("allowed_domains"),
                            allowed_internal_hosts=ctx.get("allowed_internal_hosts"),
                            allow_local_files=False,
                        )
                    except BrowserNetworkError as exc:
                        return ApprovalDecision(
                            decision=PolicyDecision.DENY,
                            reason=exc.detail.message,
                            metadata={"code": exc.detail.code, "proposal_hash": proposal_hash},
                        )

        if tid.startswith("browser."):
            from sunday.browser.network_guard import BrowserNetworkError, BrowserNetworkGuard
            from sunday.files.path_safety import (
                DEFAULT_DENIED_SYSTEM_PATHS,
                PathSafetyError,
                PathSafetyGuard,
                _is_sensitive_system_path,
                check_raw_path_syntax,
            )

            url_val = args.get("url")
            if url_val:
                ctx_domains = ctx.get("allowed_domains")
                arg_domains = args.get("allowed_domains")
                if ctx_domains:
                    if arg_domains:
                        ctx_set = {str(d).strip().lower() for d in ctx_domains if str(d).strip()}
                        eff_domains = [str(d).strip() for d in arg_domains if str(d).strip().lower() in ctx_set] or list(ctx_domains)
                    else:
                        eff_domains = list(ctx_domains)
                else:
                    eff_domains = arg_domains
                try:
                    BrowserNetworkGuard.validate_url_static(
                        str(url_val),
                        allowed_domains=eff_domains,
                        allowed_internal_hosts=ctx.get("allowed_internal_hosts"),
                        allow_local_files=bool(ctx.get("allow_local_files")),
                        approved_roots=allowed_roots,
                    )
                except BrowserNetworkError as exc:
                    return ApprovalDecision(
                        decision=PolicyDecision.DENY,
                        reason=exc.detail.message,
                        metadata={"code": exc.detail.code, "proposal_hash": proposal_hash},
                    )
            if tid == "browser.upload" and args.get("file_path"):
                upath = str(args["file_path"])
                try:
                    check_raw_path_syntax(upath)
                    if _is_sensitive_system_path(Path(upath).resolve(strict=False), DEFAULT_DENIED_SYSTEM_PATHS):
                        return ApprovalDecision(
                            decision=PolicyDecision.DENY,
                            reason="Upload from sensitive/system path denied",
                            metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                        )
                    if allowed_roots:
                        PathSafetyGuard(allowed_roots).resolve_and_validate(upath, must_exist=None)
                except PathSafetyError as exc:
                    return ApprovalDecision(
                        decision=PolicyDecision.DENY,
                        reason=exc.detail.message,
                        metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                    )

        if tid in {"desktop.click_control", "desktop.fill_control", "desktop.send_keys"}:
            if not args.get("hwnd") or (tid == "desktop.send_keys" and not args.get("binding_token")):
                return ApprovalDecision(
                    decision=PolicyDecision.DENY,
                    reason=f"Tool '{tid}' requires explicit target window binding ('hwnd'); blind desktop input forbidden",
                    metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                )
        if tid == "desktop.handle_dialog" and args.get("file_path"):
            from sunday.files.path_safety import (
                DEFAULT_DENIED_SYSTEM_PATHS,
                PathSafetyError,
                PathSafetyGuard,
                _is_sensitive_system_path,
                check_raw_path_syntax,
            )
            fpath = str(args["file_path"])
            try:
                check_raw_path_syntax(fpath)
                if _is_sensitive_system_path(Path(fpath).resolve(strict=False), DEFAULT_DENIED_SYSTEM_PATHS):
                    return ApprovalDecision(
                        decision=PolicyDecision.DENY,
                        reason="Dialog file path points to denied sensitive/system location",
                        metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                    )
                if allowed_roots:
                    PathSafetyGuard(allowed_roots).resolve_and_validate(fpath, must_exist=None)
            except PathSafetyError as exc:
                return ApprovalDecision(
                    decision=PolicyDecision.DENY,
                    reason=exc.detail.message,
                    metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                )

        if tid == "vision.click_grounded":
            cand = args.get("candidate") or {}
            cand_conf = float(cand.get("confidence", 0.0)) if isinstance(cand, dict) else 0.0
            ctx_floor = float(ctx.get("min_confidence", 0.70))
            arg_conf = float(args.get("min_confidence", 0.70))
            min_conf = max(ctx_floor, arg_conf)
            if cand_conf < min_conf:
                return ApprovalDecision(
                    decision=PolicyDecision.DENY,
                    reason=f"Low-confidence visual candidate ({cand_conf:.2f} < {min_conf:.2f}) cannot authorize an action",
                    metadata={"code": "low_confidence", "proposal_hash": proposal_hash},
                )

        # 6. Operating mode & OFFLINE LOCK
        from sunday.core.network_policy import network_policy

        operating_mode = str(ctx.get("operating_mode", "local")).lower()
        durable_lock = network_policy.state_store.load().offline_lock.value.lower()
        offline_lock = "locked" if durable_lock == "locked" else str(ctx.get("offline_lock", "unlocked")).lower()
        if offline_lock == "locked" and contract.offline_behavior == OfflineBehavior.BLOCKED:
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason=f"OFFLINE LOCK is active: tool '{tid}' cannot execute",
                metadata={"code": "offline_lock_blocked", "proposal_hash": proposal_hash},
            )
        if operating_mode not in {m.lower() for m in contract.supported_operating_modes}:
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason=f"Tool '{tid}' not supported in operating mode '{operating_mode}'",
                metadata={"code": "mode_blocked", "proposal_hash": proposal_hash},
            )
        if tid.startswith("browser.") and operating_mode == "local" and args.get("url"):
            url_val = str(args["url"]).strip()
            from urllib.parse import urlparse
            from sunday.core.config import settings

            parsed_url = urlparse(url_val)
            scheme_l = (parsed_url.scheme or "").lower()
            host_l = (parsed_url.hostname or "").strip().lower().rstrip(".")
            allowed_internal = {
                str(h).strip().lower()
                for h in (ctx.get("allowed_internal_hosts") or [])
                if str(h).strip()
            }
            # Allow browser egress in LOCAL mode if allow_local_browser_egress is enabled in policy context/settings and Offline Lock is unlocked
            allow_local_browser = (
                bool(ctx.get("allow_local_browser_egress", getattr(settings, "allow_local_browser_egress", True)))
                and offline_lock == "unlocked"
            )
            if scheme_l in {"http", "https"} and not (host_l in allowed_internal and network_policy.is_loopback(url_val)):
                if not allow_local_browser:
                    return ApprovalDecision(
                        decision=PolicyDecision.DENY,
                        reason=f"LOCAL operating mode forbids external browser egress to '{url_val}'",
                        metadata={"code": "mode_blocked", "proposal_hash": proposal_hash},
                    )

        # 3. Privacy classification & STRICT LOCAL data-transfer guard
        sensitivity = (action_sensitivity or contract.data_sensitivity).lower()
        if (
            operating_mode == "local"
            and sensitivity in {"sensitive", "private"}
            and contract.execution_location == ExecutionLocation.CLOUD
            and contract.allow_result_upload
            and ctx.get("forbid_cloud_upload", False)
        ):
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason="STRICT LOCAL forbids uploading sensitive data to cloud tools",
                metadata={"code": "privacy_violation", "proposal_hash": proposal_hash},
            )

        # 1b. Paired device capability / availability constraint (never silently fall back)
        if contract.execution_location == ExecutionLocation.PAIRED_DEVICE:
            if ctx.get("require_device_connected") and not ctx.get("device_id"):
                return ApprovalDecision(
                    decision=PolicyDecision.DENY,
                    reason=f"Paired device tool '{tid}' requires a selected device_id",
                    metadata={"code": "device_unavailable", "proposal_hash": proposal_hash},
                )

        # 9. Idempotency / duplicate risk check
        if (
            contract.idempotency in {IdempotencyBehavior.NON_IDEMPOTENT, IdempotencyBehavior.IDEMPOTENCY_KEY_REQUIRED}
            and ctx.get("require_idempotency_key", False)
            and not ctx.get("idempotency_key")
        ):
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason=f"Tool '{tid}' requires an idempotency_key",
                metadata={"code": "validation_error", "proposal_hash": proposal_hash},
            )

        # 5 & 8. Side-effect category & exact hash-bound approval requirement
        target_exists_on_disk = False
        is_staging_target = False
        if tid in {"files.write", "files.edit", "files.copy", "files.move", "files.rename", "files.generate_document"}:
            dest_candidate = args.get("destination_path") or args.get("output_path") or args.get("path")
            if tid == "files.rename" and args.get("path") and args.get("new_name"):
                try:
                    dest_candidate = str(Path(str(args["path"])).parent / str(args["new_name"]))
                except (OSError, ValueError, TypeError) as exc:
                    logger.warning("Destination path resolution failed for %r: %s", args.get("path"), exc)
                    dest_candidate = None
            if dest_candidate:
                try:
                    resolved_dest = Path(str(dest_candidate)).resolve(strict=False)
                    target_exists_on_disk = resolved_dest.exists()
                    is_staging_target = ".sunday_staging" in resolved_dest.parts
                except (OSError, ValueError, TypeError) as exc:
                    logger.warning("Destination existence probe failed for %r: %s", dest_candidate, exc)
                    target_exists_on_disk = False

        file_mutation_needs_approval = (
            tid in {"files.write", "files.edit", "files.copy", "files.move", "files.rename", "files.generate_document"}
            and not is_staging_target
            and (
                tid == "files.edit"
                or bool(args.get("overwrite"))
                or bool(ctx.get("target_exists"))
                or (target_exists_on_disk and args.get("overwrite") is not False)
                or out_of_root_requires_approval
                or (tid == "files.rename" and bool(args.get("path") or args.get("new_name")))
                or (tid == "files.move" and bool(ctx.get("require_approval_for_move")))
            )
        )
        browser_needs_approval = (
            (tid == "browser.click" and (bool(args.get("is_submit_or_external")) or bool(args.get("is_login_or_account_action"))))
            or (tid == "browser.fill" and bool(args.get("is_login_or_account_action")))
            or (tid == "browser.upload")
        )
        desktop_needs_approval = (
            tid == "desktop.send_keys"
            or (
                tid in {"desktop.click_control", "desktop.fill_control", "desktop.handle_dialog"}
                and bool(args.get("is_external_or_destructive"))
            )
        )
        vision_needs_approval = tid == "vision.click_grounded"
        account_id = str(ctx.get("account_id", "default"))
        owner_id = str(ctx.get("owner_id", "default"))
        a1_policy = self._evaluate_earned_autonomy(contract, ctx, account_id)

        untrusted_taint_requires_approval = bool(ctx.get("untrusted_content_seen")) and (
            contract.side_effect_class in {SideEffectClass.DESTRUCTIVE, SideEffectClass.EXTERNAL_MUTATING}
            or tid in {
                "system.run_command",
                "desktop.send_keys",
                "desktop.hotkey",
                "desktop.launch_app",
                "desktop.click",
                "desktop.type_text",
                "vision.click_grounded",
                "code.execute",
                "system.restricted_action",
                "email.send",
                "email.unsubscribe",
                "channels.send_message",
                "files.delete",
                "files.delete_directory",
                "browser.upload",
            }
            or (tid == "browser.click" and bool(args.get("is_submit_or_external")))
        )

        approved_delete_paths = ctx.get("approved_delete_paths")
        unapproved_delete_target = False
        if (
            tid in {"files.delete", "files.trash", "files.delete_directory"}
            and approved_delete_paths is not None
        ):
            norm_approved = {
                os.path.normcase(os.path.abspath(str(p)))
                for p in approved_delete_paths
                if str(p).strip()
            }
            target_del_raw = str(args.get("path") or target_binding or "").strip()
            norm_target_del = os.path.normcase(os.path.abspath(target_del_raw)) if target_del_raw else ""
            if not norm_target_del or norm_target_del not in norm_approved:
                unapproved_delete_target = True

        protect_destructive = bool(ctx.get("protect_destructive", True))
        file_replace_protected = (
            tid in {"files.write", "files.edit", "files.copy", "files.move", "files.rename", "files.generate_document"}
            and not is_staging_target
            and (
                tid == "files.edit"
                or target_exists_on_disk
                or bool(args.get("overwrite"))
                or bool(ctx.get("target_exists"))
            )
        )
        destructive_protected = protect_destructive and (
            tid in {"files.delete", "files.trash", "files.delete_directory"}
            or file_replace_protected
        )
        shell_delete_reason: Optional[str] = None
        if (
            protect_destructive
            and not destructive_protected
            and tid in {"system.run_command", "terminal.run", "terminal.write"}
        ):
            from sunday.security.command_safety import is_strict_readonly_command

            is_ro, ro_reason = is_strict_readonly_command(
                str(args.get("command") or args.get("data") or args.get("text") or ""),
                argv=args.get("argv") if isinstance(args.get("argv"), (list, tuple)) else None,
            )
            if not is_ro:
                shell_delete_reason = ro_reason
                destructive_protected = True

        if (
            autonomy_mode == "full_autonomy"
            and not a1_policy["kill_switch"]
            and not untrusted_taint_requires_approval
            and not destructive_protected
            and not unapproved_delete_target
        ):
            needs_approval = False
        else:
            raw_needs = (
                contract.requires_explicit_approval
                or contract.side_effect_class in {SideEffectClass.DESTRUCTIVE, SideEffectClass.EXTERNAL_MUTATING}
                or file_mutation_needs_approval
                or browser_needs_approval
                or desktop_needs_approval
                or vision_needs_approval
                or untrusted_taint_requires_approval
                or (a1_policy["kill_switch"] and contract.side_effect_class != SideEffectClass.NONE)
            )
            if a1_policy["relax_category_approval"] and not file_mutation_needs_approval and not untrusted_taint_requires_approval:
                raw_needs = False
            needs_approval = raw_needs and (tid not in self.auto_approved_tools)

        if needs_approval:
            approval_receipt = ctx.get("approval_receipt")
            approval_id = ctx.get("approval_id")
            if approval_receipt or approval_id:
                try:
                    parsed_id = UUID(str(approval_id)) if approval_id else None
                    # Verify hash match & status without consuming yet (Executor consumes on execution)
                    rec = self.approval_store.get(parsed_id) if parsed_id else None
                    if rec is None and approval_receipt:
                        rec = self.approval_store.get_by_receipt(str(approval_receipt))
                    now_utc = self.approval_store._now()
                    if rec is not None:
                        receipt_ok = (not approval_receipt) or hmac.compare_digest(
                            str(rec.approval_receipt or ""), str(approval_receipt)
                        )
                        not_expired = rec.expires_at > now_utc
                        task_ok = (not ctx.get("task_id")) or str(rec.task_id) == str(ctx.get("task_id"))
                        step_ok = (not ctx.get("step_id")) or str(rec.step_id) == str(ctx.get("step_id"))
                        if rec.account_id != account_id or not task_ok or not receipt_ok:
                            return ApprovalDecision(
                                decision=PolicyDecision.DENY,
                                reason="Approval receipt scope or signature mismatch",
                                metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                            )
                        if rec.status.value in {"rejected", "revoked", "consumed", "invalidated"}:
                            return ApprovalDecision(
                                decision=PolicyDecision.DENY,
                                reason=f"Approval record is {rec.status.value}",
                                metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                            )
                        if rec.status.value == "approved" and not_expired:
                            expected_bound = compute_bound_proposal_hash(
                                tool_id=contract.tool_id,
                                tool_version=contract.version,
                                arguments=args,
                                target_binding=target_binding,
                                account_id=account_id,
                                execution_location=contract.execution_location.value,
                            )
                            if not hmac.compare_digest(expected_bound, str(rec.bound_hash or "")):
                                return ApprovalDecision(
                                    decision=PolicyDecision.DENY,
                                    reason="Proposal hash mismatch against approved parameters",
                                    metadata={"code": "proposal_hash_mismatch", "proposal_hash": proposal_hash},
                                )
                            if not step_ok:
                                return ApprovalDecision(
                                    decision=PolicyDecision.DENY,
                                    reason="Approval receipt step_id mismatch",
                                    metadata={"code": "permission_denied", "proposal_hash": proposal_hash},
                                )
                            return ApprovalDecision(
                                decision=PolicyDecision.ALLOW,
                                reason="Approved by valid hash-bound receipt",
                                requires_approval=False,
                                metadata={
                                    "proposal_hash": proposal_hash,
                                    "bound_hash": expected_bound,
                                    "approval_id": str(rec.approval_id),
                                },
                            )
                except (ValueError, ToolError):
                    pass

            task_id_raw = ctx.get("task_id")
            step_id_raw = str(ctx.get("step_id") or "step_1")
            if task_id_raw:
                task_uuid = task_id_raw if isinstance(task_id_raw, UUID) else UUID(str(task_id_raw))
                appr_reason_str = (
                    f"Tool '{tid}' requires human approval: {shell_delete_reason}"
                    if shell_delete_reason
                    else f"Tool '{tid}' ({contract.side_effect_class.value}) requires human approval"
                )
                pending = self.approval_store.create_pending(
                    task_id=task_uuid,
                    step_id=step_id_raw,
                    account_id=account_id,
                    owner_id=owner_id,
                    tool_id=contract.tool_id,
                    tool_version=contract.version,
                    arguments=args,
                    target_binding=target_binding,
                    execution_location=contract.execution_location.value,
                    reason=appr_reason_str,
                )
                return ApprovalDecision(
                    decision=PolicyDecision.REQUIRE_APPROVAL,
                    reason=pending.reason,
                    requires_approval=True,
                    metadata={
                        "approval_id": str(pending.approval_id),
                        "proposal_hash": pending.proposal_hash,
                        "bound_hash": pending.bound_hash,
                        "risk_category": contract.side_effect_class.value,
                        "execution_location": contract.execution_location.value,
                        **({"taint_enforced": True} if untrusted_taint_requires_approval else {}),
                    },
                )

            return ApprovalDecision(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                reason=f"Tool '{tid}' ({contract.side_effect_class.value}) requires human approval",
                requires_approval=True,
                metadata={
                    "proposal_hash": proposal_hash,
                    "risk_category": contract.side_effect_class.value,
                    "execution_location": contract.execution_location.value,
                    **({"taint_enforced": True} if untrusted_taint_requires_approval else {}),
                },
            )

        return ApprovalDecision(
            decision=PolicyDecision.ALLOW,
            reason=f"Allowed by PermissionBroker ({contract.execution_location.value})",
            requires_approval=False,
            metadata={
                "proposal_hash": proposal_hash,
                "risk_category": contract.side_effect_class.value,
                "execution_location": contract.execution_location.value,
            },
        )
