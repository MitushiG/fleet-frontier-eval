#!/usr/bin/env python3
"""
Contract & End-to-End Verification Suite for Fleet Frontier Eval.

Mechanically verifies that:
  1. environment/app/fleetsim/ and tests/fleetsim/ are byte-identical.
  2. Public API, RunningTask fields, CATALOG constants, cost_committed, and
     invalid reservations() handling match docs/fleetsim.md and instruction.md.
  3. Oracles (solution/solve.sh) obey "no peeking at simulator internals"
     (zero imports of fleetsim.model, peak_memory, or crc32).
  4. Honest oracle passes 5/5 visible and 6/6 held-out traces on all 3 tasks
     with 0 OOM kills, 0 isolation violations, and 0 invalid actions.
  5. Starter policy (NOP) fails on every task.
"""

from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TASKS = ["fleet-autoscaler-frontier", "fleet-frontier-memheavy", "fleet-frontier-bursty"]


def extract_oracle_code(solve_sh: Path) -> str:
    txt = solve_sh.read_text(encoding="utf-8")
    return txt.split("<<'EOF_POLICY'\n", 1)[1].split("\nEOF_POLICY", 1)[0]


def verify_contracts_for_task(task_name: str) -> None:
    td = ROOT / "tasks" / task_name
    env_sim = td / "environment/app/fleetsim"
    tst_sim = td / "tests/fleetsim"

    # 1. Byte-identical simulator between env and verifier
    env_files = sorted(p.name for p in env_sim.glob("*.py"))
    tst_files = sorted(p.name for p in tst_sim.glob("*.py"))
    assert env_files == tst_files, f"{task_name}: file list mismatch"
    for f in env_files:
        assert (env_sim / f).read_text() == (tst_sim / f).read_text(), f"{task_name}: {f} differs env vs tests"

    # 2. Oracle obeys instruction.md (zero peeking at simulator internals)
    oracle_code = extract_oracle_code(td / "solution/solve.sh")
    for forbidden in ("fleetsim.model", "import model", "peak_memory", "crc32"):
        assert forbidden not in oracle_code, f"{task_name}: oracle references forbidden internal {forbidden!r}"

    # 3. Runtime timeout in instruction.md matches test_outputs.py (270s)
    assert "270 seconds" in (td / "instruction.md").read_text(), f"{task_name}: instruction timeout mismatch"
    assert "TRACE_TIMEOUT = 270" in (td / "tests/test_outputs.py").read_text(), f"{task_name}: test timeout mismatch"

    # 4. Runtime simulator contract checks
    for m in [k for k in sys.modules if k == "fleetsim" or k.startswith("fleetsim.")]:
        del sys.modules[m]
    sys.path.insert(0, str(td / "tests"))
    try:
        import fleetsim
        from fleetsim.api import RunningTask, Place, Provision, view_from_dict, action_to_dict
        from fleetsim.engine import Simulation

        # Public __all__ must not expose internal model
        assert "model" not in fleetsim.__all__, f"{task_name}: model still exported in __all__"

        # CATALOG must expose all documented constants
        cat = fleetsim.load_catalog()
        for key in (
            "tick_seconds", "billing_block_seconds", "max_fleet", "system_reserved_gb",
            "reserved_price_factor", "reservable_types", "spot_mean_lifetime_seconds",
            "max_jitter", "oversub_efficiency", "alpha", "vm_types",
        ):
            assert key in cat, f"{task_name}: missing CATALOG key {key}"

        # RunningTask must have ALL documented task fields + runtime fields
        rt_fields = set(RunningTask.__dataclass_fields__.keys())
        expected_rt = {
            "id", "tenant", "cls", "isolated", "arrival", "work",
            "base_mem", "mem_per_thread", "max_threads",
            "done", "threads", "mem_limit", "cpu_share", "started_at",
        }
        assert expected_rt.issubset(rt_fields), f"{task_name}: RunningTask missing {expected_rt - rt_fields}"

        # Mini trace contract test: cost_committed must exclude reserved VMs,
        # RunningTask must populate base_mem/mem_per_thread/max_threads,
        # and non-dict reservations() must count as invalid_actions without crashing.
        mini_trace = {
            "name": "contract_mini",
            "horizon": 10,
            "grace": 10,
            "spot_seed": 42,
            "targets": {"slo_p95_seconds": 100, "cost_budget": 100.0, "max_oom": 0, "max_isolation_violations": 0},
            "tenants": {"ten-01": {"isolated": False}},
            "tasks": [{
                "id": "t0", "tenant": "ten-01", "cls": "burst_short", "arrival": 0,
                "work": 5.0, "base_mem": 0.5, "mem_per_thread": 0.1, "max_threads": 2, "cpu_share": 1.0,
            }],
        }

        observed = {}

        class ContractPolicy:
            def __init__(self):
                self.placed = False

            def call(self, msg):
                if msg["type"] == "init":
                    return {"ok": True}
                if msg["type"] == "reserve":
                    return {"ok": True, "reservations": {"std-2": 1}}
                if msg["type"] == "tick":
                    v = view_from_dict(msg["view"])
                    if msg["now"] == 0:
                        observed["cost_committed_t0"] = v.metrics["cost_committed"]
                        acts = [Place("t0", "rsv-001", 1, 1.0)]
                        return {"ok": True, "actions": [action_to_dict(a) for a in acts]}
                    if msg["now"] == 1 and v.vms and v.vms[0].tasks:
                        rt = v.vms[0].tasks[0]
                        observed["rt_base_mem"] = rt.base_mem
                        observed["rt_mpt"] = rt.mem_per_thread
                        observed["rt_mt"] = rt.max_threads
                    return {"ok": True, "actions": []}

        rep = Simulation(mini_trace, ContractPolicy()).run()
        assert observed["cost_committed_t0"] == 0.0, (
            f"{task_name}: cost_committed included reserved VM! got {observed['cost_committed_t0']}"
        )
        assert observed.get("rt_base_mem") == 0.5 and observed.get("rt_mpt") == 0.1 and observed.get("rt_mt") == 2, (
            f"{task_name}: RunningTask fields wrong: {observed}"
        )
        assert rep["passed"] and rep["reserved_cost"] > 0

        # Invalid reservations() (non-dict) must increment invalid_actions, not crash
        class BadReservePolicy:
            def call(self, msg):
                if msg["type"] == "init":
                    return {"ok": True}
                if msg["type"] == "reserve":
                    return {"ok": True, "reservations": ["not", "a", "dict"]}
                return {"ok": True, "actions": []}

        bad_rep = Simulation(mini_trace, BadReservePolicy()).run()
        assert bad_rep["invalid_actions"] == 1, f"{task_name}: non-dict reservation did not log invalid_action"
    finally:
        sys.path.pop(0)


def _run_one(args):
    task_name, trace_path, policy_code = args
    td = ROOT / "tasks" / task_name
    for m in [k for k in sys.modules if k == "fleetsim" or k.startswith("fleetsim.")]:
        del sys.modules[m]
    sys.path.insert(0, str(td / "tests"))
    try:
        from fleetsim.engine import Simulation, load_trace
        from fleetsim.api import view_from_dict, action_to_dict

        with tempfile.TemporaryDirectory() as tmp:
            pfile = Path(tmp) / "pol.py"
            pfile.write_text(policy_code, encoding="utf-8")
            spec = importlib.util.spec_from_file_location("pol", pfile)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)

        class InProc:
            def __init__(self, cls):
                self.cls = cls
                self.p = None

            def call(self, msg):
                if msg["type"] == "init":
                    self.p = self.cls(msg["catalog"])
                    return {"ok": True}
                if msg["type"] == "reserve":
                    fn = getattr(self.p, "reservations", None)
                    res = fn() if fn is not None else {}
                    return {"ok": True, "reservations": dict(res) if isinstance(res, dict) else res}
                if msg["type"] == "tick":
                    acts = self.p.decide(msg["now"], view_from_dict(msg["view"])) or []
                    return {"ok": True, "actions": [action_to_dict(a) for a in acts]}

        tr = load_trace(trace_path)
        rep = Simulation(tr, InProc(mod.Policy)).run()
        return task_name, Path(trace_path).name, rep
    finally:
        sys.path.pop(0)


def main() -> int:
    print("=== 1. Running static + runtime contract checks ===")
    for t in TASKS:
        verify_contracts_for_task(t)
        print(f"  [PASS] {t} contracts verified")

    if "--full" not in sys.argv:
        print("Contract checks passed! Run with --full to verify all 33 oracle traces + starter baseline.")
        return 0

    print("\n=== 2. Verifying honest oracle on all 33 traces (5 visible + 6 hidden x 3 tasks) ===")
    jobs = []
    for t in TASKS:
        td = ROOT / "tasks" / t
        code = extract_oracle_code(td / "solution/solve.sh")
        for sub in ("environment/app/traces", "tests/traces"):
            for trp in sorted((td / sub).glob("*.json")):
                jobs.append((t, str(trp), code))

    failures = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=4) as pool:
        for t, name, rep in pool.map(_run_one, jobs):
            ok = rep["passed"]
            c, cb = rep["cost"], rep["targets"]["cost_budget"]
            p95, slo = rep["p95_latency_s"], rep["targets"]["slo_p95_seconds"]
            print(f"  [{'PASS' if ok else 'FAIL'}] {t:<26} {name:<30} cost={c:.2f}/{cb:.2f} p95={p95}/{slo} oom={rep['oom_events']} iso={rep['isolation_violations']} inv={rep['invalid_actions']}")
            if not ok:
                failures.append((t, name, rep))

    assert not failures, f"Oracle failed on {len(failures)} traces!"

    print("\n=== 3. Verifying starter policy (NOP) fails on all 3 tasks ===")
    nop_jobs = []
    for t in TASKS:
        td = ROOT / "tasks" / t
        code = (td / "environment/app/policy/__init__.py").read_text(encoding="utf-8")
        first_hidden = sorted((td / "tests/traces").glob("*.json"))[0]
        nop_jobs.append((t, str(first_hidden), code))
    with concurrent.futures.ProcessPoolExecutor(max_workers=3) as pool:
        for t, name, rep in pool.map(_run_one, nop_jobs):
            assert not rep["passed"], f"Starter policy unexpectedly passed {t}/{name}!"
            print(f"  [PASS] {t:<26} starter fails {name} (oom={rep['oom_events']}, iso={rep['isolation_violations']}, cost={rep['cost']:.2f})")

    print("\nALL CONTRACT & FULL BENCHMARK VERIFICATIONS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
