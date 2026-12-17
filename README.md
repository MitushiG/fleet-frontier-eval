# Fleet Frontier Eval — Long-Horizon Cloud Fleet Scheduling RL Benchmark

A 3-task, Harbor-compatible evaluation benchmark testing whether frontier coding agents can discover and implement **near-optimal policies for coupled, multi-objective infrastructure optimization** under hard safety constraints — without step-level validators — and generalize across unseen combined traffic regimes.

- **Interactive Report & Trade-Off Explorer:** https://mitushig.github.io/fleet-frontier-eval/
- **Author:** [Mitushi Goyal](https://github.com/MitushiG)

---

## Key Results

| Metric | Value | Notes |
|---|---|---|
| Frontier model evaluated | `claude-sonnet-5-5` (Claude Code) | 9 trials total (3 trials × 3 tasks) |
| Overall pass@1 | **0.11 (1 / 9)** | 19 / 54 held-out workloads passed; 1 / 9 trials passed all 6/6 |
| Deterministic Oracle | **1.00 (3 / 3)** | Passes 6/6 held-out workloads on every task (tuned on separate split) |
| NOP Baseline | **0.00 (0 / 3)** | Confirms verifier never passes an unedited policy |
| `harbor check` | **11 / 11** | Passed on every retained task |
| Safety / Infra Violations | **0** | 0 OOM kills, 0 tenant-isolation breaches, 0 invalid actions, 0 verifier timeouts across all 54 evaluations |

---

## Problem Structure

Each task models a simulated **9-hour cloud day (32,400 s + grace period, 1-second ticks, up to 300 concurrent VMs)** across six coupled levers:
1. **Reserved VMs (`reservations()`):** Upfront discount (0.55×–0.65×), zero boot wait, locked for 9+ hours.
2. **Pre-emptible Spot VMs:** ~0.5× price, randomly reclaimed mid-job (15 / 40 / 90 min mean lifetime).
3. **On-Demand VMs & Billing Blocks:** 90–360 s boot delay, billed in 10-minute (600 s) blocks.
4. **Threading & CPU Contention:** Diminishing speedup vs. core oversubscription penalty (−10% throughput).
5. **Memory Ramp & Zero OOM:** 70% → 100% RAM ramp + 0–6% peak jitter; any OOM kill fails the trace.
6. **Five Job Classes & Tenant Isolation:** Isolated security tenants (`sec-01..05`) cannot share VMs with other tenants.

### Three Cloud Economies (`tasks/`)
- **`tasks/fleet-autoscaler-frontier`** — Balanced traffic mix (`std-*` machines, 40 min spot mean life).
- **`tasks/fleet-frontier-memheavy`** — Memory-heavy workload (`std-*` + `mem-*` machines, 15 min spot mean life).
- **`tasks/fleet-frontier-bursty`** — Short burst-heavy workload (fast-changing load, 90 min spot mean life).

Each task exposes **5 visible single-regime traces** (`steady_mixed`, `diurnal`, `burst_storms`, `class_shift`, `restricted_surge`) and grades the agent's fixed `/app/policy` inside an isolated verifier on **6 held-out combined-regime traces (`h1`–`h6`)** stacking 2–4 regimes simultaneously.

---

## Running & Verifying

```bash
# Run static + runtime doc-vs-code contract tests (and full 33-trace oracle verification)
python3 verify_all.py
python3 verify_all.py --full

# Verify solvability (oracle = 1) and baseline rejection (nop = 0) with Harbor
harbor run -p tasks/fleet-autoscaler-frontier -a oracle
harbor run -p tasks/fleet-autoscaler-frontier -a nop

# Evaluate a coding agent (requires your own API key)
harbor run -p tasks/fleet-autoscaler-frontier -a claude-code -m claude-sonnet-5-5 -k 3
```

---

## v1.1 Spec-vs-Simulator Audit Fixes
Following an audit comparing `instruction.md` and `docs/fleetsim.md` line-by-line against `fleetsim/`:
1. **Zero-peek oracle & public constants:** Removed `fleetsim.model` from `fleetsim.__all__` and removed `model.peak_memory(t.id)` from all 3 oracle policies (`solution/solve.sh`). Oracles now use honest worst-case `1 + CATALOG["max_jitter"]` (1.06×) padding and public `CATALOG["alpha"]` speedup constants, with trace targets recalibrated to 1.02× cost / 1.05× p95 of the honest oracle. *(Note: the historical Sonnet 5.5 evaluation trajectories in the interactive report were collected on v1.0 prior to these contract fixes.)*
2. **`cost_committed` bug fix:** Excluded reserved VMs from `view.metrics["cost_committed"]` in `engine.py` to match `docs/fleetsim.md` §6.
3. **`RunningTask` contract fix:** Added missing `base_mem`, `mem_per_thread`, and `max_threads` fields to `RunningTask` (`api.py` / `engine.py`) to match `docs/fleetsim.md` §3 & §6.
4. **Catalog, timeout, and reservation error handling:** Added `spot_mean_lifetime_seconds`, `max_jitter`, `oversub_efficiency`, and `alpha` to `CATALOG`; aligned `instruction.md` trace timeout (`270 s`) with `tests/test_outputs.py`; fixed `host.py` so non-dict `reservations()` returns log `invalid_actions` instead of crashing.
5. **Automated contract test (`verify_all.py`):** Mechanically enforces all 4 invariants above across all 3 tasks.
