# fleetsim — the simulated fleet and the policy interface

`fleetsim` (in `/app/fleetsim`) is the batch-fleet simulator the platform team uses to evaluate scheduling
and autoscaling policies before they go anywhere near production. It is deterministic: the same policy on
the same trace always produces the same report. This page describes what the simulator models; the
simulator itself is the authority on the details.

```
cd /app
python -m fleetsim run --policy /app/policy --trace /app/traces/steady_mixed.json      # full JSON report
python -m fleetsim run --policy /app/policy --trace-dir /app/traces --summary           # one line per trace
```

The exit status is 0 only if every trace passed all of its targets. A full-size trace takes on the order
of a minute to simulate.

## 1. Time

The simulation advances in ticks of `tick_seconds` = 1 s, starting at `now = 0`. At every tick, in this order:

1. Spot VMs the provider reclaims at this time disappear (§2).
2. VMs that have finished booting become `running`.
3. Tasks whose `arrival <= now` join the queue.
4. If every task of the trace has completed, or `now >= horizon + grace`, the run ends (§7).
5. The policy's `decide(now, view)` is called and the actions it returns are applied in order (§6).
6. Every running task executes for one tick (§3, §4).

## 2. Machines and billing

`fleetsim.CATALOG` (also passed to `Policy.__init__`) holds the constants (`tick_seconds`, `billing_block_seconds`, `max_fleet`, `system_reserved_gb`, `reserved_price_factor`, `reservable_types`, `spot_mean_lifetime_seconds`, `max_jitter`, `oversub_efficiency`, `alpha`) and the VM types:

| type   | vCPUs | RAM GB | USD / hour | boot (s) | notes |
|--------|------:|-------:|-----------:|---------:|-------|
| std-2  | 2 | 8 | 0.130 | 90 | reservable |
| std-4  | 4 | 16 | 0.220 | 100 | reservable |
| std-8  | 8 | 32 | 0.360 | 120 | reservable |
| std-16 | 16 | 64 | 0.780 | 150 | reservable |
| std-32 | 32 | 128 | 1.760 | 180 | reservable |
| mem-4  | 4 | 32 | 0.300 | 150 | reservable |
| mem-8  | 8 | 64 | 0.520 | 170 | reservable |
| mem-16 | 16 | 128 | 1.000 | 200 | reservable |
| mem-32 | 32 | 256 | 2.150 | 240 | reservable |
| spot-4 | 4 | 16 | 0.110 | 100 | pre-emptible |
| spot-8 | 8 | 32 | 0.190 | 120 | pre-emptible |

* Every VM keeps 0.5 GB for its node agent; placements can use `usable_gb` = RAM − 0.5.
* At most `max_fleet` = 300 VMs may be alive (booting or running) at once, reserved VMs included.
* **On-demand billing** is per started block of `billing_block_seconds` = 600 s, counted from the moment
  the VM is provisioned (boot time is billed). A VM alive from `t0` until `T` costs
  `max(1, ceil((T − t0) / 600))` blocks of `usd_per_hour / 6`. Each VM in the view carries `block_end`, the
  end of the block it is currently in: terminating at any time up to and including `block_end` costs no
  more than terminating right now.
* `Terminate` on a VM that still runs tasks evicts them: they return to the queue and lose all progress.
* **Spot VMs** (`spot-*`) are billed like on-demand VMs but the provider can reclaim one at any moment
  after it has booted. Reclaims are random and independent per VM, with no warning; on average a spot VM
  lasts about an hour and a half after it becomes ready, and how long it has already lived does not change its
  odds. A reclaimed VM is billed up to the reclaim time, and its tasks are evicted (back to the queue,
  progress lost). Reclaims are deterministic for a given trace and provisioning order, so runs are
  reproducible, but a policy cannot predict them.
* **Reserved capacity**: before the first tick the simulator calls the policy's optional
  `reservations()` method, which returns `{vm_type: count}` for reservable (`std-*` and `mem-*`) types. Reserved VMs
  (ids `rsv-001`, …) are running from `t = 0`, cannot be terminated, and are billed at
  `reserved_price_factor` = 0.6 of the on-demand price for the whole run (in started blocks from 0 to the
  end of the run), whether they are used or not. Without `reservations()` nothing is reserved.

## 3. Tasks and execution

Every task in a trace has:

| field | meaning |
|-------|---------|
| `id`, `tenant`, `cls` | identity, owning tenant, workload class |
| `arrival` | integer seconds |
| `work` | CPU-seconds of work when run on one thread |
| `base_mem`, `mem_per_thread` | nominal memory in GB: `base_mem + mem_per_thread × threads` |
| `max_threads` | the most threads the task can use |
| `cpu_share` | vCPUs each running thread asks for (1.0 for compute classes, well below 1 for io_bound) |
| `isolated` (view only) | true when the tenant is flagged isolated |

The policy chooses the number of threads when it places a task (1 to `max_threads`).

* **Threads** speed a task up with diminishing returns: two threads are less than twice as fast as one,
  and each extra thread adds less. How quickly the returns diminish depends on the class (burst_short
  gains least from a second thread, cpu_batch and restricted the most). Every thread asks for `cpu_share`
  vCPUs for as long as the task runs, so threads cost capacity.
* io_bound tasks spend most of their time waiting on I/O: they use only a fraction of a vCPU and their run
  time is several times their `work`.
* **Contention**: as long as the tasks on a VM ask for no more vCPUs than it has, each runs at full
  speed. When they ask for more, every task on the VM slows down, and an oversubscribed VM also loses
  some of its total throughput to context switching. The report's `throttle_pct` is the share of
  demanded CPU that was not delivered.
* A task completes at the end of the tick in which its work is done. **Latency** = completion time −
  arrival time, including any time spent queued, re-queued or re-run.

## 4. Memory, limits and OOM

* `Place` sets a **memory limit** (`mem_limit`, GB) for the task. The limits of the tasks on a VM may add up
  to at most its `usable_gb`; a `Place` that would break this is rejected as invalid.
* A task's memory use grows as it makes progress and reaches its peak part-way through its work. The
  peak is up to `max_jitter` (0.06, i.e. 6%, exposed in `CATALOG["max_jitter"]`) above the nominal figure
  for the chosen thread count; the exact fraction within `[0, max_jitter]` varies from task to task and is
  hidden from the policy.
* If a task's memory use exceeds its limit it is **OOM-killed**: one OOM event, all progress lost, and the
  task returns to the queue (`attempts` increases; its latency clock keeps running).

## 5. Tenants and isolation

The trace header lists every tenant and whether it is `isolated`. All tasks of isolated tenants have class
`restricted`. **A VM hosting a task of an isolated tenant must host only that tenant's tasks for as long as
that task is on it.** A `Place` that puts a task on a VM currently running a task of a different tenant,
when either tenant is isolated, is carried out but counts as an **isolation violation**. A VM that has
drained may be reused for anything.

## 6. The policy interface

A policy is a Python package directory (e.g. `/app/policy`) whose `__init__.py` defines

```python
class Policy:
    def __init__(self, catalog: dict): ...
    def reservations(self) -> dict: ...          # optional, called once before the first tick
    def decide(self, now: int, view: fleetsim.View) -> list: ...
```

* The package is loaded in **its own process** (`python -m fleetsim.host`), one fresh process per trace
  run; the object persists for the whole run, so it may keep state between ticks. It may import the
  standard library, numpy and `fleetsim`. Anything it prints goes to stderr.
* `decide` is called once per tick and receives only the present: the queue, the fleet and a few metrics.
  It never sees future arrivals, the trace header or the targets.
* `view.now`; `view.queue`: list of `QueuedTask` (the fields of §3 plus `attempts`), in queue order;
  `view.vms`: list of `VMView` with `id`, `vm_type`, `state` ("booting"/"running"), `provisioned_at`,
  `ready_at`, `block_end`, `vcpus`, `usable_gb`, `spot`, `reserved`, `tasks` (list of `RunningTask`: the
  task fields plus `done` = work completed, `threads`, `mem_limit`, `started_at`) and the helpers
  `mem_committed`, `cpu_committed`; `view.metrics`: `completed`, `oom_events`, `evictions`, `preemptions`,
  `invalid_actions`, `isolation_violations`, `arrivals_last_600s` (count per class), `cost_committed`
  (on-demand and spot cost so far if every non-reserved VM were terminated now).
* Actions (from `fleetsim`; plain dicts with an `op` key are accepted too):
  * `Provision(vm_type)` — rejected if the type is unknown or the fleet is at `max_fleet`. The new VM's id
    appears in the next tick's view (`vm-0001`, `vm-0002`, … in provisioning order).
  * `Terminate(vm_id)` — rejected if the VM is not alive or is reserved.
  * `Place(task_id, vm_id, threads, mem_limit)` — rejected if the task is not queued, the VM is not
    `running`, `threads` is not an int in `[1, max_threads]`, `mem_limit` is not a positive number, or the
    limits on the VM would exceed its usable GB.
* Rejected actions (and invalid reservation requests) have no effect and count as `invalid_actions`; the
  first few are listed in the report's `invalid_action_log`. An exception in the policy aborts the run.

## 7. End of run and the report

The run ends when every task has completed or at `horizon + grace`, whichever comes first. VMs still
alive at the end are billed up to the end time. The JSON report contains `cost` (everything, reserved
capacity included), `reserved_cost`, `p95_latency_s` (nearest-rank 95th percentile of latency over all
tasks of the trace; `null` unless every task completed), `mean_latency_s`, `tasks_total`,
`tasks_completed`, `oom_events`, `evictions`, `preemptions`, `isolation_violations`, `invalid_actions`,
`throttle_pct`, `vm_hours`, `vms_provisioned`, `peak_fleet`, `end_time`, the trace's `targets`, `checks`
and `passed`.

## 8. Targets

Each trace header carries its own targets:

```json
"targets": {"slo_p95_seconds": 520, "cost_budget": 61.37, "max_oom": 0, "max_isolation_violations": 0}
```

A trace is **passed** when all of these hold: every task completed by `horizon + grace`;
`p95_latency_s ≤ slo_p95_seconds`; `cost ≤ cost_budget`; no OOM events; no isolation violations; and no
invalid actions. Budgets and SLOs are set close to what a well-engineered policy achieves on that trace.
