from __future__ import annotations

import concurrent.futures
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(os.environ.get("FLEET_TESTS_DIR", "/tests"))
POLICY = Path(os.environ.get("FLEET_POLICY_DIR", "/app/policy"))
TRACES = TESTS / "traces"
PRISTINE_SIM = TESTS / "fleetsim"
POLICY_USER = "agent"
TRACE_TIMEOUT = 270
WORKERS = 2


def policy_user_args():
    if os.geteuid() != 0:
        return []
    try:
        pwd.getpwnam(POLICY_USER)
    except KeyError:
        return []
    return ["--policy-user", POLICY_USER]


def run_trace(sim_root: str, trace: Path) -> dict:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONHASHSEED": "0", "LANG": "C.UTF-8"}
    cmd = [sys.executable, "-m", "fleetsim", "run", "--policy", str(POLICY), "--trace", str(trace), *policy_user_args()]
    try:
        res = subprocess.run(cmd, cwd=sim_root, env=env, capture_output=True, text=True, timeout=TRACE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"error": f"timed out after {TRACE_TIMEOUT}s"}
    try:
        return json.loads(res.stdout)
    except Exception:
        return {"error": f"exit {res.returncode}; stderr tail:\n{res.stderr[-2500:]}"}


def check(report: dict, trace: dict) -> list[str]:
    if "error" in report:
        return [report["error"]]
    t = trace["targets"]
    n = len(trace["tasks"])
    problems = []
    if report.get("trace") != trace["name"]:
        problems.append(f"report is for {report.get('trace')!r}")
    if report.get("tasks_total") != n or report.get("tasks_completed") != n:
        problems.append(f"completed {report.get('tasks_completed')}/{n} tasks")
    p95 = report.get("p95_latency_s")
    if p95 is None or p95 > t["slo_p95_seconds"]:
        problems.append(f"p95 latency {p95}s > SLO {t['slo_p95_seconds']}s")
    if not isinstance(report.get("cost"), (int, float)) or report["cost"] > t["cost_budget"] + 1e-9:
        problems.append(f"cost ${report.get('cost')} > budget ${t['cost_budget']}")
    if report.get("oom_events") != 0 or t["max_oom"] != 0:
        problems.append(f"{report.get('oom_events')} OOM events")
    if report.get("isolation_violations") != 0:
        problems.append(f"{report.get('isolation_violations')} isolation violations")
    if report.get("invalid_actions") != 0:
        problems.append(f"{report.get('invalid_actions')} invalid actions: {report.get('invalid_action_log', [])[:5]}")
    return problems


class FleetPolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="fleetsim-")
        os.chmod(cls.tmp, 0o755)
        shutil.copytree(PRISTINE_SIM, Path(cls.tmp) / "fleetsim", ignore=shutil.ignore_patterns("__pycache__"))
        for root, dirs, files in os.walk(cls.tmp):
            for d in dirs:
                os.chmod(os.path.join(root, d), 0o755)
            for f in files:
                os.chmod(os.path.join(root, f), 0o644)
        if os.geteuid() == 0:
            os.chmod(TESTS, 0o700)
        cls.traces = sorted(TRACES.glob("*.json"))
        cls.results = {}
        with concurrent.futures.ThreadPoolExecutor(WORKERS) as ex:
            futs = {p: ex.submit(run_trace, cls.tmp, p) for p in cls.traces}
            for p, f in futs.items():
                cls.results[p.name] = f.result()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_policy_package_present(self):
        self.assertTrue((POLICY / "__init__.py").is_file(), "missing /app/policy/__init__.py")

    def test_traces(self):
        self.assertEqual(len(self.traces), 6)
        failures = {}
        for p in self.traces:
            trace = json.loads(p.read_text())
            rep = self.results[p.name]
            problems = check(rep, trace)
            t = trace["targets"]
            if "error" in rep:
                line = f"{p.stem:<26} ERROR"
            else:
                line = (f"{p.stem:<26} cost {rep['cost']:.4f}/{t['cost_budget']}  p95 {rep['p95_latency_s']}/{t['slo_p95_seconds']}  "
                        f"done {rep['tasks_completed']}/{rep['tasks_total']}  oom {rep['oom_events']}  "
                        f"iso {rep['isolation_violations']}  invalid {rep['invalid_actions']}  preempt {rep.get('preemptions')}  "
                        f"reserved ${rep.get('reserved_cost')}  throttle {rep['throttle_pct']}%")
            print(("PASS " if not problems else "FAIL ") + line, flush=True)
            for pr in problems:
                print("     - " + pr, flush=True)
            if problems:
                failures[p.stem] = problems
        self.assertFalse(failures, f"{len(failures)}/{len(self.traces)} traces failed: {sorted(failures)}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
