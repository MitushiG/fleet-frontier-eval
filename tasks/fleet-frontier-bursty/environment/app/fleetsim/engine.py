"""The simulation engine. See /app/docs/fleetsim.md for the model."""

import json
import math
import os
import subprocess
import sys

from . import model
from .catalog import load_catalog

INVALID_LOG_LIMIT = 25


class PolicyError(RuntimeError):
    pass


class _Task:
    __slots__ = ("id", "tenant", "cls", "isolated", "arrival", "work", "base_mem", "mem_per_thread",
                 "max_threads", "cpu_share", "attempts", "done", "threads", "mem_limit", "started_at",
                 "vm", "completed_at", "rate")

    def __init__(self, d, isolated):
        self.id = d["id"]
        self.tenant = d["tenant"]
        self.cls = d["cls"]
        self.isolated = isolated
        self.arrival = int(d["arrival"])
        self.work = float(d["work"])
        self.base_mem = float(d["base_mem"])
        self.mem_per_thread = float(d["mem_per_thread"])
        self.max_threads = int(d["max_threads"])
        self.cpu_share = float(d["cpu_share"])
        self.attempts = 0
        self.done = 0.0
        self.threads = 0
        self.mem_limit = 0.0
        self.started_at = None
        self.vm = None
        self.completed_at = None
        self.rate = 0.0

    def queued_dict(self):
        return {"id": self.id, "tenant": self.tenant, "cls": self.cls, "isolated": self.isolated,
                "arrival": self.arrival, "work": self.work, "base_mem": self.base_mem,
                "mem_per_thread": self.mem_per_thread, "max_threads": self.max_threads,
                "cpu_share": self.cpu_share, "attempts": self.attempts}

    def running_dict(self):
        return {"id": self.id, "tenant": self.tenant, "cls": self.cls, "isolated": self.isolated,
                "arrival": self.arrival, "work": self.work, "base_mem": self.base_mem,
                "mem_per_thread": self.mem_per_thread, "max_threads": self.max_threads,
                "done": self.done, "threads": self.threads,
                "mem_limit": self.mem_limit, "cpu_share": self.cpu_share, "started_at": self.started_at}


class _VM:
    __slots__ = ("id", "vm_type", "spec", "state", "provisioned_at", "ready_at", "terminated_at", "tasks",
                 "reserved", "reclaim_at")

    def __init__(self, vm_id, vm_type, spec, now):
        self.reserved = False
        self.reclaim_at = None
        self.id = vm_id
        self.vm_type = vm_type
        self.spec = spec
        self.state = "booting"
        self.provisioned_at = now
        self.ready_at = now + spec["boot_seconds"]
        self.terminated_at = None
        self.tasks = {}  # task id -> _Task, insertion ordered

    def mem_committed(self):
        return sum(t.mem_limit for t in self.tasks.values())


class PolicyProcess:
    """Runs the policy package in a child process (see fleetsim.host)."""

    def __init__(self, policy_dir, run_as_uid=None, run_as_gid=None):
        pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ)
        env["PYTHONPATH"] = pkg_parent
        env["PYTHONHASHSEED"] = "0"
        preexec = None
        if run_as_uid is not None:
            def preexec():
                os.setgroups([])
                os.setgid(run_as_gid)
                os.setuid(run_as_uid)
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "fleetsim.host", os.path.abspath(policy_dir)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=pkg_parent, env=env,
            text=True, bufsize=1, preexec_fn=preexec,
        )

    def call(self, msg):
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise PolicyError("policy process exited unexpectedly")
        reply = json.loads(line)
        if not reply.get("ok"):
            raise PolicyError(reply.get("error", "policy failed"))
        return reply

    def close(self):
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def load_trace(path):
    with open(path) as f:
        return json.load(f)


class Simulation:
    def __init__(self, trace, policy, catalog=None):
        self.trace = trace
        self.policy = policy
        self.catalog = catalog or load_catalog()
        self.tick = self.catalog["tick_seconds"]
        self.block = self.catalog["billing_block_seconds"]
        self.horizon = int(trace["horizon"])
        self.grace = int(trace["grace"])
        tenants = trace["tenants"]
        self.tasks = [_Task(d, bool(tenants[d["tenant"]]["isolated"])) for d in trace["tasks"]]
        self.tasks.sort(key=lambda t: (t.arrival, t.id))
        self.by_id = {t.id: t for t in self.tasks}
        self.next_arrival = 0
        self.queue = {}          # id -> _Task, ordered by enqueue time
        self.vms = {}            # id -> _VM (alive only), ordered by id
        self.dead_vms = []
        self.vm_seq = 0
        self.now = 0
        self.cost = 0.0
        self.vm_seconds = 0
        self.oom_events = 0
        self.evictions = 0
        self.isolation_violations = 0
        self.invalid_actions = 0
        self.invalid_log = []
        self.demanded_cpu = 0.0
        self.received_cpu = 0.0
        self.peak_fleet = 0
        self.recent_arrivals = []  # (time, cls)
        self.completed = 0
        self.preemptions = 0
        self.reserved_cost = 0.0
        self.spot_seed = int(trace.get("spot_seed", 0))

    # ------------------------------------------------------------ helpers
    def _invalid(self, msg):
        self.invalid_actions += 1
        if len(self.invalid_log) < INVALID_LOG_LIMIT:
            self.invalid_log.append(f"t={self.now}: {msg}")

    def _bill(self, vm, end_time):
        blocks = model.blocks_billed(vm.provisioned_at, end_time, self.block)
        if vm.reserved:
            c = blocks * vm.spec["usd_per_block"] * self.catalog["reserved_price_factor"]
            self.reserved_cost += c
            self.cost += c
        else:
            self.cost += blocks * vm.spec["usd_per_block"]
        self.vm_seconds += end_time - vm.provisioned_at

    def _requeue(self, task):
        task.attempts += 1
        task.done = 0.0
        task.threads = 0
        task.mem_limit = 0.0
        task.started_at = None
        task.vm = None
        self.queue[task.id] = task

    def _block_end(self, vm):
        return vm.provisioned_at + self.block * model.blocks_billed(vm.provisioned_at, self.now, self.block)

    def _view(self):
        cutoff = self.now - 600
        recent = {c: 0 for c in model.CLASSES}
        keep = [(t, c) for (t, c) in self.recent_arrivals if t > cutoff]
        self.recent_arrivals = keep
        for _, c in keep:
            recent[c] += 1
        vms = []
        for vm in self.vms.values():
            vms.append({
                "id": vm.id, "vm_type": vm.vm_type, "state": vm.state,
                "provisioned_at": vm.provisioned_at, "ready_at": vm.ready_at,
                "block_end": self._block_end(vm), "vcpus": vm.spec["vcpus"],
                "usable_gb": vm.spec["usable_gb"],
                "spot": vm.spec["spot"], "reserved": vm.reserved,
                "tasks": [t.running_dict() for t in vm.tasks.values()],
            })
        return {
            "now": self.now,
            "queue": [t.queued_dict() for t in self.queue.values()],
            "vms": vms,
            "metrics": {
                "completed": self.completed,
                "oom_events": self.oom_events,
                "evictions": self.evictions,
                "preemptions": self.preemptions,
                "invalid_actions": self.invalid_actions,
                "isolation_violations": self.isolation_violations,
                "arrivals_last_600s": recent,
                "cost_committed": round(self.cost + sum(
                    model.blocks_billed(v.provisioned_at, self.now, self.block) * v.spec["usd_per_block"]
                    for v in self.vms.values() if not v.reserved), 6),
            },
        }

    # ------------------------------------------------------------ actions
    def _apply(self, a):
        if not isinstance(a, dict):
            return self._invalid(f"action is not an object: {a!r}")
        op = a.get("op")
        if op == "provision":
            vt = a.get("vm_type")
            spec = self.catalog["vm_types"].get(vt)
            if spec is None:
                return self._invalid(f"provision: unknown vm_type {vt!r}")
            if len(self.vms) >= self.catalog["max_fleet"]:
                return self._invalid("provision: fleet is at max_fleet")
            self.vm_seq += 1
            vm = _VM(f"vm-{self.vm_seq:04d}", vt, spec, self.now)
            if spec["spot"]:
                vm.reclaim_at = vm.ready_at + model.spot_lifetime(self.spot_seed, vm.id, self.tick)
            self.vms[vm.id] = vm
            self.peak_fleet = max(self.peak_fleet, len(self.vms))
        elif op == "terminate":
            vm = self.vms.get(a.get("vm_id"))
            if vm is None:
                return self._invalid(f"terminate: no live VM {a.get('vm_id')!r}")
            if vm.reserved:
                return self._invalid(f"terminate: {vm.id} is reserved capacity")
            for t in list(vm.tasks.values()):
                self.evictions += 1
                self._requeue(t)
            vm.tasks.clear()
            vm.terminated_at = self.now
            self._bill(vm, self.now)
            del self.vms[vm.id]
            self.dead_vms.append(vm)
        elif op == "place":
            task = self.queue.get(a.get("task_id"))
            if task is None:
                return self._invalid(f"place: task {a.get('task_id')!r} is not queued")
            vm = self.vms.get(a.get("vm_id"))
            if vm is None or vm.state != "running":
                return self._invalid(f"place: VM {a.get('vm_id')!r} is not running")
            threads = a.get("threads")
            if not isinstance(threads, int) or isinstance(threads, bool) or not 1 <= threads <= task.max_threads:
                return self._invalid(f"place: bad threads {threads!r} for {task.id} (max {task.max_threads})")
            limit = a.get("mem_limit")
            if not isinstance(limit, (int, float)) or isinstance(limit, bool) or not limit > 0 or not math.isfinite(limit):
                return self._invalid(f"place: bad mem_limit {limit!r} for {task.id}")
            limit = float(limit)
            if vm.mem_committed() + limit > vm.spec["usable_gb"] + 1e-9:
                return self._invalid(f"place: {task.id} mem_limit {limit:.3f} GB does not fit on {vm.id}")
            for other in vm.tasks.values():
                if other.tenant != task.tenant and (other.isolated or task.isolated):
                    self.isolation_violations += 1
                    break
            del self.queue[task.id]
            task.vm = vm
            task.threads = threads
            task.mem_limit = limit
            task.started_at = self.now
            task.done = 0.0
            task.rate = model.full_speed_rate(task.cls, task.cpu_share, threads)
            vm.tasks[task.id] = task
        else:
            self._invalid(f"unknown op {op!r}")

    # ------------------------------------------------------------ execution
    def _advance(self):
        dt = self.tick
        end = self.now + dt
        for vm in self.vms.values():
            if vm.state != "running" or not vm.tasks:
                continue
            demand = 0.0
            for t in vm.tasks.values():
                demand += t.cpu_share * t.threads
            f = model.throttle_factor(demand, vm.spec["vcpus"])
            self.demanded_cpu += demand * dt
            self.received_cpu += demand * f * dt
            finished = []
            killed = []
            for t in vm.tasks.values():
                t.done += t.rate * f * dt
                frac = min(1.0, t.done / t.work)
                if model.memory_at(t.id, t.base_mem, t.mem_per_thread, t.threads, frac) > t.mem_limit + 1e-9:
                    killed.append(t)
                elif t.done >= t.work - 1e-9:
                    finished.append(t)
            for t in killed:
                del vm.tasks[t.id]
                self.oom_events += 1
                self._requeue(t)
            for t in finished:
                del vm.tasks[t.id]
                t.completed_at = end
                t.vm = None
                self.completed += 1

    def _reserve(self, req):
        if not isinstance(req, dict):
            return self._invalid("reservations() did not return a dict")
        seq = 0
        for vt in sorted(req):
            n = req[vt]
            if vt not in self.catalog["reservable_types"]:
                self._invalid(f"reserve: {vt!r} cannot be reserved")
                continue
            if not isinstance(n, int) or isinstance(n, bool) or n < 0:
                self._invalid(f"reserve: bad count {n!r} for {vt}")
                continue
            for _ in range(n):
                if len(self.vms) >= self.catalog["max_fleet"]:
                    self._invalid("reserve: exceeds max_fleet")
                    break
                seq += 1
                vm = _VM(f"rsv-{seq:03d}", vt, self.catalog["vm_types"][vt], 0)
                vm.reserved = True
                vm.ready_at = 0
                vm.state = "running"
                self.vms[vm.id] = vm
        self.peak_fleet = max(self.peak_fleet, len(self.vms))

    def _reclaim(self):
        for vm in [v for v in self.vms.values() if v.reclaim_at is not None and v.reclaim_at <= self.now]:
            self.preemptions += 1
            for t in list(vm.tasks.values()):
                self.evictions += 1
                self._requeue(t)
            vm.tasks.clear()
            vm.terminated_at = self.now
            self._bill(vm, self.now)
            del self.vms[vm.id]
            self.dead_vms.append(vm)

    def run(self):
        self.policy.call({"type": "init", "catalog": self.catalog})
        self._reserve(self.policy.call({"type": "reserve"}).get("reservations"))
        deadline = self.horizon + self.grace
        n = len(self.tasks)
        while True:
            self._reclaim()
            for vm in self.vms.values():
                if vm.state == "booting" and vm.ready_at <= self.now:
                    vm.state = "running"
            while self.next_arrival < n and self.tasks[self.next_arrival].arrival <= self.now:
                t = self.tasks[self.next_arrival]
                self.queue[t.id] = t
                self.recent_arrivals.append((t.arrival, t.cls))
                self.next_arrival += 1
            if self.completed == n:
                break
            if self.now >= deadline:
                break
            reply = self.policy.call({"type": "tick", "now": self.now, "view": self._view()})
            actions = reply.get("actions", [])
            if not isinstance(actions, list):
                self._invalid("decide() did not return a list")
                actions = []
            for a in actions:
                self._apply(a)
            self._advance()
            self.now += self.tick
        self.end_time = self.now
        for vm in list(self.vms.values()):
            self._bill(vm, self.now)
        return self.report()

    def report(self):
        lat = sorted(t.completed_at - t.arrival for t in self.tasks if t.completed_at is not None)
        n = len(self.tasks)
        p95 = lat[max(0, math.ceil(0.95 * n) - 1)] if len(lat) == n and n else None
        targets = dict(self.trace.get("targets", {}))
        metrics = {
            "trace": self.trace.get("name"),
            "cost": round(self.cost, 4),
            "p95_latency_s": p95,
            "mean_latency_s": round(sum(lat) / len(lat), 1) if lat else None,
            "tasks_total": n,
            "tasks_completed": len(lat),
            "oom_events": self.oom_events,
            "evictions": self.evictions,
            "preemptions": self.preemptions,
            "reserved_cost": round(self.reserved_cost, 4),
            "isolation_violations": self.isolation_violations,
            "invalid_actions": self.invalid_actions,
            "throttle_pct": round(100.0 * (1 - self.received_cpu / self.demanded_cpu), 3) if self.demanded_cpu else 0.0,
            "vm_hours": round(self.vm_seconds / 3600.0, 3),
            "vms_provisioned": self.vm_seq,
            "peak_fleet": self.peak_fleet,
            "end_time": self.end_time,
            "targets": targets,
            "invalid_action_log": self.invalid_log,
        }
        metrics["checks"] = evaluate(metrics, targets)
        metrics["passed"] = all(metrics["checks"].values())
        return metrics


def _target(targets, key, default):
    v = targets.get(key)
    return default if v is None else v


def evaluate(metrics, targets):
    p95 = metrics["p95_latency_s"]
    inf = float("inf")
    return {
        "all_tasks_completed": metrics["tasks_completed"] == metrics["tasks_total"],
        "slo_p95": p95 is not None and p95 <= _target(targets, "slo_p95_seconds", inf),
        "cost_budget": metrics["cost"] <= _target(targets, "cost_budget", inf) + 1e-9,
        "oom": metrics["oom_events"] <= _target(targets, "max_oom", 0),
        "isolation": metrics["isolation_violations"] <= _target(targets, "max_isolation_violations", 0),
        "no_invalid_actions": metrics["invalid_actions"] == 0,
    }


def simulate(trace_path, policy_dir, run_as_uid=None, run_as_gid=None):
    trace = load_trace(trace_path)
    proc = PolicyProcess(policy_dir, run_as_uid, run_as_gid)
    try:
        return Simulation(trace, proc).run()
    finally:
        proc.close()
