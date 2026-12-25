#!/usr/bin/env python3
"""Zero-dependency fixed-order accuracy evaluator with standardized s4.acc.v1 output & vLLM /metrics telemetry."""
from __future__ import annotations

import argparse, concurrent.futures, hashlib, json, re, subprocess, sys, time, urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from bench_http import MetricsSampler, derive_metrics_url

ACC_SCHEMA_VERSION = "s4.acc.v1"
NUM_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?")
CHOICE_RE = re.compile(r"\b([A-J])\b")
CODE_BLOCK_RE = re.compile(r"```(?:python)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def _strip_think(text: str) -> tuple[str, bool]:
    if "<think>" in text and "</think>" not in text:
        return "", True
    if "</think>" in text:
        return text.rsplit("</think>", 1)[-1].strip(), False
    return text.strip(), False


def _extract_pred(text: str, task: str) -> str:
    if task == "gsm8k":
        if "####" in text:
            text = text.rsplit("####", 1)[-1]
        if (m := re.search(r"\\boxed\{([^}]+)\}", text)):
            text = m.group(1)
        nums = NUM_RE.findall(text)
        return nums[-1].replace(",", "") if nums else ""
    if task == "math":
        if (m := list(re.finditer(r"\\boxed\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}", text))):
            return m[-1].group(1).strip()
        if "####" in text:
            return text.rsplit("####", 1)[-1].strip()
        return text.strip().splitlines()[-1].strip() if text.strip() else ""
    if task == "choice":
        for pat in (r"(?:answer|答案)\s*(?:is|[:：])\s*\(?([A-J])\)?", r"\(([A-J])\)\s*$"):
            if (m := re.search(pat, text, re.IGNORECASE)):
                return m.group(1).upper()
        ms = CHOICE_RE.findall(text.upper())
        return ms[-1] if ms else ""
    if task == "code":
        if (m := CODE_BLOCK_RE.search(text)):
            return m.group(1)
        return text
    return text.strip()


def _check_code(pred: str, row: dict[str, Any], timeout_s: float = 5.0) -> bool:
    test_code = str(row.get("test") or "")
    entry = str(row.get("entry_point") or "")
    prompt = str(row.get("prompt") or "")
    if not test_code or not entry or not pred.strip():
        return False
    body = pred if re.search(rf"\bdef\s+{re.escape(entry)}\b", pred) else (prompt + "\n" + pred)
    script = f"{body}\n\n{test_code}\n\ncheck({entry})\n"
    try:
        proc = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, timeout=timeout_s)
        return proc.returncode == 0
    except Exception:
        return False


def _is_correct(pred: str, gold: str, task: str, row: dict[str, Any]) -> bool:
    if task == "code":
        return _check_code(pred, row)
    if not pred:
        return False
    if task in ("gsm8k", "math"):
        try:
            return abs(float(pred.replace(",", "")) - float(str(gold).replace(",", "").strip())) < 1e-4
        except ValueError:
            if task == "gsm8k":
                return False
            return re.sub(r"\s+", "", pred) == re.sub(r"\s+", "", str(gold))
    return pred.strip().upper() == str(gold).strip().upper()


def _eval_one(idx: int, row: dict[str, Any], args: argparse.Namespace, endpoint: str) -> dict[str, Any]:
    prompt = row.get("prompt") or row.get("question") or ""
    if args.template:
        prompt = args.template.format(prompt=prompt)
    body: dict[str, Any] = {"model": args.model, "max_tokens": args.max_tokens, "temperature": 0.0}
    if args.stop:
        body["stop"] = args.stop
    if args.chat:
        body["messages"] = [{"role": "user", "content": prompt}]
        if args.disable_thinking:
            body["chat_template_kwargs"] = {"enable_thinking": False}
    else:
        body["prompt"] = prompt
    req = urllib.request.Request(endpoint, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8"))
        c = (obj.get("choices") or [{}])[0]
        raw = c["message"].get("content", "") if args.chat and isinstance(c.get("message"), dict) else c.get("text", "")
        finish = c.get("finish_reason")
        usage_out = (obj.get("usage") or {}).get("completion_tokens")
        clean, unfin = _strip_think(raw or "")
        pred = _extract_pred(clean, args.task)
        gold = str(row.get("answer") or row.get("gold") or row.get("entry_point") or "")
        return {
            "id": str(row.get("id", idx)), "index": idx, "correct": _is_correct(pred, gold, args.task, row),
            "pred": pred[:120] if args.task == "code" else pred, "gold": gold,
            "out_tokens": int(usage_out) if usage_out is not None else None,
            "truncated": finish == "length", "unfinished_thinking": unfin,
            "finish_reason": finish, "error": None, "tail": (raw or "")[-120:],
        }
    except Exception as exc:
        return {
            "id": str(row.get("id", idx)), "index": idx, "correct": False, "pred": "",
            "gold": str(row.get("answer") or row.get("gold") or ""), "out_tokens": None,
            "truncated": False, "unfinished_thinking": False, "finish_reason": "error", "error": str(exc), "tail": "",
        }


def run_accuracy(args: argparse.Namespace) -> dict[str, Any]:
    ds_path = Path(args.dataset)
    ds_sha = hashlib.sha256(ds_path.read_bytes()).hexdigest()[:12]
    with ds_path.open("r", encoding="utf-8", newline="\n") as fh:
        rows = [json.loads(l) for l in fh if l.strip()]
    cap = args.smoke or args.limit
    if cap:
        rows = rows[:cap]
    endpoint = f"{args.url.rstrip('/')}/{'chat/completions' if args.chat else 'completions'}"
    m_url = None if args.no_metrics else (args.metrics_url or derive_metrics_url(args.url))

    with MetricsSampler(m_url, interval_s=args.metrics_interval, server_log=args.server_log, kv_cache_tokens=args.kv_cache_tokens) as sampler:
        t0 = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
            items = list(ex.map(lambda pair: _eval_one(pair[0], pair[1], args, endpoint), enumerate(rows)))
        wall_s = max(1e-6, time.perf_counter() - t0)
    kv_block, spec_block = sampler.summarize()
    items.sort(key=lambda x: x["index"])

    n = len(items)
    corr = sum(int(x["correct"]) for x in items)
    trunc = sum(int(x["truncated"]) for x in items)
    unfin = sum(int(x["unfinished_thinking"]) for x in items)
    errs = sum(int(x["error"] is not None) for x in items)
    out_toks = [x["out_tokens"] for x in items if x["out_tokens"] is not None]
    score = round(corr / max(1, n), 5)

    res: dict[str, Any] = {
        "schema_version": ACC_SCHEMA_VERSION,
        "benchmark": args.benchmark or ds_path.stem,
        "task": args.task,
        "dataset": str(ds_path),
        "dataset_sha256": ds_sha,
        "smoke": bool(args.smoke),
        "protocol": {
            "model": args.model, "concurrency": args.concurrency, "max_tokens": args.max_tokens,
            "temperature": 0.0, "chat": bool(args.chat), "disable_thinking": bool(args.disable_thinking), "n": n,
        },
        "metrics": {
            "n": n,
            "correct": corr,
            "score": score,
            "score_pct": round(score * 100.0, 2),
            "errors": errs,
            "truncated": trunc,
            "truncation_rate": round(trunc / max(1, n), 4),
            "unfinished_thinking": unfin,
            "unfinished_thinking_rate": round(unfin / max(1, n), 4),
            "wall_s": round(wall_s, 3),
            "avg_output_tokens": round(sum(out_toks) / len(out_toks), 2) if out_toks else None,
        },
        "kv_cache": kv_block,
        "spec_decode": spec_block,
        "items": [{k: v for k, v in x.items() if k != "tail"} for x in items],
    }
    if args.smoke:
        res["smoke_samples"] = [
            {"id": x["id"], "pred": x["pred"], "gold": x["gold"], "ok": x["correct"],
             "trunc": x["truncated"], "unfin_think": x["unfinished_thinking"], "tail": x["tail"]}
            for x in items
        ]
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description="Fixed-order OpenAI-compatible accuracy evaluator (s4.acc.v1)")
    ap.add_argument("--url", required=True); ap.add_argument("--model", required=True)
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--task", required=True, choices=["gsm8k", "math", "choice", "exact", "code"])
    ap.add_argument("--benchmark", help="Benchmark display name (defaults to dataset stem)")
    ap.add_argument("--concurrency", type=int, default=4); ap.add_argument("--max-tokens", type=int, default=512)
    ap.add_argument("--chat", action="store_true"); ap.add_argument("--disable-thinking", action="store_true")
    ap.add_argument("--template"); ap.add_argument("--stop", action="append")
    ap.add_argument("--limit", type=int); ap.add_argument("--smoke", type=int, help="Run first N items to inspect template/truncations")
    ap.add_argument("--metrics-url"); ap.add_argument("--no-metrics", action="store_true")
    ap.add_argument("--metrics-interval", type=float, default=2.0)
    ap.add_argument("--server-log"); ap.add_argument("--kv-cache-tokens", type=int)
    ap.add_argument("--timeout", type=float, default=180.0); ap.add_argument("--out")
    args = ap.parse_args()

    res = run_accuracy(args)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", "utf-8")
    summary = {k: v for k, v in res.items() if k != "items"}
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
