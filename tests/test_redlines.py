"""Redline & scenario integration tests for Project S4 (inline mock adapter, real git + seal)."""
from __future__ import annotations
import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from harness.kernel.cli import _init_task
from harness.kernel.config import load_config, load_task_config
from harness.kernel.evaluator import evaluate
from harness.kernel.guard import check_guard, write_seal
from harness.kernel.ledger import hash_bundle, leaderboard, load_runs
from harness.kernel.slots import SlotBusyError, SlotManager

MOCK_ADAPTER = """import argparse, json, os, time
ap = argparse.ArgumentParser(); ap.add_argument("--tier"); ap.add_argument("--repo"); ap.add_argument("--candidate")
args = ap.parse_args()
if (sl := float(os.environ.get("MOCK_SLEEP", "0"))) > 0: time.sleep(sl)
sc, role, sp = json.loads(os.environ["HARNESS_SCENARIOS_JSON"]), os.environ["HARNESS_ROLE"], float(os.environ.get("MOCK_SPEEDUP", "1.0"))
out_len = int(os.environ.get("MOCK_OUT_LEN", "0"))
actual = {k: {"input_len": v["input_len"], "output_len": out_len or v["output_len"], "concurrency": v["concurrency"]} for k, v in sc.items()}
perf = {k: {"throughput_tok_s": 1000.0 * sp, "ttft_ms": 400.0 / sp, "tpot_ms": 20.0 / sp} for k in sc} if role != "confirm" else {}
drop, base_acc = float(os.environ.get("MOCK_ACC_DROP", "0.0")), {"gsm8k": 0.90, "mmlu_pro": 0.75, "gpqa_diamond": 0.56}
acc = {b: round(v - (drop if b == "gsm8k" else 0.0), 5) for b, v in base_acc.items()} if args.tier != "l1" else {}
det = {b: {"n": int(os.environ.get("MOCK_N", "200")), "truncated": 0} for b in acc}
if "MOCK_PL" in os.environ and "gsm8k" in det:
    det["gsm8k"].update(paired_losses=int(os.environ["MOCK_PL"]), paired_gains=int(os.environ.get("MOCK_PG", "0")))
print(json.dumps({"correctness_ok": True, "stability_ok": True, "cleanup_status": os.environ.get("MOCK_CLEANUP", "released"),
                  "remote_root_seen": os.environ.get("HARNESS_REMOTE_ROOT", ""),
                  "protocol": {"model": "m", "image": "img", "sampling": "greedy", "dataset_version": "v1", "scenarios": {} if role == "confirm" else actual},
                  "performance": perf, "accuracy": acc, "accuracy_details": det, **({"reference_accuracy": base_acc} if role == "confirm" else {})}))
"""

class RedlineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="s4_test_"))
        self.repo = self.tmp / "s4"
        shutil.copytree(ROOT, self.repo, ignore=lambda d, ns: [n for n in ns if n in (".git", "__pycache__", "state", "hosts.toml") or (Path(d).name == "tasks" and n != "_template")])
        (self.repo / "harness/hosts.toml").write_text('[hosts.h1]\nssh = "h1"\nremote_tasks_root = "/remote/s4"\n', "utf-8")
        (self.repo / "tasks/t1").mkdir(parents=True)
        self.adapter = self.repo / "tasks/t1/mock_adapter.py"
        self.adapter.write_text(MOCK_ADAPTER, "utf-8")
        self._write_task(600); self.cfg = load_config(self.repo); write_seal(self.cfg)
        for cmd in (["git", "init", "-q"], ["git", "config", "user.email", "t@t"], ["git", "config", "user.name", "t"],
                    ["git", "add", "-A"], ["git", "commit", "-q", "-m", "init"]):
            subprocess.run(cmd, cwd=self.repo, check=True)
        self.saved_env = dict(os.environ)

    def tearDown(self) -> None:
        os.environ.clear(); os.environ.update(self.saved_env); shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_task(self, budget: float = 600) -> None:
        (self.repo / "tasks/t1/task.toml").write_text(
            f'[task]\ntask_id = "t1"\nhost = "h1"\nadapter_cmd = ["{sys.executable}", "{self.adapter}"]\n'
            f'default_tp = 4\nprimary_metrics = ["ttft_ms", "tpot_ms"]\ntotal_budget_card_min = {budget}\n', "utf-8")

    def _eval(self, tier: str, cand: str, role: str = "candidate", env: dict[str, str] | None = None, **kw):
        os.environ.clear(); os.environ.update(self.saved_env)
        if env: os.environ.update(env)
        return evaluate(self.cfg, tier, self.repo, cand, task="t1", role=role, **kw)

    def test_host_init_task_and_direct_batched_l2_flow(self) -> None:
        i1 = _init_task(self.cfg, "q36_h1_lat", "h1")
        i2 = _init_task(self.cfg, "q38_h1_lat", "h1")
        self.assertTrue(i1["task_id"].endswith("_01_q36_h1_lat"))
        self.assertTrue(i2["task_id"].endswith("_02_q38_h1_lat"))
        self.assertTrue((Path(i1["local_dir"]) / "README.md").is_file())
        self.assertTrue((Path(i1["local_dir"]) / "baseline").is_dir())
        self.assertTrue((Path(i1["local_dir"]) / "candidates").is_dir())
        self.assertEqual(i1["remote_dir"], f"/remote/s4/{i1['task_id']}")
        self.assertEqual(load_task_config(self.cfg, "t1").remote_root, "/remote/s4/t1")
        self.assertTrue(self._eval("l2", "stock", "stock_ref")["passed"])
        # Direct batched L2 without mandatory L1 succeeds and updates leaderboard
        r = self._eval("l2", "batch_opt", bundle_sha256="b1", env={"MOCK_SPEEDUP": "1.25"})
        self.assertTrue(r["passed"]); self.assertEqual(r["verdict"], "improved")
        self.assertEqual(leaderboard(load_runs(self.cfg, "t1"))["best"]["candidate"], "batch_opt")

    def test_accuracy_regression_and_hard_fail_rejected(self) -> None:
        self.assertTrue(self._eval("l2", "stock", "stock_ref", env={"MOCK_N": "100"})["passed"])
        r = self._eval("l2", "bad_acc", env={"MOCK_SPEEDUP": "1.3", "MOCK_ACC_DROP": "0.04", "MOCK_N": "100", "MOCK_PL": "4", "MOCK_PG": "0"})
        self.assertFalse(r["passed"]); self.assertEqual(r["verdict"], "rejected"); self.assertTrue(r["accuracy_regressed"])

    def test_inconclusive_never_auto_passes_and_single_shot_confirm(self) -> None:
        self.assertTrue(self._eval("l2", "stock", "stock_ref", env={"MOCK_N": "50"})["passed"])
        bdir = self.repo / "tasks/t1/b"; bdir.mkdir(); (bdir / "p.diff").write_text("x\n"); sha = hash_bundle(bdir)
        r = self._eval("l2", "c_inc", bundle_sha256=sha, env={"MOCK_SPEEDUP": "1.2", "MOCK_ACC_DROP": "0.02", "MOCK_N": "50", "MOCK_PL": "1", "MOCK_PG": "0"})
        self.assertFalse(r["passed"]); self.assertEqual(r["verdict"], "inconclusive")
        self.assertIsNone(leaderboard(load_runs(self.cfg, "t1"))["best"])
        self.assertTrue(self._eval("l2", "c_inc", "confirm", bundle_sha256=sha, env={"MOCK_ACC_DROP": "0.0", "MOCK_N": "500"})["passed"])
        self.assertEqual(leaderboard(load_runs(self.cfg, "t1"))["best"]["candidate"], "c_inc")
        c2 = self._eval("l2", "c_inc", "confirm", bundle_sha256=sha, env={"MOCK_ACC_DROP": "0.0", "MOCK_N": "500"})
        self.assertFalse(c2["passed"]); self.assertIn("confirm_limit_exceeded", c2["failure_reasons"][0])

    def test_cross_length_l1_rejected_until_l1_ref(self) -> None:
        self.assertTrue(self._eval("l2", "stock", "stock_ref")["passed"])
        self.assertEqual(self._eval("l1", "c1", env={"MOCK_OUT_LEN": "256", "MOCK_SPEEDUP": "1.5"})["verdict"], "incomparable")
        self.assertTrue(self._eval("l1", "stock", "l1_ref", env={"MOCK_OUT_LEN": "256"})["passed"])
        ok = self._eval("l1", "c1", env={"MOCK_OUT_LEN": "256", "MOCK_SPEEDUP": "1.2"})
        self.assertTrue(ok["passed"]); self.assertEqual(ok["verdict"], "improved"); self.assertEqual(ok["accuracy_status"], "not_measured")

    def test_anti_cherry_pick_retraction(self) -> None:
        self.assertTrue(self._eval("l2", "stock", "stock_ref")["passed"])
        self.assertTrue(self._eval("l2", "flaky", bundle_sha256="sha1", env={"MOCK_SPEEDUP": "1.25"})["passed"])
        self.assertFalse(self._eval("l2", "flaky", bundle_sha256="sha1", env={"MOCK_SPEEDUP": "1.25", "MOCK_ACC_DROP": "0.05"})["passed"])
        lb = leaderboard(load_runs(self.cfg, "t1")); self.assertIsNone(lb["best"]); self.assertIn("flaky", lb["retracted"])

    def test_kernel_seal_tamper_fails_closed(self) -> None:
        g0 = check_guard(self.cfg, self.repo)
        self.assertTrue(g0["passed"]); self.assertGreater(g0["metrics"]["total_tracked_lines"], 0)
        (self.repo / "harness/kernel/cli.py").write_text((self.repo / "harness/kernel/cli.py").read_text() + "\n# tamper\n")
        g = check_guard(self.cfg, self.repo); self.assertFalse(g["passed"])
        r = self._eval("l2", "stock", "stock_ref"); self.assertFalse(r["passed"]); self.assertTrue(r["guard_failed"])

    def test_slot_mutex_and_exclusive(self) -> None:
        sm = SlotManager(self.cfg)
        with sm.lease(tp_size=4) as s0:
            with sm.lease(tp_size=4) as s1:
                self.assertNotEqual(s0.slot_id, s1.slot_id)
                with self.assertRaises(SlotBusyError):
                    with sm.lease(tp_size=4): pass
            with self.assertRaises(SlotBusyError):
                with sm.lease(tp_size=4, exclusive=True): pass

    def test_timeout_124_and_budget_cap(self) -> None:
        self._write_task(0.05)
        r = self._eval("l2", "stock", "stock_ref", timeout_override_sec=1, env={"MOCK_SLEEP": "5"})
        self.assertFalse(r["passed"]); self.assertTrue(r["timed_out"]); self.assertGreater(r["card_min"], 0.05)
        self.assertIn("budget_exceeded", self._eval("l2", "stock", "stock_ref")["failure_reasons"][0])

if __name__ == "__main__":
    unittest.main()
