"""B1: Calibrated Competence Self-Model with Beta-Binomial Prediction and Reliability Report."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import hmac
import os
import threading
from typing import Any, Dict, List, Optional

from ._chain_utils import canonical_json, connect_wal, resolve_autonomy_db


def _provenance_secret() -> bytes:
    raw = os.environ.get("SUNDAY_PROVENANCE_SECRET")
    if raw:
        return raw.encode("utf-8")
    env_mode = os.environ.get("SUNDAY_ENV", "").strip().lower()
    if env_mode in {"prod", "production"}:
        raise RuntimeError("SUNDAY_PROVENANCE_SECRET is required in production")
    return b"sunday-b1-dev-only-secret-do-not-use-in-prod"


def _compute_observation_provenance(
    *,
    task_class: str,
    predicted_local_prob: float,
    actual_success: int,
    execution_mode: str,
    task_id: str,
    event_id: str,
    verified_source: str,
    timestamp: str,
) -> str:
    payload = canonical_json(
        {
            "task_class": task_class,
            "predicted_local_prob": round(float(predicted_local_prob), 6),
            "actual_success": int(actual_success),
            "execution_mode": execution_mode,
            "task_id": task_id,
            "event_id": event_id,
            "verified_source": verified_source,
            "timestamp": timestamp,
        }
    )
    return hmac.new(_provenance_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


class CalibratedCompetenceModel:
    """Predicts local task success probability from verified history and measures honest calibration."""

    PRIOR_ALPHA = 2.0
    PRIOR_BETA = 2.0
    DECAY = 0.95

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = resolve_autonomy_db(db_path)
        self._lock = threading.Lock()
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS competence_observations (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        account_id TEXT NOT NULL DEFAULT 'default',
                        task_class TEXT NOT NULL,
                        predicted_local_prob REAL NOT NULL,
                        actual_success INTEGER NOT NULL,
                        execution_mode TEXT NOT NULL DEFAULT 'local',
                        model_provider TEXT DEFAULT '',
                        model_name TEXT DEFAULT '',
                        capability_id TEXT DEFAULT '',
                        task_id TEXT DEFAULT '',
                        event_id TEXT DEFAULT '',
                        verified_source TEXT DEFAULT 'canonical_outcome_event',
                        provenance_hash TEXT DEFAULT '',
                        timestamp TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS ix_comp_obs_class_seq
                        ON competence_observations(task_class, seq);
                    """
                )
                cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(competence_observations)").fetchall()}
                for col_name, ddl in (
                    ("account_id", "TEXT NOT NULL DEFAULT 'default'"),
                    ("model_provider", "TEXT DEFAULT ''"),
                    ("model_name", "TEXT DEFAULT ''"),
                    ("capability_id", "TEXT DEFAULT ''"),
                    ("event_id", "TEXT DEFAULT ''"),
                    ("verified_source", "TEXT DEFAULT 'canonical_outcome_event'"),
                    ("provenance_hash", "TEXT DEFAULT ''"),
                ):
                    if col_name not in cols:
                        conn.execute(f"ALTER TABLE competence_observations ADD COLUMN {col_name} {ddl}")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_comp_obs_event_id ON competence_observations(account_id, event_id)"
                )
                conn.commit()

    def _row_has_valid_provenance(self, row: Any) -> bool:
        keys = set(row.keys())
        prov = str(row["provenance_hash"] or "") if "provenance_hash" in keys else ""
        src = str(row["verified_source"] or "") if "verified_source" in keys else ""
        ev_id = str(row["event_id"] or "") if "event_id" in keys else ""
        if not prov or src in {"", "direct_sql_seed", "forged", "client_unverified", "live_api"}:
            return False
        expected = _compute_observation_provenance(
            task_class=str(row["task_class"]),
            predicted_local_prob=float(row["predicted_local_prob"]),
            actual_success=int(row["actual_success"]),
            execution_mode=str(row["execution_mode"] or "local"),
            task_id=str(row["task_id"] or ""),
            event_id=ev_id,
            verified_source=src,
            timestamp=str(row["timestamp"]),
        )
        return hmac.compare_digest(prov, expected)

    def verify_provenance(self) -> Dict[str, Any]:
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                rows = conn.execute("SELECT * FROM competence_observations ORDER BY seq ASC").fetchall()
        forged_seqs = [int(r["seq"]) for r in rows if not self._row_has_valid_provenance(r)]
        return {
            "valid": len(forged_seqs) == 0,
            "total_rows": len(rows),
            "verified_rows": len(rows) - len(forged_seqs),
            "forged_or_seeded_rows": len(forged_seqs),
            "forged_seqs": forged_seqs,
        }

    def predict_local_confidence(self, task_class: str) -> Dict[str, Any]:
        cls_key = str(task_class or "general").strip().lower() or "general"
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                rows = conn.execute(
                    "SELECT * FROM competence_observations WHERE task_class = ? AND execution_mode = 'local' ORDER BY seq ASC",
                    (cls_key,),
                ).fetchall()
        rows = [r for r in rows if self._row_has_valid_provenance(r)]

        n = len(rows)
        alpha = self.PRIOR_ALPHA
        beta = self.PRIOR_BETA
        for idx, r in enumerate(rows):
            w = self.DECAY ** ((n - 1) - idx)
            if int(r["actual_success"]) == 1:
                alpha += w
            else:
                beta += w
        prob = round(alpha / (alpha + beta), 4)
        return {
            "task_class": cls_key,
            "local_confidence": prob,
            "sample_size": n,
            "calibrated": n >= 5,
            "alpha": round(alpha, 3),
            "beta": round(beta, 3),
        }

    def record_observation(
        self,
        *,
        task_class: str,
        predicted_local_prob: float,
        actual_success: bool,
        execution_mode: str = "local",
        account_id: str = "default",
        model_provider: str = "",
        model_name: str = "",
        capability_id: str = "",
        task_id: str = "",
        event_id: str = "",
        verified_source: str = "canonical_outcome_event",
        timestamp: Optional[str] = None,
    ) -> Dict[str, Any]:
        cls_key = str(task_class or "general").strip().lower() or "general"
        acct = str(account_id or "default").strip() or "default"
        pred = round(max(0.0, min(1.0, float(predicted_local_prob))), 6)
        actual = 1 if actual_success else 0
        mode = str(execution_mode or "local").lower()
        tid = str(task_id or "")
        ev_id = str(event_id or "").strip()
        src = str(verified_source or "canonical_outcome_event").strip() or "canonical_outcome_event"
        if src in {"live_api", "client_unverified", "direct_sql_seed", "forged"}:
            raise PermissionError(f"Untrusted competence observation source '{src}' cannot train B1 calibration")
        ts = timestamp or datetime.now(timezone.utc).isoformat()
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                if ev_id:
                    existing = conn.execute(
                        "SELECT seq, task_class, predicted_local_prob, actual_success, provenance_hash FROM competence_observations WHERE account_id = ? AND event_id = ? LIMIT 1",
                        (acct, ev_id),
                    ).fetchone()
                    if existing is not None:
                        p_ex = float(existing["predicted_local_prob"])
                        a_ex = int(existing["actual_success"])
                        return {
                            "seq": int(existing["seq"]),
                            "account_id": acct,
                            "task_class": str(existing["task_class"]),
                            "predicted_local_prob": p_ex,
                            "actual_success": bool(a_ex),
                            "brier_term": round((p_ex - a_ex) ** 2, 6),
                            "event_id": ev_id,
                            "provenance_hash": str(existing["provenance_hash"] or ""),
                            "deduplicated": True,
                        }
                prov = _compute_observation_provenance(
                    task_class=cls_key,
                    predicted_local_prob=pred,
                    actual_success=actual,
                    execution_mode=mode,
                    task_id=tid,
                    event_id=ev_id,
                    verified_source=src,
                    timestamp=ts,
                )
                cur = conn.execute(
                    """
                    INSERT INTO competence_observations(
                        account_id, task_class, predicted_local_prob, actual_success, execution_mode,
                        model_provider, model_name, capability_id,
                        task_id, event_id, verified_source, provenance_hash, timestamp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        acct, cls_key, pred, actual, mode,
                        str(model_provider or ""), str(model_name or ""), str(capability_id or ""),
                        tid, ev_id, src, prov, ts,
                    ),
                )
                conn.commit()
        return {
            "seq": int(cur.lastrowid),
            "account_id": acct,
            "task_class": cls_key,
            "predicted_local_prob": pred,
            "actual_success": bool(actual),
            "brier_term": round((pred - actual) ** 2, 6),
            "event_id": ev_id,
            "provenance_hash": prov,
            "deduplicated": False,
        }

    def ingest_canonical_event(self, event: Any, *, predicted_local_prob: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """Ingest only verified canonical ExecutionEvents into B1 calibration."""
        ver_st = getattr(getattr(event, "verification_status", None), "value", str(getattr(event, "verification_status", "not_verified"))).lower()
        if ver_st == "not_verified":
            return None
        ex_st = getattr(getattr(event, "execution_status", None), "value", str(getattr(event, "execution_status", "failed"))).lower()
        task_cls = str(getattr(event, "capability_id", None) or getattr(event, "tool_id", None) or "general")
        acct = str(getattr(event, "account_id", "default") or "default")
        pred_p = (
            float(predicted_local_prob)
            if predicted_local_prob is not None
            else float(self.predict_local_confidence(task_cls)["local_confidence"])
        )
        return self.record_observation(
            task_class=task_cls,
            predicted_local_prob=pred_p,
            actual_success=(ver_st == "passed" and ex_st == "completed"),
            execution_mode=str(getattr(event, "execution_mode", "local") or "local"),
            account_id=acct,
            model_provider=str(getattr(event, "model_provider", "") or ""),
            model_name=str(getattr(event, "model_name", "") or ""),
            capability_id=str(getattr(event, "capability_id", "") or ""),
            task_id=str(getattr(event, "task_id", "") or ""),
            event_id=str(getattr(event, "event_id", "") or ""),
            verified_source="canonical_outcome_event",
        )

    def evaluate_escalation(
        self,
        task_class: str,
        *,
        local_eligible: bool = True,
        cloud_confidence: float = 0.99,
        privacy_sensitive: bool = False,
        local_threshold: float = 0.75,
    ) -> Dict[str, Any]:
        """Deterministic capability gate first, then calibrated confidence escalation decision."""
        pred = self.predict_local_confidence(task_class)
        local_p = float(pred["local_confidence"])
        cloud_p = max(0.0, min(1.0, float(cloud_confidence)))
        local_pct = round(local_p * 100)
        cloud_pct = round(cloud_p * 100)

        if not local_eligible:
            return {
                "task_class": pred["task_class"],
                "decision": "escalate_cloud",
                "reason": "capability_gate_local_ineligible",
                "local_confidence": local_p,
                "cloud_confidence": cloud_p,
                "sample_size": pred["sample_size"],
                "prompt": f"Local model lacks required capability for '{pred['task_class']}'; cloud is at {cloud_pct}%. Escalate to cloud?",
            }

        if local_p >= local_threshold and not privacy_sensitive:
            decision = "run_local"
            prompt = f"I can do this locally at {local_pct}% confidence; cloud would be {cloud_pct}%; spend privacy?"
            reason = "calibrated_local_sufficient"
        elif local_p >= local_threshold and privacy_sensitive:
            decision = "run_local"
            prompt = f"Privacy-sensitive task kept local at {local_pct}% confidence (cloud would be {cloud_pct}%; spend privacy?)."
            reason = "privacy_preserved_local"
        elif privacy_sensitive:
            decision = "ask_user_escalation"
            prompt = f"I can do this locally at {local_pct}% confidence; cloud would be {cloud_pct}%; spend privacy?"
            reason = "calibrated_confidence_borderline_privacy"
        else:
            decision = "escalate_cloud"
            prompt = f"I can do this locally at {local_pct}% confidence; cloud would be {cloud_pct}%; spend privacy?"
            reason = "calibrated_local_below_threshold"

        return {
            "task_class": pred["task_class"],
            "decision": decision,
            "reason": reason,
            "local_confidence": local_p,
            "cloud_confidence": cloud_p,
            "sample_size": pred["sample_size"],
            "calibrated": pred["calibrated"],
            "prompt": prompt,
        }

    def calibration_report(self, *, num_bins: int = 5, recent_window: int = 20, regime_threshold: float = 0.10) -> Dict[str, Any]:
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                all_rows = conn.execute(
                    "SELECT * FROM competence_observations WHERE execution_mode = 'local' ORDER BY seq ASC"
                ).fetchall()

        rows = [r for r in all_rows if self._row_has_valid_provenance(r)]
        forged_count = len(all_rows) - len(rows)
        n = len(rows)
        if n == 0:
            return {
                "sample_size": 0,
                "brier_score": 0.0,
                "recent_window": recent_window,
                "recent_brier": 0.0,
                "historical_brier": 0.0,
                "brier_divergence": 0.0,
                "regime_change_threshold": regime_threshold,
                "regime_change_detected": False,
                "naive_baseline_brier": 0.25,
                "base_rate_brier": 0.25,
                "brier_skill_score": 0.0,
                "constant_predictor": False,
                "beats_baseline": False,
                "ece": 0.0,
                "reliability_diagram": [],
                "per_class": {},
                "provenance_valid": forged_count == 0,
                "forged_or_seeded_rows": forged_count,
            }

        preds = [float(r["predicted_local_prob"]) for r in rows]
        actuals = [float(r["actual_success"]) for r in rows]
        brier = sum((p - y) ** 2 for p, y in zip(preds, actuals)) / n
        w = max(1, int(recent_window))
        recent_pairs = list(zip(preds[-w:], actuals[-w:]))
        recent_brier = sum((p - y) ** 2 for p, y in recent_pairs) / len(recent_pairs)
        if n > w:
            hist_pairs = list(zip(preds[:-w], actuals[:-w]))
            historical_brier = sum((p - y) ** 2 for p, y in hist_pairs) / len(hist_pairs)
        else:
            historical_brier = brier
        brier_divergence = recent_brier - historical_brier
        regime_change_detected = bool(n > w and brier_divergence > regime_threshold)
        naive_brier = sum((0.5 - y) ** 2 for y in actuals) / n
        base_rate = sum(actuals) / n
        base_rate_brier = sum((base_rate - y) ** 2 for y in actuals) / n
        mean_pred = sum(preds) / n
        pred_variance = sum((p - mean_pred) ** 2 for p in preds) / n
        brier_skill_score = 1.0 - (brier / max(1e-9, base_rate_brier)) if base_rate_brier > 1e-9 else 0.0
        constant_predictor = bool(n >= 5 and pred_variance < 1e-4)

        bins: List[Dict[str, Any]] = []
        ece = 0.0
        for b in range(num_bins):
            lo = b / num_bins
            hi = (b + 1) / num_bins
            idxs = [
                i
                for i, p in enumerate(preds)
                if (lo <= p < hi) or (b == num_bins - 1 and abs(p - 1.0) < 1e-9)
            ]
            if not idxs:
                bins.append({
                    "bin_low": round(lo, 2),
                    "bin_high": round(hi, 2),
                    "count": 0,
                    "avg_predicted": None,
                    "avg_actual": None,
                })
                continue
            avg_p = sum(preds[i] for i in idxs) / len(idxs)
            avg_y = sum(actuals[i] for i in idxs) / len(idxs)
            ece += (len(idxs) / n) * abs(avg_p - avg_y)
            bins.append({
                "bin_low": round(lo, 2),
                "bin_high": round(hi, 2),
                "count": len(idxs),
                "avg_predicted": round(avg_p, 4),
                "avg_actual": round(avg_y, 4),
            })

        by_cls: Dict[str, List[tuple[float, float]]] = {}
        for r in rows:
            by_cls.setdefault(str(r["task_class"]), []).append((float(r["predicted_local_prob"]), float(r["actual_success"])))
        per_class = {}
        for cls_name, pairs in sorted(by_cls.items()):
            cls_brier = sum((p - y) ** 2 for p, y in pairs) / len(pairs)
            per_class[cls_name] = {
                "count": len(pairs),
                "empirical_success_rate": round(sum(y for _, y in pairs) / len(pairs), 4),
                "avg_predicted": round(sum(p for p, _ in pairs) / len(pairs), 4),
                "brier_score": round(cls_brier, 4),
                "current_prediction": self.predict_local_confidence(cls_name)["local_confidence"],
            }

        return {
            "sample_size": n,
            "brier_score": round(brier, 4),
            "recent_window": w,
            "recent_brier": round(recent_brier, 4),
            "historical_brier": round(historical_brier, 4),
            "brier_divergence": round(brier_divergence, 4),
            "regime_change_threshold": regime_threshold,
            "regime_change_detected": regime_change_detected,
            "naive_baseline_brier": round(naive_brier, 4),
            "base_rate_brier": round(base_rate_brier, 4),
            "brier_skill_score": round(brier_skill_score, 4),
            "constant_predictor": constant_predictor,
            "beats_baseline": bool(brier < naive_brier and not constant_predictor),
            "ece": round(ece, 4),
            "reliability_diagram": bins,
            "per_class": per_class,
            "provenance_valid": forged_count == 0,
            "forged_or_seeded_rows": forged_count,
        }


_comp_singleton: Optional[CalibratedCompetenceModel] = None


def get_competence_model() -> CalibratedCompetenceModel:
    global _comp_singleton
    if _comp_singleton is None:
        _comp_singleton = CalibratedCompetenceModel()
    return _comp_singleton
