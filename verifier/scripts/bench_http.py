#!/usr/bin/env python3
"""Zero-dependency OpenAI-compatible HTTP benchmark (TTFT/TPOT/E2E/P95/P99) & logprobs/KL proxy."""
from __future__ import annotations

import argparse, concurrent.futures, json, math, time, urllib.request
from pathlib import Path
from typing import Any

DEFAULT_LOGPROB_PROMPTS = [
    "Explain why floating-point addition is not associative in GPU reductions in two sentences.",
    "Solve step by step: A store has 48 apples, sells 19, and receives 35 more. How many apples remain?",
    "Write a concise Python function to compute binary search on a sorted list.",
    "Compare memory-bandwidth-bound decode and compute-bound prefill in transformer inference.",
]


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    k = (len(s) - 1) * (p / 100.0)
    lo, hi = math.floor(k), math.ceil(k)
    return round(s[lo] + (s[hi] - s[lo]) * (k - lo), 3)


def _stats(vals: list[float]) -> dict[str, float]:
    if not vals:
        return {"mean": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0}
    return {"mean": round(sum(vals) / len(vals), 3), "p50": _pct(vals, 50), "p95": _pct(vals, 95), "p99": _pct(vals, 99)}


def _stream_one(url: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
    t0, first_t, chunks, finish, usage_out = time.perf_counter(), None, 0, None, None
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            obj = json.loads(data)
            if isinstance(obj.get("usage"), dict) and obj["usage"].get("completion_tokens") is not None:
                usage_out = int(obj["usage"]["completion_tokens"])
            choices = obj.get("choices") or []
            if choices:
                c = choices[0]
                if c.get("finish_reason"):
                    finish = c["finish_reason"]
                delta = c.get("delta") or {}
                txt = c.get("text") if "text" in c else (delta.get("content") or delta.get("reasoning_content") or "")
                if txt:
                    if first_t is None:
                        first_t = time.perf_counter()
                    chunks += 1
    t1 = time.perf_counter()
    e2e_ms = (t1 - t0) * 1000.0
    ttft_ms = ((first_t - t0) * 1000.0) if first_t is not None else e2e_ms
    out_toks = usage_out if usage_out is not None else max(chunks, 1)
    tpot_ms = ((e2e_ms - ttft_ms) / max(1, out_toks - 1)) if out_toks >= 2 else e2e_ms
    return {"ttft_ms": ttft_ms, "tpot_ms": tpot_ms, "e2e_ms": e2e_ms, "out_tokens": out_toks, "finish_reason": finish}


def _make_perf_body(args: argparse.Namespace, prompt: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": args.model, "max_tokens": args.output_len, "temperature": 0.0,
        "stream": True, "stream_options": {"include_usage": True},
    }
    if args.ignore_eos:
        body["ignore_eos"] = True
    if args.chat:
        body["messages"] = [{"role": "user", "content": str(prompt)}]
        if args.disable_thinking:
            body["chat_template_kwargs"] = {"enable_thinking": False}
    else:
        body["prompt"] = prompt
    return body


def run_perf(args: argparse.Namespace) -> dict[str, Any]:
    endpoint = f"{args.url.rstrip('/')}/{'chat/completions' if args.chat else 'completions'}"
    if args.prompts:
        with Path(args.prompts).open("r", encoding="utf-8", newline="\n") as fh:
            rows = [json.loads(l) for l in fh if l.strip()]
        prompts = [r.get("prompt_ids") or r.get("prompt") or r.get("question") for r in rows]
    else:
        base_words = " ".join(f"w{i % 997}" for i in range(max(1, args.input_len)))
        prompts = [f"req-{idx}: {base_words}" for idx in range(args.requests + args.warmup)]
    while len(prompts) < args.requests + args.warmup:
        prompts.extend(prompts)
    for w in range(args.warmup):
        _stream_one(endpoint, _make_perf_body(args, prompts[w]), args.timeout)

    items = prompts[args.warmup : args.warmup + args.requests]
    t0 = time.perf_counter()
    results, errors = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        futs = [ex.submit(_stream_one, endpoint, _make_perf_body(args, p), args.timeout) for p in items]
        for f in futs:
            try:
                results.append(f.result())
            except Exception as exc:
                errors.append(str(exc))
    wall_s = max(1e-6, time.perf_counter() - t0)
    tot_out = sum(r["out_tokens"] for r in results)
    return {
        "scenario": args.scenario or f"{args.input_len}_{args.output_len}_c{args.concurrency}",
        "protocol": {"input_len": args.input_len, "output_len": args.output_len,
                     "concurrency": args.concurrency, "requests": args.requests, "chat": bool(args.chat)},
        "ok": len(results), "errors": len(errors), "error_samples": errors[:3],
        "truncations": sum(1 for r in results if r["finish_reason"] == "length"),
        "wall_s": round(wall_s, 3), "throughput_tok_s": round(tot_out / wall_s, 3),
        "ttft_ms": _stats([r["ttft_ms"] for r in results]),
        "tpot_ms": _stats([r["tpot_ms"] for r in results]),
        "e2e_ms": _stats([r["e2e_ms"] for r in results]),
    }


def _extract_lp_seq(resp: dict[str, Any], chat: bool) -> list[dict[str, Any]]:
    c = (resp.get("choices") or [{}])[0]
    lp = c.get("logprobs") or {}
    out: list[dict[str, Any]] = []
    if chat:
        for item in lp.get("content") or []:
            top = {t["token"]: float(t["logprob"]) for t in (item.get("top_logprobs") or [])}
            if item.get("token") is not None and item.get("logprob") is not None:
                top.setdefault(item["token"], float(item["logprob"]))
            out.append({"token": item.get("token"), "logprob": float(item.get("logprob", 0.0)), "top": top})
    else:
        toks, lps, tops = lp.get("tokens") or [], lp.get("token_logprobs") or [], lp.get("top_logprobs") or []
        for i, tok in enumerate(toks):
            tdict = {k: float(v) for k, v in (tops[i] or {}).items()} if i < len(tops) else {}
            val = float(lps[i]) if i < len(lps) and lps[i] is not None else 0.0
            tdict.setdefault(tok, val)
            out.append({"token": tok, "logprob": val, "top": tdict})
    return out


def _kl_pos(p_lp: dict[str, float], q_lp: dict[str, float]) -> float:
    keys = set(p_lp) | set(q_lp)
    if not keys:
        return 0.0
    floor = min([*p_lp.values(), *q_lp.values()]) - 5.0
    p_raw = {k: math.exp(p_lp.get(k, floor)) for k in keys}
    q_raw = {k: math.exp(q_lp.get(k, floor)) for k in keys}
    ps, qs = sum(p_raw.values()), sum(q_raw.values())
    return max(0.0, sum((p_raw[k] / ps) * math.log((p_raw[k] / ps) / max(1e-12, q_raw[k] / qs)) for k in keys))


def run_logprobs(args: argparse.Namespace) -> dict[str, Any]:
    endpoint = f"{args.url.rstrip('/')}/{'chat/completions' if args.chat else 'completions'}"
    if args.prompts:
        with Path(args.prompts).open("r", encoding="utf-8", newline="\n") as fh:
            prompts = [d.get("prompt") or d.get("question") for l in fh if l.strip() and (d := json.loads(l))]
    else:
        prompts = DEFAULT_LOGPROB_PROMPTS
    records = []
    for idx, p in enumerate(prompts):
        body: dict[str, Any] = {"model": args.model, "max_tokens": args.max_tokens, "temperature": 0.0}
        if args.chat:
            body.update(messages=[{"role": "user", "content": p}], logprobs=True, top_logprobs=args.top_logprobs)
            if args.disable_thinking:
                body["chat_template_kwargs"] = {"enable_thinking": False}
        else:
            body.update(prompt=p, logprobs=args.top_logprobs)
        req = urllib.request.Request(endpoint, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        records.append({"id": idx, "seq": _extract_lp_seq(raw, args.chat)})

    out: dict[str, Any] = {"mode": "logprobs", "n_prompts": len(records), "records": records}
    if args.ref:
        ref_recs = json.loads(Path(args.ref).read_text("utf-8"))["records"]
        kls, lp_diffs, top1_ok, tot_pos, first_ok = [], [], 0, 0, 0
        for r_ref, r_cand in zip(ref_recs, records):
            s1, s2 = r_ref["seq"], r_cand["seq"]
            if s1 and s2 and s1[0]["token"] == s2[0]["token"]:
                first_ok += 1
            for a, b in zip(s1, s2):
                kls.append(_kl_pos(a["top"], b["top"]))
                lp_diffs.append(abs(a["logprob"] - b["logprob"]))
                top1_ok += int(a["token"] == b["token"])
                tot_pos += 1
        out["comparison"] = {
            "compared_positions": tot_pos,
            "kl_mean": round(sum(kls) / max(1, len(kls)), 6), "kl_max": round(max(kls, default=0.0), 6),
            "max_logprob_diff": round(max(lp_diffs, default=0.0), 6),
            "top1_match_rate": round(top1_ok / max(1, tot_pos), 4),
            "first_token_match_rate": round(first_ok / max(1, len(records)), 4),
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="OpenAI-compatible streaming perf & logprobs/KL benchmark")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("perf")
    p.add_argument("--url", required=True); p.add_argument("--model", required=True)
    p.add_argument("--concurrency", type=int, default=4); p.add_argument("--requests", type=int, default=8)
    p.add_argument("--input-len", type=int, default=1024); p.add_argument("--output-len", type=int, default=256)
    p.add_argument("--prompts"); p.add_argument("--scenario"); p.add_argument("--warmup", type=int, default=1)
    p.add_argument("--chat", action="store_true"); p.add_argument("--disable-thinking", action="store_true")
    p.add_argument("--ignore-eos", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--timeout", type=float, default=300.0); p.add_argument("--out")

    lp = sub.add_parser("logprobs")
    lp.add_argument("--url", required=True); lp.add_argument("--model", required=True)
    lp.add_argument("--prompts"); lp.add_argument("--max-tokens", type=int, default=32)
    lp.add_argument("--top-logprobs", type=int, default=5); lp.add_argument("--ref")
    lp.add_argument("--chat", action="store_true"); lp.add_argument("--disable-thinking", action="store_true")
    lp.add_argument("--timeout", type=float, default=120.0); lp.add_argument("--out")

    args = ap.parse_args()
    res = run_perf(args) if args.cmd == "perf" else run_logprobs(args)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", "utf-8")
    summary = {k: v for k, v in res.items() if k != "records"}
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
