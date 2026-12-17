"""Command line entry point.

    python -m fleetsim run --policy /app/policy --trace /app/traces/steady_mixed.json
    python -m fleetsim run --policy /app/policy --trace-dir /app/traces
"""

import argparse
import json
import os
import pwd
import sys

from .engine import PolicyError, simulate


def _summary(r):
    c = r["checks"]
    bad = [k for k, ok in c.items() if not ok]
    t = r["targets"]
    return (f"{r['trace']:<28} {'PASS' if r['passed'] else 'FAIL'}  cost ${r['cost']:.2f}/{t.get('cost_budget')}  "
            f"p95 {r['p95_latency_s']}s/{t.get('slo_p95_seconds')}s  done {r['tasks_completed']}/{r['tasks_total']}  "
            f"oom {r['oom_events']}  iso {r['isolation_violations']}  invalid {r['invalid_actions']}"
            + (f"  failed: {','.join(bad)}" if bad else ""))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fleetsim")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run a policy on one trace or a directory of traces")
    run.add_argument("--policy", required=True, help="policy package directory (defines Policy)")
    g = run.add_mutually_exclusive_group(required=True)
    g.add_argument("--trace", help="trace JSON file")
    g.add_argument("--trace-dir", help="run every *.json trace in this directory")
    run.add_argument("--summary", action="store_true", help="one line per trace instead of full JSON")
    run.add_argument("--policy-user", help="run the policy process as this OS user (requires root)")
    args = ap.parse_args(argv)

    uid = gid = None
    if args.policy_user:
        pw = pwd.getpwnam(args.policy_user)
        uid, gid = pw.pw_uid, pw.pw_gid

    if args.trace:
        paths = [args.trace]
    else:
        paths = sorted(os.path.join(args.trace_dir, p) for p in os.listdir(args.trace_dir) if p.endswith(".json"))
    results = []
    ok = True
    for p in paths:
        try:
            r = simulate(p, args.policy, uid, gid)
        except PolicyError as e:
            print(f"{os.path.basename(p)}: policy error\n{e}", file=sys.stderr)
            return 2
        results.append(r)
        ok = ok and r["passed"]
        if args.summary:
            print(_summary(r), flush=True)
    if not args.summary:
        print(json.dumps(results[0] if len(results) == 1 else results, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
