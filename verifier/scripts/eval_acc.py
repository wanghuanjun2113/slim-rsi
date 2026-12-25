#!/usr/bin/env python3
"""Zero-dependency fixed-order accuracy evaluator outputting per-item results for paired McNemar."""
from __future__ import annotations

import argparse, concurrent.futures, json, re, urllib.request
from pathlib import Path
from typing import Any

NUM_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?")
CHOICE_RE = re.compile(r"\b([A-J])\b")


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
    return text.strip()


def _is_correct(pred: str, gold: str, task: str) -> bool:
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
        clean, unfin = _strip_think(raw or "")
        pred = _extract_pred(clean, args.task)
        gold = str(row.get("answer") or row.get("gold") or "")
        return {
            "id": str(row.get("id", idx)), "index": idx, "correct": _is_correct(pred, gold, args.task),
            "pred": pred, "gold": gold, "truncated": finish == "length",
            "unfinished_thinking": unfin, "finish_reason": finish, "error": None,
            "tail": (raw or "")[-120:],
        }
    except Exception as exc:
        return {"id": str(row.get("id", idx)), "index": idx, "correct": False, "pred": "", "gold": str(row.get("answer", "")),
                "truncated": False, "unfinished_thinking": False, "finish_reason": "error", "error": str(exc), "tail": ""}


def main() -> int:
    ap = argparse.ArgumentParser(description="Fixed-order OpenAI-compatible accuracy evaluator")
    ap.add_argument("--url", required=True); ap.add_argument("--model", required=True)
    ap.add_argument("--dataset", required=True); ap.add_argument("--task", required=True, choices=["gsm8k", "math", "choice", "exact"])
    ap.add_argument("--concurrency", type=int, default=4); ap.add_argument("--max-tokens", type=int, default=512)
    ap.add_argument("--chat", action="store_true"); ap.add_argument("--disable-thinking", action="store_true")
    ap.add_argument("--template"); ap.add_argument("--stop", action="append")
    ap.add_argument("--limit", type=int); ap.add_argument("--smoke", type=int, help="Run first N items to inspect template/truncations")
    ap.add_argument("--timeout", type=float, default=180.0); ap.add_argument("--out")
    args = ap.parse_args()

    with Path(args.dataset).open("r", encoding="utf-8", newline="\n") as fh:
        rows = [json.loads(l) for l in fh if l.strip()]
    cap = args.smoke or args.limit
    if cap:
        rows = rows[:cap]
    endpoint = f"{args.url.rstrip('/')}/{'chat/completions' if args.chat else 'completions'}"
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        items = list(ex.map(lambda pair: _eval_one(pair[0], pair[1], args, endpoint), enumerate(rows)))
    items.sort(key=lambda x: x["index"])

    n = len(items)
    corr = sum(int(x["correct"]) for x in items)
    trunc = sum(int(x["truncated"]) for x in items)
    unfin = sum(int(x["unfinished_thinking"]) for x in items)
    errs = sum(int(x["error"] is not None) for x in items)
    res = {
        "task": args.task, "dataset": str(args.dataset), "smoke": bool(args.smoke),
        "protocol": {"concurrency": args.concurrency, "max_tokens": args.max_tokens, "chat": bool(args.chat), "n": n},
        "n": n, "correct": corr, "score": round(corr / max(1, n), 5),
        "truncated": trunc, "truncation_rate": round(trunc / max(1, n), 4),
        "unfinished_thinking": unfin, "errors": errs,
        "items": [{k: v for k, v in x.items() if k != "tail"} for x in items],
    }
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", "utf-8")
    summary = {k: v for k, v in res.items() if k != "items"}
    if args.smoke:
        summary["samples"] = [{"id": x["id"], "pred": x["pred"], "gold": x["gold"], "ok": x["correct"],
                               "trunc": x["truncated"], "unfin_think": x["unfinished_thinking"], "tail": x["tail"]} for x in items]
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
