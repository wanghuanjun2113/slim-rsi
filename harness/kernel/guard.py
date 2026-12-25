"""Fail-closed kernel seal, forbidden-path git check, and doc+code anti-bloat guard."""
from __future__ import annotations

import hashlib, subprocess
from pathlib import Path
from typing import Any
from .config import KernelConfig

def _norm(p: str) -> str: return p.replace("\\", "/").lstrip("./")
def _lines(p: Path) -> int: return len(p.read_text("utf-8").splitlines()) if p.is_file() else 0

def _kernel_files(root: Path, seal_rel: str) -> list[Path]:
    seal = _norm(seal_rel)
    kdir, ctl = root / "harness/kernel", root / "bin/harness-ctl"
    files = [p for p in kdir.rglob("*") if p.is_file() and "__pycache__" not in p.parts
             and not p.name.endswith(".pyc") and _norm(p.relative_to(root).as_posix()) != seal] if kdir.exists() else []
    if ctl.is_file(): files.append(ctl)
    return sorted(files, key=lambda x: x.relative_to(root).as_posix())

def kernel_fingerprint(cfg: KernelConfig) -> str:
    h = hashlib.sha256()
    for f in _kernel_files(cfg.root, cfg.guards["kernel_seal_file"]):
        h.update(f.relative_to(cfg.root).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()

def read_seal(cfg: KernelConfig) -> str | None:
    if not cfg.seal_path.is_file(): return None
    return next((s.split()[0] for line in cfg.seal_path.read_text("utf-8").splitlines()
                 if (s := line.strip()) and not s.startswith("#")), None)

def write_seal(cfg: KernelConfig) -> tuple[Path, str]:
    sha = kernel_fingerprint(cfg)
    cfg.seal_path.write_text(f"# Human-gated SHA-256 of harness/kernel + bin/harness-ctl\n{sha}\n", "utf-8")
    return cfg.seal_path, sha

def _git_lines(repo: Path, args: list[str]) -> list[str]:
    if not (repo / ".git").exists(): raise RuntimeError(f"{repo} is not a git repo (fail-closed)")
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
    if proc.returncode != 0: raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.splitlines()

def check_guard(cfg: KernelConfig, target_repo: Path | None = None) -> dict[str, Any]:
    violations: list[str] = []
    live, sealed = kernel_fingerprint(cfg), read_seal(cfg)
    if not sealed: violations.append("Missing KERNEL.sha256; run kernel-seal as maintainer")
    elif live != sealed: violations.append(f"Kernel seal mismatch: {sealed[:12]} != {live[:12]}")
    forbidden = tuple(_norm(p) for p in cfg.guards["forbidden_paths"])
    repos = [cfg.root.resolve()]
    if target_repo and target_repo.resolve() != repos[0] and (target_repo.resolve() / ".git").exists():
        repos.append(target_repo.resolve())
    for repo in repos:
        try:
            for line in _git_lines(repo, ["status", "--porcelain", "--untracked-files=all"]):
                item = _norm(line[3:].strip().split(" -> ")[-1].strip('"'))
                if any(item.startswith(pref) for pref in forbidden):
                    violations.append(f"Forbidden path modified in {repo.name}: {item}")
        except RuntimeError as exc:
            violations.append(str(exc))
    k_lines = sum(_lines(f) for f in _kernel_files(cfg.root, cfg.guards["kernel_seal_file"]))
    a_lines = _lines(cfg.root / "AGENTS.md")
    p_chars = sum(len((cfg.root / p).read_text("utf-8")) for p in ("harness/policy.md", "harness/verifier_skill.md") if (cfg.root / p).is_file())
    try: t_lines = sum(_lines(cfg.root / p) for p in _git_lines(cfg.root, ["ls-files"]) if (cfg.root / p).is_file())
    except RuntimeError: t_lines = -1
    for label, val, cap in (("Kernel lines", k_lines, "max_kernel_lines"), ("AGENTS.md lines", a_lines, "max_agents_md_lines"),
                            ("Policy chars", p_chars, "max_policy_chars"), ("Total tracked lines", t_lines, "max_total_tracked_lines")):
        if val > int(cfg.guards[cap]): violations.append(f"{label} bloat: {val} > {cfg.guards[cap]}")
    return {"passed": not violations, "kernel_sha256": live, "sealed_sha256": sealed, "violations": violations,
            "metrics": {"kernel_lines": k_lines, "agents_lines": a_lines, "policy_chars": p_chars, "total_tracked_lines": t_lines}}
