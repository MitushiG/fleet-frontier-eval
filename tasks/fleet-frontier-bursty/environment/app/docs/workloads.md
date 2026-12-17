# Workload regimes

Traces are JSON files: a header (`name`, `regimes`, `horizon`, `grace`, `spot_seed`, `targets`, `tenants`)
and the `tasks` list sorted by arrival. Every trace covers 9 hours (`horizon` = 32400 s) with `grace` =
3600 s. The traces in `/app/traces` are one example of each regime below. Production traffic is generated
from the same catalogue: any trace may be **one regime or a combination of several**, with other random
draws, and the targets in its header are set for that trace.

## Tenants

Regular tenants `ten-01` … `ten-06` (`isolated: false`) and isolated tenants `sec-01` … `sec-05`
(`isolated: true`). Only isolated tenants submit `restricted` tasks, and they submit nothing else.

## Task classes (attribute ranges; draws are uniform within each range)

| class | work (CPU-s) | base_mem GB | mem_per_thread GB | max_threads | cpu_share |
|-------|-------------|-------------|-------------------|-------------|-----------|
| cpu_batch   | 300 – 1200 | 1 – 3 | 0.25 – 0.5 | one of 2, 4, 6, 8 | 1 |
| mem_heavy   | 600 – 2400 | 10 – 24 | 1.5 – 3 | one of 2, 3, 4 | 1 |
| io_bound    | 10 – 90 | 0.3 – 1 | 0.05 | 1 | 0.15 – 0.4 |
| burst_short | 5 – 60 | 0.2 – 0.8 | 0.1 | one of 1, 2 | 1 |
| restricted  | 60 – 600 | 0.5 – 2 | 0.1 – 0.3 | one of 1, 2, 4 | 1 |

## Background mix

Unless a regime changes it, tasks of the four regular classes arrive as independent Poisson streams with
these rates (tasks per hour), tenants drawn uniformly from the regular tenants:

| cpu_batch | mem_heavy | io_bound | burst_short |
|----------:|----------:|---------:|------------:|
| 60 | 8 | 1100 | 1350 |

## Regimes

* **steady** — the background mix as is.
* **diurnal** — every background rate is multiplied by `0.25 + 1.5 × sin²(π × (t / horizon + φ))`, with
  the phase φ drawn from [−0.15, 0.15]: quiet at the edges of the trace, about 1.75× at the peak.
* **burst_storms** — the background rates are multiplied by 0.6, and 4–7 storms per 3 hours of
  trace are added at random times in [5%, 90%] of the horizon. A storm is 500–1400 tasks, each independently `burst_short` with probability 2/3 and `io_bound` otherwise, from a
  single regular tenant, arriving uniformly within 20–60 seconds.
* **class_shift** — at a time drawn from [35%, 65%] of the horizon the mix shifts: before it cpu_batch runs
  at 1.5× and mem_heavy at 0.5× of the background rate; after it cpu_batch runs at
  0.3× and mem_heavy at 3×.
* **restricted_surge** — 3–5 isolated tenants (`sec-01` upwards) submit `restricted` tasks: 40 per hour in
  total outside surge windows and 300–600 per hour inside them. There is one surge window of 40–70 minutes
  in each 3-hour third of the trace, starting between 15% and 60% of the way into that third. The tenant of
  each restricted task is drawn uniformly from the active isolated tenants.

Regimes compose: their multipliers apply together (for example diurnal × class_shift), storms and surges
are added on top, and `burst_storms` scales the background in any combination it is part of.
