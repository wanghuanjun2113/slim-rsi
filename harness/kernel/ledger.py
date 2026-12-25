"""Append-only authoritative ledger, bundle hashing, baseline lookup, and retraction."""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl, hashlib, json, uuid
from pathlib import Path
from typing import Any
from .config import KernelConfig

def utc_now() -> str: return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def new_run_id(prefix: str) -> str: return f"{prefix}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
def cand_id(run: dict[str, Any]) -> str: return str(run.get("candidate_bundle_sha256") or run.get("candidate") or "")
def task_card_min(runs: list[dict[str, Any]]) -> float: return round(sum(float(r.get("card_min") or 0.0) for r in runs), 4)

def hash_bundle(bundle_dir: Path) -> str:
    root = bundle_dir.resolve()
    if not root.is_dir(): raise FileNotFoundError(f"Bundle directory not found: {root}")
    h, count = hashlib.sha256(), 0
    for p in sorted(root.rglob("*"), key=lambda x: x.relative_to(root).as_posix()):
        if "__pycache__" in p.parts or p.name.endswith(".pyc") or p.name == ".DS_Store": continue
        if p.is_symlink() and not p.resolve().is_relative_to(root): raise ValueError(f"Symlink escapes bundle: {p}")
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes() + b"\0"); count += 1
    if count == 0: raise ValueError(f"Empty bundle directory: {root}")
    return h.hexdigest()

def append_run(cfg: KernelConfig, record: dict[str, Any]) -> dict[str, Any]:
    rec = {"ts": utc_now(), **record}
    cfg.ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with cfg.ledger_path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try: fh.write(json.dumps(rec, ensure_ascii=False) + "\n"); fh.flush()
        finally: fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    return rec

def load_runs(cfg: KernelConfig, task_id: str | None = None) -> list[dict[str, Any]]:
    if not cfg.ledger_path.is_file(): return []
    rows = [json.loads(line) for line in cfg.ledger_path.read_text("utf-8").splitlines() if line.strip()]
    return [r for r in rows if r.get("task_id") == task_id] if task_id else rows

def append_steering(cfg: KernelConfig, message: str) -> Path:
    p = cfg.root / "harness/memory/steering.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh: fh.write(f"- [{utc_now()}] {message.strip()}\n")
    return p

def get_anchors(runs: list[dict[str, Any]], tier: str, task_cfg_sha: str | None = None,
                perf_proto_sha: str | None = None) -> tuple[dict[str, Any] | None, dict[str, float], dict[str, Any] | None]:
    scoped = [r for r in runs if not (task_cfg_sha and r.get("task_config_sha256") and r["task_config_sha256"] != task_cfg_sha)]
    stock = next((r for r in reversed(scoped) if r.get("passed") and r.get("role") == "stock_ref"), None)
    if not stock: return None, {}, None
    by_b: dict[str, list[float]] = {}
    for r in scoped:
        if (r["run_id"] == stock["run_id"] or (r.get("passed") and r.get("role") == "stock_aa" and r.get("stock_ref_run_id") == stock["run_id"])) \
           and r.get("acc_protocol_sha256") == stock.get("acc_protocol_sha256"):
            for b, v in (r.get("accuracy") or {}).items(): by_b.setdefault(b, []).append(float(v))
    aa = {b: round(max(vs) - min(vs), 5) for b, vs in by_b.items() if len(vs) >= 2}
    if tier == "l1":
        l1s = [r for r in scoped if r.get("passed") and r.get("role") == "l1_ref" and r.get("stock_ref_run_id") == stock["run_id"]]
        matched = [r for r in l1s if perf_proto_sha and r.get("perf_protocol_sha256") == perf_proto_sha]
        base = matched[-1] if matched else (l1s[-1] if l1s else stock)
    else:
        tuned = [r for r in scoped if r.get("passed") and r.get("role") == "tuned_baseline" and r.get("stock_ref_run_id") == stock["run_id"]]
        base = max(tuned, key=lambda r: float(r.get("weighted_speedup") or 0.0)) if tuned else stock
    return stock, aa, base

def confirm_attempts_used(runs: list[dict[str, Any]], cid: str, stock_ref_id: str) -> int:
    return sum(1 for r in runs if r.get("role") == "confirm" and r.get("slot") and r.get("stock_ref_run_id") == stock_ref_id
               and cand_id(r) == cid and not r.get("guard_failed") and not r.get("infra_failed"))

def leaderboard(runs: list[dict[str, Any]], task_cfg_sha: str | None = None) -> dict[str, Any]:
    stock, _, base = get_anchors(runs, "l2", task_cfg_sha)
    by_cand: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        if r.get("role") not in ("candidate", "confirm") or r.get("tier") not in ("l2", "l3") or not r.get("slot"): continue
        if r.get("guard_failed") or r.get("infra_failed") or r.get("timed_out"): continue
        if stock and r.get("stock_ref_run_id") and r["stock_ref_run_id"] != stock["run_id"]: continue
        if cid := cand_id(r): by_cand.setdefault(cid, []).append(r)
    best, retracted = None, []
    for cid, hist in by_cand.items():
        cands = [h for h in hist if h.get("role") == "candidate"]
        confs = [h for h in hist if h.get("role") == "confirm"]
        if not cands: continue
        hard_fail = any(h.get("accuracy_regressed") or h.get("accuracy_status") == "fail" or h.get("correctness_ok") is False
                        or h.get("stability_ok") is False or h.get("verdict") in ("rejected", "tradeoff") for h in hist)
        inconc = any(h.get("accuracy_status") == "inconclusive" for h in cands)
        cleared = bool(confs) and all(c.get("passed") and c.get("accuracy_status") == "pass" for c in confs) and not hard_fail
        valid = [h for h in cands if h.get("exclusive") and h.get("correctness_ok") and h.get("stability_ok")
                 and (h.get("weighted_speedup") or 0) > 1.0
                 and ((h.get("passed") and h.get("accuracy_status") == "pass") or (h.get("accuracy_status") == "inconclusive" and cleared))]
        ever_strict = any(h.get("passed") and h.get("accuracy_status") == "pass" and (h.get("weighted_speedup") or 0) > 1.0 for h in cands)
        verified = bool(valid) and not hard_fail and (not inconc or cleared)
        if ever_strict and not verified: retracted.append(str(cands[-1].get("candidate") or cid))
        if verified:
            rep = min(valid, key=lambda h: float(h["weighted_speedup"]))
            if best is None or float(rep["weighted_speedup"]) > float(best["weighted_speedup"]): best = rep
    return {"stock_ref_run_id": stock["run_id"] if stock else None, "baseline_run_id": base["run_id"] if base else None,
            "best": {k: best[k] for k in ("run_id", "candidate", "weighted_speedup", "worst_scenario_ratio", "verdict")} if best else None,
            "retracted": sorted(set(retracted)), "total_runs": len(runs), "total_card_min": task_card_min(runs)}
