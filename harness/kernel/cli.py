"""Minimal CLI for Project S4 Immutable Kernel."""
from __future__ import annotations

import argparse, datetime, json, shutil
from pathlib import Path
from typing import Any
from .config import load_config, load_host, load_task_config
from .evaluator import VALID_ROLES, evaluate
from .guard import check_guard, write_seal
from .ledger import hash_bundle, leaderboard, load_runs
from .slots import SlotManager

def _emit(data: Any) -> None: print(json.dumps(data, indent=2, ensure_ascii=False))

def _init_task(cfg, slug: str = "", host: str | None = None) -> dict[str, Any]:
    day = f"{datetime.date.today():%Y%m%d}"
    tdir = cfg.root / "tasks"; tdir.mkdir(exist_ok=True)
    seqs = [int(p.name.split("_")[1]) for p in tdir.glob(f"{day}_*") if len(p.name.split("_")) >= 2 and p.name.split("_")[1].isdigit()]
    clean = slug.strip().replace(" ", "_")
    tid = f"{day}_{max(seqs, default=0) + 1:02d}" + (f"_{clean}" if clean else "")
    dst = tdir / tid
    shutil.copytree(tdir / "_template", dst)
    (dst / "baseline").mkdir(exist_ok=True)
    (dst / "candidates").mkdir(exist_ok=True)
    hinfo = load_host(cfg, host)
    for fname in ("task.toml", "README.md"):
        p = dst / fname
        if p.is_file():
            txt = p.read_text("utf-8").replace("CHANGE_ME_task_id", tid)
            if host: txt = txt.replace("CHANGE_ME_host", host)
            p.write_text(txt, "utf-8")
    rroot = f"{hinfo['remote_tasks_root'].rstrip('/')}/{tid}" if hinfo.get("remote_tasks_root") else f"<remote_tasks_root>/{tid}"
    return {"task_id": tid, "local_dir": str(dst), "remote_dir": rroot, "host": host or "unset"}

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="harness-ctl")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("slots").add_argument("--tp", type=int)
    sub.add_parser("status").add_argument("--task")
    sub.add_parser("guard-check").add_argument("--repo", default=".")
    sub.add_parser("kernel-seal")
    sub.add_parser("hash-bundle").add_argument("bundle_dir")
    it = sub.add_parser("init-task"); it.add_argument("slug", nargs="?", default=""); it.add_argument("--host")
    ev = sub.add_parser("eval")
    ev.add_argument("--task", required=True); ev.add_argument("--tier", required=True, choices=["l1", "l2", "l3"])
    ev.add_argument("--repo", required=True); ev.add_argument("--candidate", required=True)
    ev.add_argument("--role", default="candidate", choices=sorted(VALID_ROLES))
    ev.add_argument("--bundle-sha256"); ev.add_argument("--tp", type=int); ev.add_argument("--slot", type=int)
    ev.add_argument("--exclusive", action=argparse.BooleanOptionalAction, default=None); ev.add_argument("--timeout-sec", type=int)
    return p

def main(argv: list[str] | None = None) -> int:
    args, cfg = build_parser().parse_args(argv), load_config()
    if args.cmd == "slots": _emit(SlotManager(cfg).list_status(args.tp)); return 0
    if args.cmd == "guard-check": rep = check_guard(cfg, Path(args.repo)); _emit(rep); return 0 if rep["passed"] else 1
    if args.cmd == "kernel-seal": path, sha = write_seal(cfg); _emit({"seal_path": str(path), "kernel_sha256": sha}); return 0
    if args.cmd == "hash-bundle": _emit({"bundle_dir": str(Path(args.bundle_dir).resolve()), "sha256": hash_bundle(Path(args.bundle_dir))}); return 0
    if args.cmd == "init-task": _emit(_init_task(cfg, args.slug, args.host)); return 0
    if args.cmd == "status":
        tcfg = load_task_config(cfg, args.task) if args.task else None
        runs = load_runs(cfg, tcfg.task_id if tcfg else None)
        _emit({"task_id": tcfg.task_id if tcfg else "all", "guard": check_guard(cfg),
               "leaderboard": leaderboard(runs, tcfg.config_sha256 if tcfg else None),
               "slots": SlotManager(cfg).list_status(tcfg.default_tp if tcfg else None)})
        return 0
    res = evaluate(cfg, args.tier, Path(args.repo), args.candidate, task=args.task, role=args.role,
                   bundle_sha256=args.bundle_sha256, tp_size=args.tp, slot_id=args.slot,
                   exclusive=args.exclusive, timeout_override_sec=args.timeout_sec)
    _emit(res); return 0 if res.get("passed") else 1

if __name__ == "__main__":
    raise SystemExit(main())
