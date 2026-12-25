#!/usr/bin/env python3
"""Zero-dependency OpenAI-compatible HTTP benchmark (perf / stability / logprobs) with vLLM /metrics telemetry."""
from __future__ import annotations

import argparse, concurrent.futures, json, math, re, threading, time, urllib.parse, urllib.request
from pathlib import Path
from typing import Any

PERF_SCHEMA_VERSION = "s4.perf.v1"
DEFAULT_LOGPROB_PROMPTS = [
    "Explain why floating-point addition is not associative in GPU reductions in two sentences.",
    "Solve step by step: A store has 48 apples, sells 19, and receives 35 more. How many apples remain?",
    "Write a concise Python function to compute binary search on a sorted list.",
    "Compare memory-bandwidth-bound decode and compute-bound prefill in transformer inference.",
]

_PROM_LINE_RE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|NaN|[+-]Inf)$")
_PROM_LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:\\.|[^"\\])*)"')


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


def derive_metrics_url(api_url: str) -> str:
    p = urllib.parse.urlparse(api_url)
    return f"{p.scheme}://{p.netloc}/metrics"


def parse_prometheus_text(text: str) -> dict[str, list[tuple[dict[str, str], float]]]:
    parsed: dict[str, list[tuple[dict[str, str], float]]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _PROM_LINE_RE.match(line)
        if not m:
            continue
        name, lbl_str, val_str = m.groups()
        try:
            val = float(val_str)
        except ValueError:
            continue
        if not math.isfinite(val):
            continue
        labels = dict(_PROM_LABEL_RE.findall(lbl_str)) if lbl_str else {}
        parsed.setdefault(name, []).append((labels, val))
    return parsed


def fetch_prometheus(metrics_url: str | None, timeout: float = 5.0) -> dict[str, list[tuple[dict[str, str], float]]] | None:
    if not metrics_url:
        return None
    try:
        with urllib.request.urlopen(metrics_url, timeout=timeout) as resp:
            return parse_prometheus_text(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _sum_metric(snap: dict[str, list[tuple[dict[str, str], float]]] | None, names: tuple[str, ...]) -> float | None:
    if not snap:
        return None
    for n in names:
        if n in snap:
            return sum(v for _, v in snap[n])
    return None


def _avg_metric(snap: dict[str, list[tuple[dict[str, str], float]]] | None, names: tuple[str, ...]) -> float | None:
    if not snap:
        return None
    for n in names:
        if n in snap and snap[n]:
            vals = [v for _, v in snap[n]]
            return sum(vals) / len(vals)
    return None


def _pos_map(snap: dict[str, list[tuple[dict[str, str], float]]] | None, name: str) -> dict[str, float]:
    out: dict[str, float] = {}
    if not snap or name not in snap:
        return out
    for lbls, v in snap[name]:
        pos = lbls.get("position")
        if pos is not None:
            out[pos] = out.get(pos, 0.0) + v
    return out


def parse_server_log(log_path: str | Path | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not log_path:
        return out
    p = Path(log_path)
    if not p.exists():
        return out
    text = p.read_text("utf-8", errors="replace")
    if (m := list(re.finditer(r"(?:GPU|NPU)\s+KV\s+cache\s+size:\s*([\d,]+)\s*tokens", text, re.IGNORECASE))):
        out["capacity_tokens"] = int(m[-1].group(1).replace(",", ""))
    if (m := list(re.finditer(r"Maximum\s+concurrency\s+for\s*([\d,]+)\s*tokens\s+per\s+request:\s*([\d.]+)x", text, re.IGNORECASE))):
        out["max_concurrency_ref_tokens"] = int(m[-1].group(1).replace(",", ""))
        out["max_concurrency_x"] = float(m[-1].group(2))
    if (m := list(re.finditer(r"#\s*(?:GPU|NPU)\s*blocks:\s*([\d,]+)", text, re.IGNORECASE))):
        out["num_blocks"] = int(m[-1].group(1).replace(",", ""))
    if (m := list(re.finditer(r"Available\s+KV\s+cache\s+memory:\s*([\d.]+)\s*GiB", text, re.IGNORECASE))):
        out["memory_gib"] = float(m[-1].group(1))
    if (m := list(re.finditer(r"\bblock_size[=:]\s*(\d+)", text))):
        out["block_size"] = int(m[-1].group(1))
    return out


def extract_kv_capacity(
    metrics_snap: dict[str, list[tuple[dict[str, str], float]]] | None = None,
    server_log: str | Path | None = None,
    override_tokens: int | None = None,
) -> dict[str, Any]:
    cap: dict[str, Any] = {
        "capacity_tokens": None, "num_blocks": None, "block_size": None,
        "memory_gib": None, "max_concurrency_x": None, "max_concurrency_ref_tokens": None,
        "enable_prefix_caching": None, "source": None,
    }
    sources: list[str] = []
    if metrics_snap and "vllm:cache_config_info" in metrics_snap:
        lbls = metrics_snap["vllm:cache_config_info"][-1][0]
        sources.append("metrics")
        for k in ("num_gpu_blocks", "num_npu_blocks"):
            if lbls.get(k) and lbls[k].isdigit():
                cap["num_blocks"] = int(lbls[k])
                break
        if lbls.get("block_size") and lbls["block_size"].isdigit():
            cap["block_size"] = int(lbls["block_size"])
        if cap["num_blocks"] is not None and cap["block_size"] is not None:
            cap["capacity_tokens"] = cap["num_blocks"] * cap["block_size"]
        if "enable_prefix_caching" in lbls:
            cap["enable_prefix_caching"] = lbls["enable_prefix_caching"].lower() == "true"

    log_info = parse_server_log(server_log)
    if log_info:
        sources.append("server_log")
        for k, v in log_info.items():
            if v is not None:
                cap[k] = v
        if cap["capacity_tokens"] is None and cap["num_blocks"] and cap["block_size"]:
            cap["capacity_tokens"] = cap["num_blocks"] * cap["block_size"]

    if override_tokens is not None:
        cap["capacity_tokens"] = int(override_tokens)
        sources.append("override")
    cap["source"] = "+".join(sources) if sources else None
    return cap


class MetricsSampler:
    """Polls vLLM Prometheus /metrics over a run window and computes standardized KV & spec-decode stats."""

    def __init__(
        self,
        metrics_url: str | None,
        interval_s: float = 1.0,
        server_log: str | Path | None = None,
        kv_cache_tokens: int | None = None,
    ) -> None:
        self.metrics_url = metrics_url
        self.interval_s = max(0.2, interval_s)
        self.server_log = server_log
        self.kv_cache_tokens = kv_cache_tokens
        self.before: dict[str, list[tuple[dict[str, str], float]]] | None = None
        self.after: dict[str, list[tuple[dict[str, str], float]]] | None = None
        self.kv_samples: list[tuple[float, float]] = []
        self.running_samples: list[float] = []
        self.waiting_samples: list[float] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0 = 0.0

    def _record_sample(self, snap: dict[str, list[tuple[dict[str, str], float]]] | None) -> None:
        if not snap:
            return
        t_rel = time.perf_counter() - self._t0
        kv = _avg_metric(snap, ("vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc"))
        if kv is not None:
            pct = kv * 100.0 if kv <= 1.0 + 1e-6 else kv
            self.kv_samples.append((t_rel, round(pct, 3)))
        run = _sum_metric(snap, ("vllm:num_requests_running",))
        if run is not None:
            self.running_samples.append(run)
        wait = _sum_metric(snap, ("vllm:num_requests_waiting",))
        if wait is not None:
            self.waiting_samples.append(wait)

    def _loop(self) -> None:
        first_wait = min(0.2, self.interval_s * 0.5)
        if not self._stop.wait(first_wait):
            self._record_sample(fetch_prometheus(self.metrics_url))
            while not self._stop.wait(self.interval_s):
                self._record_sample(fetch_prometheus(self.metrics_url))

    def __enter__(self) -> MetricsSampler:
        self._t0 = time.perf_counter()
        self.before = fetch_prometheus(self.metrics_url)
        if self.metrics_url:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)
        self.after = fetch_prometheus(self.metrics_url)

    def summarize(self) -> tuple[dict[str, Any], dict[str, Any]]:
        cap = extract_kv_capacity(self.after or self.before, self.server_log, self.kv_cache_tokens)
        end_kv_raw = _avg_metric(self.after, ("vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc"))
        end_kv = round(end_kv_raw * 100.0 if end_kv_raw <= 1.0 + 1e-6 else end_kv_raw, 3) if end_kv_raw is not None else None
        vals = [v for _, v in self.kv_samples]
        usage_pct = {
            "mean": round(sum(vals) / len(vals), 3) if vals else end_kv,
            "p95": _pct(vals, 95) if vals else end_kv,
            "max": round(max(vals), 3) if vals else end_kv,
            "end": end_kv,
            "samples": len(vals),
        }

        h0 = _sum_metric(self.before, ("vllm:prefix_cache_hits_total", "vllm:prefix_cache_hits", "vllm:gpu_prefix_cache_hits_total"))
        h1 = _sum_metric(self.after, ("vllm:prefix_cache_hits_total", "vllm:prefix_cache_hits", "vllm:gpu_prefix_cache_hits_total"))
        q0 = _sum_metric(self.before, ("vllm:prefix_cache_queries_total", "vllm:prefix_cache_queries", "vllm:gpu_prefix_cache_queries_total"))
        q1 = _sum_metric(self.after, ("vllm:prefix_cache_queries_total", "vllm:prefix_cache_queries", "vllm:gpu_prefix_cache_queries_total"))
        hits_d = max(0.0, h1 - h0) if h0 is not None and h1 is not None else None
        queries_d = max(0.0, q1 - q0) if q0 is not None and q1 is not None else None
        if hits_d is not None and queries_d is not None and queries_d > 0:
            hit_rate: float | None = round(hits_d / queries_d, 4)
        else:
            g = _avg_metric(self.after, ("vllm:gpu_prefix_cache_hit_rate", "vllm:prefix_cache_hit_rate"))
            hit_rate = round(g, 4) if g is not None and g >= 0 else None

        p0 = _sum_metric(self.before, ("vllm:num_preemptions_total", "vllm:num_preemptions"))
        p1 = _sum_metric(self.after, ("vllm:num_preemptions_total", "vllm:num_preemptions"))
        preemptions = int(max(0.0, p1 - p0)) if p0 is not None and p1 is not None else None

        kv_block = {
            **cap,
            "usage_pct": usage_pct,
            "prefix_cache_hit_rate": hit_rate,
            "prefix_cache_hits": int(hits_d) if hits_d is not None else None,
            "prefix_cache_queries": int(queries_d) if queries_d is not None else None,
            "num_preemptions": preemptions,
            "num_requests_running_max": int(max(self.running_samples)) if self.running_samples else None,
            "num_requests_waiting_max": int(max(self.waiting_samples)) if self.waiting_samples else None,
        }

        d0 = _sum_metric(self.before, ("vllm:spec_decode_num_drafts_total",))
        d1 = _sum_metric(self.after, ("vllm:spec_decode_num_drafts_total",))
        dt0 = _sum_metric(self.before, ("vllm:spec_decode_num_draft_tokens_total",))
        dt1 = _sum_metric(self.after, ("vllm:spec_decode_num_draft_tokens_total",))
        a0 = _sum_metric(self.before, ("vllm:spec_decode_num_accepted_tokens_total",))
        a1 = _sum_metric(self.after, ("vllm:spec_decode_num_accepted_tokens_total",))
        drafts = max(0.0, d1 - d0) if d0 is not None and d1 is not None else 0.0
        draft_toks = max(0.0, dt1 - dt0) if dt0 is not None and dt1 is not None else 0.0
        acc_toks = max(0.0, a1 - a0) if a0 is not None and a1 is not None else 0.0

        if drafts > 0:
            pm0 = _pos_map(self.before, "vllm:spec_decode_num_accepted_tokens_per_pos_total")
            pm1 = _pos_map(self.after, "vllm:spec_decode_num_accepted_tokens_per_pos_total")
            per_pos = {pos: round(max(0.0, pm1[pos] - pm0.get(pos, 0.0)) / drafts, 4) for pos in sorted(pm1, key=lambda x: int(x) if x.isdigit() else 999)}
            spec_block: dict[str, Any] = {
                "enabled": True,
                "mean_acceptance_length": round(1.0 + acc_toks / drafts, 4),
                "acceptance_rate": round(acc_toks / draft_toks, 4) if draft_toks > 0 else None,
                "num_drafts": int(drafts),
                "num_draft_tokens": int(draft_toks),
                "num_accepted_tokens": int(acc_toks),
                "per_pos_acceptance_rate": per_pos,
            }
        else:
            v0_acc = _avg_metric(self.after, ("vllm:spec_decode_draft_acceptance_rate",))
            v0_len = _avg_metric(self.after, ("vllm:spec_decode_mean_acceptance_length",))
            enabled = v0_acc is not None or v0_len is not None
            spec_block = {
                "enabled": enabled,
                "mean_acceptance_length": round(v0_len, 4) if v0_len is not None else None,
                "acceptance_rate": round(v0_acc, 4) if v0_acc is not None else None,
                "num_drafts": 0 if d1 is not None else None,
                "num_draft_tokens": 0 if dt1 is not None else None,
                "num_accepted_tokens": 0 if a1 is not None else None,
                "per_pos_acceptance_rate": {},
            }
        return kv_block, spec_block


def _stream_one(url: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
    t0, first_t, chunks, finish = time.perf_counter(), None, 0, None
    usage_in, usage_out = None, None
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            obj = json.loads(data)
            if isinstance(obj.get("usage"), dict):
                if obj["usage"].get("prompt_tokens") is not None:
                    usage_in = int(obj["usage"]["prompt_tokens"])
                if obj["usage"].get("completion_tokens") is not None:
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
    return {
        "ttft_ms": ttft_ms, "tpot_ms": tpot_ms, "e2e_ms": e2e_ms,
        "in_tokens": usage_in, "out_tokens": out_toks, "finish_reason": finish, "done_ts": t1,
    }


def _make_perf_body(model: str, output_len: int, chat: bool, disable_thinking: bool, ignore_eos: bool, prompt: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model, "max_tokens": output_len, "temperature": 0.0,
        "stream": True, "stream_options": {"include_usage": True},
    }
    if ignore_eos:
        body["ignore_eos"] = True
    if chat:
        body["messages"] = [{"role": "user", "content": str(prompt)}]
        if disable_thinking:
            body["chat_template_kwargs"] = {"enable_thinking": False}
    else:
        body["prompt"] = prompt
    return body


def _load_or_build_prompts(prompts_path: str | None, input_len: int, count: int) -> list[Any]:
    if prompts_path:
        with Path(prompts_path).open("r", encoding="utf-8", newline="\n") as fh:
            rows = [json.loads(l) for l in fh if l.strip()]
        prompts = [r.get("prompt_ids") or r.get("prompt") or r.get("question") for r in rows]
    else:
        base_words = " ".join(f"w{i % 997}" for i in range(max(1, input_len)))
        prompts = [f"req-{idx}: {base_words}" for idx in range(max(1, count))]
    while len(prompts) < count:
        prompts.extend(prompts)
    return prompts[:count]


def _pack_perf_result(
    scenario: str,
    protocol: dict[str, Any],
    results: list[dict[str, Any]],
    errors: list[str],
    wall_s: float,
    kv_block: dict[str, Any],
    spec_block: dict[str, Any],
    stability_block: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tot_in = sum((r["in_tokens"] if r["in_tokens"] is not None else protocol["input_len"]) for r in results)
    tot_out = sum(r["out_tokens"] for r in results)
    return {
        "schema_version": PERF_SCHEMA_VERSION,
        "scenario": scenario,
        "protocol": protocol,
        "requests": {
            "ok": len(results),
            "errors": len(errors),
            "truncations": sum(1 for r in results if r["finish_reason"] == "length"),
            "error_samples": errors[:5],
        },
        "latency": {
            "ttft_ms": _stats([r["ttft_ms"] for r in results]),
            "tpot_ms": _stats([r["tpot_ms"] for r in results]),
            "e2e_ms": _stats([r["e2e_ms"] for r in results]),
        },
        "throughput": {
            "wall_s": round(wall_s, 3),
            "input_tokens": int(tot_in),
            "output_tokens": int(tot_out),
            "output_tok_s": round(tot_out / max(1e-6, wall_s), 3),
            "total_tok_s": round((tot_in + tot_out) / max(1e-6, wall_s), 3),
            "req_s": round(len(results) / max(1e-6, wall_s), 4),
        },
        "kv_cache": kv_block,
        "spec_decode": spec_block,
        "stability": stability_block,
    }


def run_perf(args: argparse.Namespace) -> dict[str, Any]:
    endpoint = f"{args.url.rstrip('/')}/{'chat/completions' if args.chat else 'completions'}"
    prompts = _load_or_build_prompts(args.prompts, args.input_len, args.requests + args.warmup)
    for w in range(args.warmup):
        _stream_one(endpoint, _make_perf_body(args.model, args.output_len, args.chat, args.disable_thinking, args.ignore_eos, prompts[w]), args.timeout)

    items = prompts[args.warmup : args.warmup + args.requests]
    m_url = None if args.no_metrics else (args.metrics_url or derive_metrics_url(args.url))
    results, errors = [], []
    with MetricsSampler(m_url, interval_s=args.metrics_interval, server_log=args.server_log, kv_cache_tokens=args.kv_cache_tokens) as sampler:
        t0 = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
            futs = [
                ex.submit(_stream_one, endpoint, _make_perf_body(args.model, args.output_len, args.chat, args.disable_thinking, args.ignore_eos, p), args.timeout)
                for p in items
            ]
            for f in futs:
                try:
                    results.append(f.result())
                except Exception as exc:
                    errors.append(str(exc))
        wall_s = max(1e-6, time.perf_counter() - t0)
    kv_block, spec_block = sampler.summarize()
    scenario = args.scenario or f"{args.input_len}_{args.output_len}_c{args.concurrency}"
    protocol = {
        "input_len": args.input_len, "output_len": args.output_len, "concurrency": args.concurrency,
        "requests": args.requests, "warmup": args.warmup, "chat": bool(args.chat),
        "ignore_eos": bool(args.ignore_eos), "duration_s": None,
    }
    return _pack_perf_result(scenario, protocol, results, errors, wall_s, kv_block, spec_block, stability_block=None)


def run_stability(args: argparse.Namespace) -> dict[str, Any]:
    endpoint = f"{args.url.rstrip('/')}/{'chat/completions' if args.chat else 'completions'}"
    prompts = _load_or_build_prompts(args.prompts, args.input_len, max(64, args.concurrency * 8))
    for w in range(args.warmup):
        _stream_one(endpoint, _make_perf_body(args.model, args.output_len, args.chat, args.disable_thinking, args.ignore_eos, prompts[w % len(prompts)]), args.timeout)

    m_url = None if args.no_metrics else (args.metrics_url or derive_metrics_url(args.url))
    results, errors = [], []
    lock = threading.Lock()
    counter = [0]
    consec_err, max_consec_err = [0], [0]

    with MetricsSampler(m_url, interval_s=args.metrics_interval, server_log=args.server_log, kv_cache_tokens=args.kv_cache_tokens) as sampler:
        t0 = time.perf_counter()
        deadline = t0 + args.duration_s

        def worker() -> None:
            while time.perf_counter() < deadline:
                with lock:
                    idx = counter[0]
                    counter[0] += 1
                p = prompts[idx % len(prompts)]
                try:
                    r = _stream_one(endpoint, _make_perf_body(args.model, args.output_len, args.chat, args.disable_thinking, args.ignore_eos, p), args.timeout)
                    with lock:
                        results.append(r)
                        consec_err[0] = 0
                except Exception as exc:
                    with lock:
                        errors.append(str(exc))
                        consec_err[0] += 1
                        max_consec_err[0] = max(max_consec_err[0], consec_err[0])

        threads = [threading.Thread(target=worker) for _ in range(args.concurrency)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        wall_s = max(1e-6, time.perf_counter() - t0)
        if args.drain_wait_s > 0:
            time.sleep(args.drain_wait_s)

    kv_block, spec_block = sampler.summarize()
    results.sort(key=lambda r: r["done_ts"])
    mid = len(results) // 2
    early, late = results[:mid], results[mid:]
    ttft_early_p99 = _pct([r["ttft_ms"] for r in early], 99) if early else 0.0
    ttft_late_p99 = _pct([r["ttft_ms"] for r in late], 99) if late else 0.0
    tpot_early_p99 = _pct([r["tpot_ms"] for r in early], 99) if early else 0.0
    tpot_late_p99 = _pct([r["tpot_ms"] for r in late], 99) if late else 0.0

    kv_mid = max(1, len(sampler.kv_samples) // 2) if len(sampler.kv_samples) >= 2 else len(sampler.kv_samples)
    kv_early = [v for _, v in sampler.kv_samples[:kv_mid]]
    kv_late = [v for _, v in sampler.kv_samples[kv_mid:]] if len(sampler.kv_samples) >= 2 else kv_early

    windows: list[dict[str, Any]] = []
    win_s = max(1.0, args.window_s)
    n_win = max(1, int(math.ceil(wall_s / win_s)))
    for wi in range(n_win):
        lo_t, hi_t = t0 + wi * win_s, t0 + (wi + 1) * win_s
        w_res = [r for r in results if lo_t <= r["done_ts"] < hi_t]
        w_kv = [v for ts, v in sampler.kv_samples if wi * win_s <= ts < (wi + 1) * win_s]
        if w_res or w_kv:
            windows.append({
                "window_idx": wi, "start_s": round(wi * win_s, 1), "end_s": round(min(wall_s, (wi + 1) * win_s), 1),
                "ok": len(w_res),
                "ttft_p95_ms": _pct([r["ttft_ms"] for r in w_res], 95) if w_res else None,
                "tpot_p95_ms": _pct([r["tpot_ms"] for r in w_res], 95) if w_res else None,
                "kv_usage_max_pct": round(max(w_kv), 3) if w_kv else None,
            })

    total_reqs = len(results) + len(errors)
    stability_block = {
        "target_duration_s": args.duration_s,
        "actual_wall_s": round(wall_s, 3),
        "error_rate": round(len(errors) / max(1, total_reqs), 5),
        "max_consecutive_errors": max_consec_err[0],
        "ttft_p99_early_ms": ttft_early_p99,
        "ttft_p99_late_ms": ttft_late_p99,
        "ttft_p99_drift_ratio": round(ttft_late_p99 / ttft_early_p99, 4) if ttft_early_p99 > 0 else None,
        "tpot_p99_early_ms": tpot_early_p99,
        "tpot_p99_late_ms": tpot_late_p99,
        "tpot_p99_drift_ratio": round(tpot_late_p99 / tpot_early_p99, 4) if tpot_early_p99 > 0 else None,
        "kv_usage_early_mean_pct": round(sum(kv_early) / len(kv_early), 3) if kv_early else None,
        "kv_usage_late_mean_pct": round(sum(kv_late) / len(kv_late), 3) if kv_late else None,
        "kv_usage_end_after_drain_pct": kv_block["usage_pct"]["end"],
        "windows": windows,
    }
    scenario = args.scenario or f"stability_{args.input_len}_{args.output_len}_c{args.concurrency}_{int(args.duration_s)}s"
    protocol = {
        "input_len": args.input_len, "output_len": args.output_len, "concurrency": args.concurrency,
        "requests": len(results), "warmup": args.warmup, "chat": bool(args.chat),
        "ignore_eos": bool(args.ignore_eos), "duration_s": args.duration_s,
    }
    return _pack_perf_result(scenario, protocol, results, errors, wall_s, kv_block, spec_block, stability_block=stability_block)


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


def _add_common_perf_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--url", required=True); p.add_argument("--model", required=True)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--input-len", type=int, default=8192); p.add_argument("--output-len", type=int, default=1024)
    p.add_argument("--prompts"); p.add_argument("--scenario"); p.add_argument("--warmup", type=int, default=1)
    p.add_argument("--chat", action="store_true"); p.add_argument("--disable-thinking", action="store_true")
    p.add_argument("--ignore-eos", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--metrics-url"); p.add_argument("--no-metrics", action="store_true")
    p.add_argument("--metrics-interval", type=float, default=1.0)
    p.add_argument("--server-log"); p.add_argument("--kv-cache-tokens", type=int)
    p.add_argument("--timeout", type=float, default=300.0); p.add_argument("--out")


def main() -> int:
    ap = argparse.ArgumentParser(description="OpenAI-compatible perf / L3 stability / logprobs benchmark with vLLM /metrics")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("perf")
    _add_common_perf_args(p)
    p.add_argument("--requests", type=int, default=8)

    st = sub.add_parser("stability")
    _add_common_perf_args(st)
    st.add_argument("--duration-s", type=float, default=1800.0)
    st.add_argument("--window-s", type=float, default=60.0)
    st.add_argument("--drain-wait-s", type=float, default=2.0)

    lp = sub.add_parser("logprobs")
    lp.add_argument("--url", required=True); lp.add_argument("--model", required=True)
    lp.add_argument("--prompts"); lp.add_argument("--max-tokens", type=int, default=32)
    lp.add_argument("--top-logprobs", type=int, default=5); lp.add_argument("--ref")
    lp.add_argument("--chat", action="store_true"); lp.add_argument("--disable-thinking", action="store_true")
    lp.add_argument("--timeout", type=float, default=120.0); lp.add_argument("--out")

    args = ap.parse_args()
    if args.cmd == "perf":
        res = run_perf(args)
    elif args.cmd == "stability":
        res = run_stability(args)
    else:
        res = run_logprobs(args)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", "utf-8")
    summary = {k: v for k, v in res.items() if k != "records"}
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
