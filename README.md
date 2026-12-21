# Fleet Frontier Eval: Long-Horizon Cloud Fleet Scheduling RL Benchmark

A 3-task, Harbor-compatible evaluation benchmark testing whether frontier coding agents can discover and implement **near-optimal policies for coupled, multi-objective infrastructure optimization** under hard safety constraints without step-level validators, and generalize across unseen combined traffic regimes.

- **Interactive Report & Trade-Off Explorer:** https://mitushig.github.io/fleet-frontier-eval/
- **Author:** [Mitushi Goyal](https://github.com/MitushiG)

---

## Key Results (v1.1 Verified)

| Metric | Value | Notes |
|---|---|---|
| Frontier model evaluated | `claude-sonnet-5-5` (Claude Code) | 9 fresh trials total (3 trials x 3 tasks, 54 hidden workloads) |
| Overall pass@1 | **0.00 (0 / 9)** | 14 / 54 held-out workloads passed (down from 1/9 in v1.0); 3/9 (33.3%) under generous timeout stress test |
| Honest No-Peek Oracle | **1.00 (3 / 3)** | Passes 6/6 held-out workloads on every task using worst-case `1.06x` padding (tuned on separate split) |
| NOP Baseline | **0.00 (0 / 3)** | Confirms verifier never passes an unedited policy |
| `harbor check` | **11 / 11** | All 11 quality checks satisfied across the benchmark |
| Safety / Contract Checks | **0 violations** | 0 OOM kills, 0 tenant-isolation breaches, and 0 invalid actions across all 8 trials that replaced the starter policy (48/48 hidden workloads); 1 trial (`eKtR6b9`) timed out at 2h before overwriting `/app/policy` |

### Per-Trial Breakdown (v1.1, `claude-sonnet-5-5`)

| Task | Trial ID | Trial Result | Workloads Passed | Outcome |
|---|---|---|---:|---|
| `fleet-autoscaler-frontier` | `eKtR6b9` | FAIL (0) | 0 / 6 | Timed out at 2h before overwriting starter policy |
| `fleet-autoscaler-frontier` | `QpCEpiv` | FAIL (0) | 4 / 6 | 0 OOM/iso/inv; beat all p95 SLOs; missed `h5` (+6.7%) & `h6` (+3.4%) cost |
| `fleet-autoscaler-frontier` | `GAiw2PW` | FAIL (0) | 2 / 6 | 0 OOM/iso/inv; beat all p95 SLOs; missed `h3`–`h6` (+4.2%–8.4%) cost |
| `fleet-frontier-memheavy` | `vBBGqaL` | FAIL (0) | 5 / 6 | Finished cleanly in 75m; 0 OOM/iso/inv; missed only `h4` (+4.6%) cost |
| `fleet-frontier-memheavy` | `b4LVsTK` | FAIL (0) | 0 / 6 | 0 OOM/iso/inv; reserved `$0`; missed all 6 (+18.8%–33.0%) cost |
| `fleet-frontier-memheavy` | `gHboHPX` | FAIL (0) | 1 / 6 | 0 OOM/iso/inv; beat all p95 SLOs; missed 5/6 (+2.3%–8.1%) cost |
| `fleet-frontier-bursty` | `KPfjqJH` | FAIL (0) | 0 / 6 | 0 OOM/iso/inv; beat all p95 SLOs; missed all 6 (+16.3%–72.1%) cost |
| `fleet-frontier-bursty` | `iPvcbs4` | FAIL (0) | 0 / 6 | 0 OOM/iso/inv; avoided spot (`0` preempts); missed all 6 (+5.7%–49.3%) cost |
| `fleet-frontier-bursty` | `YE8NjLa` | FAIL (0) | 2 / 6 | 0 OOM/iso/inv; beat all p95 SLOs; missed `h1` (+0.1%) & `h3`–`h5` (+3.7%–5.0%) cost |

---

## Problem Structure

Each task models a simulated **9-hour cloud day (32,400 s + 1–2 h grace period, 1-second ticks, up to 300 concurrent VMs)** across six coupled levers:
1. **Reserved VMs (`reservations()`):** Upfront discount (0.55x–0.65x), zero boot wait, locked for 9+ hours.
2. **Pre-emptible Spot VMs:** ~0.5x price, randomly reclaimed mid-job (15 / 40 / 90 min mean lifetime).
3. **On-Demand VMs & Billing Blocks:** 90–360 s boot delay, billed in 10-minute (600 s) blocks.
4. **Threading & CPU Contention:** Diminishing speedup vs. core oversubscription penalty (-10% throughput).
5. **Memory Ramp & Zero OOM:** 70% -> 100% RAM ramp + 0–6% peak jitter; any OOM kill fails the trace.
6. **Five Job Classes & Tenant Isolation:** Isolated security tenants (`sec-01..05`) cannot share VMs with other tenants.

### Three Cloud Economies (`tasks/`)
- **`tasks/fleet-autoscaler-frontier`**: Balanced traffic mix (`std-*` reservable at 0.55x, 40 min spot mean life, 90–200 s boots).
- **`tasks/fleet-frontier-memheavy`**: Memory-heavy workload (`std-*` & `mem-*` reservable at 0.60x, adds `mem-32`, 90 min spot mean life, 2 h grace).
- **`tasks/fleet-frontier-bursty`**: Short burst-heavy workload (`std-*` reservable at 0.65x, 15 min spot mean life, slower 100–360 s boots).

Each task exposes **5 visible single-regime traces** (`steady_mixed`, `diurnal`, `burst_storms`, `class_shift`, `restricted_surge`) and grades the agent's fixed `/app/policy` inside an isolated verifier on **6 held-out combined-regime traces (`h1`–`h6`)** stacking 2–4 regimes simultaneously.

---

## Running & Verifying

```bash
# Run static + runtime doc-vs-code contract tests (and full 33-trace oracle verification)
python3 verify_all.py --skip-oracles
python3 verify_all.py --full

# Verify solvability (oracle = 1) and baseline rejection (nop = 0) with Harbor
harbor run -p tasks/fleet-autoscaler-frontier -a oracle
harbor run -p tasks/fleet-autoscaler-frontier -a nop

# Evaluate a coding agent (requires your own API key)
harbor run -p tasks/fleet-autoscaler-frontier -a claude-code -m claude-sonnet-5-5 -k 3
```

---

## v1.1 Spec-vs-Simulator Audit Fixes
Following a line-by-line audit comparing `instruction.md` and `docs/fleetsim.md` against `fleetsim/` (see [v1.1_diff_snippets.md](v1.1_diff_snippets.md)):
1. **Zero-peek oracle & public constants:** Removed `fleetsim.model` from `fleetsim.__all__` and removed `model.peak_memory(t.id)` from all 3 oracle policies (`solution/solve.sh`). Oracles now use honest worst-case `1 + CATALOG["max_jitter"]` (1.06x) padding and public `CATALOG["alpha"]` speedup constants, with all 33 trace targets recalibrated to 1.02x cost / 1.05x p95 of the honest oracle.
2. **`cost_committed` bug fix:** Excluded reserved VMs from `view.metrics["cost_committed"]` in `engine.py` (`if not v.reserved`) to match `docs/fleetsim.md` §6.
3. **`RunningTask` contract fix:** Added missing `base_mem`, `mem_per_thread`, and `max_threads` fields to `RunningTask` (`api.py` / `engine.py`) to match `docs/fleetsim.md` §3 & §6.
4. **Catalog, timeout, and reservation error handling:** Added `spot_mean_lifetime_seconds`, `max_jitter`, `oversub_efficiency`, and `alpha` to `CATALOG`; aligned `instruction.md` trace timeout (`270 s`) with `tests/test_outputs.py`; fixed `host.py` so non-dict `reservations()` returns log `invalid_actions` instead of crashing.
5. **Automated contract test (`verify_all.py`):** Mechanically enforces all invariants above across all 3 tasks.
