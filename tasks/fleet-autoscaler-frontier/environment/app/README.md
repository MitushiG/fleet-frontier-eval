# fleet-ops: batch fleet scheduling

* `fleetsim/` — the fleet simulator (see `docs/fleetsim.md`).
* `policy/` — the scheduling and autoscaling policy under development.
* `traces/` — sample workload traces, one per regime (see `docs/workloads.md`).

Run a policy over the sample traces:

    python -m fleetsim run --policy /app/policy --trace-dir /app/traces --summary
