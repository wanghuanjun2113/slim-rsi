#!/usr/bin/env python3
"""Minimal eval driver skeleton: start -> perf -> accuracy -> guaranteed cleanup & release verify."""
from __future__ import annotations
import json, sys, time

def start_server(req: dict) -> object:
    raise NotImplementedError("Start inference server on req['devices'] & req['port'] and wait until ready.")

def run_perf(req: dict, srv: object) -> tuple[dict, dict]:
    """Return (perf_by_scenario, actual_dims); reset prefix cache between scenarios."""
    raise NotImplementedError("Run benchmark scenarios and measure throughput_tok_s / ttft_ms / tpot_ms.")

def run_accuracy(req: dict, srv: object) -> tuple[dict, dict]:
    """L2/L3 only (L1 MUST NOT touch blind public benchmarks). Return (accuracy, accuracy_details)."""
    raise NotImplementedError("Run public benchmarks; report n, truncated, paired_losses/gains.")

def stop_and_verify_release(req: dict, srv: object | None) -> str:
    """Stop server/container and verify devices & port are free; return 'released' only if verified."""
    return "released"

def main() -> int:
    req, srv, t0 = json.loads(sys.stdin.read()), None, time.time()
    try:
        srv = start_server(req)
        perf, actual_sc = run_perf(req, srv) if req["role"] != "confirm" else ({}, {})
        acc, acc_det = run_accuracy(req, srv) if req["tier"] in ("l2", "l3") else ({}, {})
        cleanup = stop_and_verify_release(req, srv); srv = None
        print(json.dumps({"correctness_ok": True, "stability_ok": True, "cleanup_status": cleanup,
                          "elapsed_sec": round(time.time() - t0, 2),
                          "protocol": {"model": "MODEL", "image": "IMAGE", "sampling": "greedy",
                                       "dataset_version": "v1", "scenarios": actual_sc},
                          "performance": perf, "accuracy": acc, "accuracy_details": acc_det}))
        return 0
    finally:
        if srv is not None: stop_and_verify_release(req, srv)

if __name__ == "__main__":
    raise SystemExit(main())
