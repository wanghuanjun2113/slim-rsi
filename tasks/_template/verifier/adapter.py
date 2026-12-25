#!/usr/bin/env python3
"""Minimal adapter contract between Project S4 Kernel and a remote/local eval driver.
Reads HARNESS_* / CUDA_VISIBLE_DEVICES / ASCEND_RT_VISIBLE_DEVICES env vars;
prints ONE final JSON object on stdout. Host-specific checks stay in this task's verifier/."""
from __future__ import annotations

import argparse, json, os, subprocess, sys
from pathlib import Path

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier", required=True, choices=["l1", "l2", "l3"])
    ap.add_argument("--repo", required=True); ap.add_argument("--candidate", required=True)
    args = ap.parse_args()
    req = {
        "task_id": os.environ["HARNESS_TASK_ID"], "tier": args.tier, "role": os.environ["HARNESS_ROLE"],
        "candidate": args.candidate, "bundle_sha256": os.environ.get("HARNESS_BUNDLE_SHA256", ""),
        "repo": args.repo, "devices": os.environ["HARNESS_VISIBLE_DEVICES"],
        "port": int(os.environ["HARNESS_PORT"]), "timeout_sec": int(os.environ["HARNESS_TIMEOUT_SEC"]),
        "scenarios": json.loads(os.environ["HARNESS_SCENARIOS_JSON"]),
        "benchmarks": json.loads(os.environ["HARNESS_BENCHMARKS_JSON"]),
    }
    remote = Path(__file__).with_name("remote.py")
    # For remote hosts, replace with: ["ssh", "<host>", "python3", "/remote/path/remote.py"]
    return subprocess.run([sys.executable, str(remote)], input=json.dumps(req), text=True, check=False).returncode

if __name__ == "__main__":
    raise SystemExit(main())
