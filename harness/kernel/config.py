"""Immutable kernel config, host registry lookup, and strict task.toml whitelist."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib, json, tomllib
from pathlib import Path
from typing import Any

ALLOWED_METRICS = frozenset({"throughput_tok_s", "ttft_ms", "tpot_ms", "p99_ms"})
HIGHER_IS_BETTER = frozenset({"throughput_tok_s"})
TASK_KEYS = frozenset({"task_id", "host", "remote_root", "adapter_cmd", "default_tp", "primary_metrics",
                       "total_budget_card_min", "accuracy_max_drop", "min_primary_metric_ratio", "hardware", "model", "image", "description"})

@dataclass(frozen=True)
class KernelConfig:
    root: Path; resources: dict[str, Any]; time_box: dict[str, int]; eval: dict[str, Any]; guards: dict[str, Any]
    def timeout_sec(self, tier: str) -> int: return int(self.time_box[f"{tier.lower()}_eval_sec"])
    def scenarios_for_tier(self, tier: str) -> dict[str, dict[str, Any]]:
        return {k: v for k, v in self.eval["scenarios"].items() if tier.lower() in v["tiers"]}
    @property
    def ledger_path(self) -> Path: return self.root / "harness/state/ledger.jsonl"
    @property
    def seal_path(self) -> Path: return self.root / self.guards["kernel_seal_file"]

@dataclass(frozen=True)
class TaskConfig:
    task_id: str; adapter_cmd: tuple[str, ...]; default_tp: int; primary_metrics: tuple[str, ...]
    total_budget_card_min: float | None; accuracy_max_drop: float; min_primary_metric_ratio: float
    config_sha256: str; config_path: Path; host_info: dict[str, Any]; remote_root: str

def load_config(root: Path | None = None) -> KernelConfig:
    r = root.resolve() if root else Path(__file__).resolve().parents[2]
    raw = tomllib.loads((r / "harness/kernel/config.toml").read_text("utf-8"))
    return KernelConfig(r, raw["resources"], raw["time_box"], raw["eval"], raw["guards"])

def load_host(cfg: KernelConfig, name: str | None) -> dict[str, Any]:
    if not name or not (hp := cfg.root / "harness/hosts.toml").is_file(): return {}
    hosts = tomllib.loads(hp.read_text("utf-8")).get("hosts") or {}
    if name not in hosts: raise KeyError(f"Unknown host '{name}' in harness/hosts.toml")
    return {"name": name, **hosts[name]}

def load_task_config(cfg: KernelConfig, task: str | Path) -> TaskConfig:
    p = Path(task)
    path = p if p.is_file() else (p / "task.toml" if p.is_dir() else cfg.root / "tasks" / str(task) / "task.toml")
    if not path.is_file(): raise FileNotFoundError(f"Missing task.toml: {path}")
    raw = tomllib.loads(path.read_text("utf-8")).get("task")
    if not isinstance(raw, dict) or (set(raw) - TASK_KEYS):
        raise ValueError(f"Invalid or disallowed keys in {path}: {sorted(set(raw or {}) - TASK_KEYS)}")
    cmd = raw.get("adapter_cmd")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
        raise ValueError("task.adapter_cmd must be a non-empty list of strings")
    metrics = tuple(raw.get("primary_metrics", cfg.eval["primary_metrics"]))
    if not metrics or any(m not in ALLOWED_METRICS for m in metrics): raise ValueError(f"Invalid primary_metrics: {metrics}")
    tid = str(raw["task_id"])
    hinfo = load_host(cfg, raw.get("host"))
    rroot = str(raw.get("remote_root") or (f"{hinfo['remote_tasks_root'].rstrip('/')}/{tid}" if hinfo.get("remote_tasks_root") else ""))
    acc_drop = min(float(cfg.eval["accuracy_max_drop"]), float(raw.get("accuracy_max_drop", 1.0)))
    min_prim = max(float(cfg.eval["min_primary_metric_ratio"]), float(raw.get("min_primary_metric_ratio", 0.0)))
    budget = float(raw["total_budget_card_min"]) if "total_budget_card_min" in raw else None
    canon = {k: raw.get(k) for k in ("task_id", "host", "adapter_cmd", "default_tp", "primary_metrics", "hardware", "model", "image")}
    sha = hashlib.sha256(json.dumps(canon, sort_keys=True).encode()).hexdigest()
    return TaskConfig(tid, tuple(cmd), int(raw.get("default_tp", cfg.resources["default_tp"])),
                      metrics, budget, acc_drop, min_prim, sha, path.resolve(), hinfo, rroot)
