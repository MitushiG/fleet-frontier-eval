#!/bin/bash
set -euo pipefail

cat > /app/policy/__init__.py <<'EOF_POLICY'
"""Cost-aware scheduling and autoscaling policy for the fleetsim fleet."""

import math

from fleetsim import Place, Provision, Terminate

PARAMS = {
    # target run time (s) when choosing threads for cpu-style work
    "target_runtime": {"cpu_batch": 450.0, "restricted": 450.0, "mem_heavy": 800.0},
    # short tasks only occupy a slot for part of the planning window
    "recycle_window": 240.0,
    # capacity on running VMs that frees up within this many seconds counts as available
    "soon_window": 150.0,
    # keep at least this many idle general-purpose vCPUs when scaling down
    "spare_vcpus": 4,
    # reserved std VMs committed at t=0
    "reserve": {"std-8": 16},
    # classes allowed on spot capacity, and the longest expected run time sent there
    "spot_classes": ["burst_short", "io_bound", "cpu_batch", "mem_heavy"],
    "spot_max_runtime": 1500.0,
    # placement bonus for putting spot-eligible work on spot VMs (keeps on-demand VMs drainable)
    "prefer_spot": 0.0,
    "spot_type": "spot-8",
    "general_type": "std-8",
    "mem_type": "mem-8",
    # larger fallbacks used when a single task does not fit the preferred type
    "mem_fallback": ["mem-16", "mem-32"],
    "gen_fallback": ["std-16", "std-32"],
    "restricted_types": ["std-2", "std-4", "std-8"],
    # memory limit headroom over the exact model peak (GB)
    "mem_pad": 1e-4,
}

# tuned on combined-regime training traces
PARAMS.update({
    "reserve": {
        "mem-16": 8,
        "std-8": 8
    },
    "spot_classes": [
        "burst_short",
        "io_bound",
        "cpu_batch"
    ],
    "spot_max_runtime": 1500.0,
    "mem_type": "mem-4",
    "tr": [
        900,
        1800
    ],
    "soon_window": 300.0,
    "recycle_window": 480.0
})

EPS = 1e-6


class Policy:
    params = PARAMS

    def __init__(self, catalog):
        self.cat = catalog
        self.alpha = catalog["alpha"]
        self.max_jitter = catalog["max_jitter"]
        self.types = catalog["vm_types"]
        self.max_fleet = catalog["max_fleet"]
        self.owner = {}          # vm id -> isolated tenant it is reserved for
        self.pending = []        # pool keys of provisions whose ids we have not seen yet
        self.pool_of_vm = {}     # vm id -> "gen" | "spot" | "mem" | ("iso", tenant)
        self.known = set()
        self.tcache = {}

    def reservations(self):
        return {k: v for k, v in self.params["reserve"].items() if v}

    # ------------------------------------------------------------ task model
    def full_speed_rate(self, cls, cpu_share, threads):
        a = self.alpha[cls]
        return cpu_share * (threads / (1.0 + a * (threads - 1)))

    def plan(self, t):
        c = self.tcache.get(t.id)
        if c is not None:
            return c
        p = self.params
        if t.cls in ("io_bound", "burst_short"):
            k = 1
        else:
            target = (p["tr"][1] if t.cls == "mem_heavy" else p["tr"][0]) if p.get("tr") else p["target_runtime"][t.cls]
            k = t.max_threads
            for kk in range(1, t.max_threads + 1):
                if t.work / self.full_speed_rate(t.cls, t.cpu_share, kk) <= target:
                    k = kk
                    break
        peak = (t.base_mem + t.mem_per_thread * k) * (1.0 + self.max_jitter)
        lim = math.ceil((peak + p["mem_pad"]) * 1000) / 1000.0
        rt = t.work / self.full_speed_rate(t.cls, t.cpu_share, k)
        spot_ok = (not t.isolated) and t.cls in p["spot_classes"] and rt <= p["spot_max_runtime"]
        c = (k, lim, t.cpu_share * k, rt, spot_ok)
        self.tcache[t.id] = c
        return c

    # ------------------------------------------------------------ pools
    def task_pool(self, t, spot_ok):
        if t.isolated:
            return ("iso", t.tenant)
        if t.cls == "mem_heavy":
            return "mem"
        return "spot" if spot_ok else "gen"

    @staticmethod
    def compatible(st, t, spot_ok):
        if st["spot"] and not spot_ok:
            return False
        own = st["owner"]
        if t.isolated:
            if own is not None and own != t.tenant:
                return False
            return all(x == t.tenant for x in st["tenants"])
        if own is not None or st["isolated"]:
            return False
        return True

    def pool_types(self, pool):
        p = self.params
        if isinstance(pool, tuple):
            return p["restricted_types"]
        return {"mem": [p["mem_type"]] + p["mem_fallback"], "spot": [p["spot_type"]],
                "gen": [p["general_type"]] + p["gen_fallback"]}[pool]

    def choose_iso_type(self, cpu_need, mem_need):
        names = self.params["restricted_types"]
        fit = [n for n in names if self.types[n]["vcpus"] >= cpu_need - EPS and self.types[n]["usable_gb"] >= mem_need - EPS]
        if fit:
            return min(fit, key=lambda n: self.types[n]["usd_per_hour"])
        return max(names, key=lambda n: self.types[n]["vcpus"])

    # ------------------------------------------------------------ decide
    def decide(self, now, view):
        p = self.params
        actions = []
        for vm in view.vms:
            if vm.id not in self.known:
                self.known.add(vm.id)
                if not vm.reserved and self.pending:
                    pool = self.pending.pop(0)
                    if isinstance(pool, tuple):
                        self.owner[vm.id] = pool[1]
        alive = {vm.id for vm in view.vms}
        for vid in list(self.owner):
            if vid not in alive:
                del self.owner[vid]
        if len(self.tcache) > 50000:
            self.tcache.clear()

        state = {}
        for vm in view.vms:
            iso = False
            tenants = []
            cpu = vm.vcpus
            mem = vm.usable_gb
            for rt in vm.tasks:
                tenants.append(rt.tenant)
                iso = iso or rt.isolated
                cpu -= rt.cpu_share * rt.threads
                mem -= rt.mem_limit
            if vm.state == "running" and not vm.tasks and vm.id in self.owner and vm.ready_at < now - 60:
                del self.owner[vm.id]
            if iso:
                self.owner[vm.id] = vm.tasks[0].tenant
            state[vm.id] = {"vm": vm, "owner": self.owner.get(vm.id), "tenants": tenants, "isolated": iso,
                            "cpu": cpu, "mem": mem, "ntasks": len(vm.tasks), "spot": vm.spot}

        running = [st for st in state.values() if st["vm"].state == "running"]
        queue = sorted(view.queue, key=lambda t: (t.arrival, t.id))
        unplaced = []
        placed_on = set()
        for t in queue:
            k, lim, dem, rt, spot_ok = self.plan(t)
            best, best_score = None, None
            for st in running:
                if st["cpu"] + EPS < dem or st["mem"] + EPS < lim:
                    continue
                if not self.compatible(st, t, spot_ok):
                    continue
                vm = st["vm"]
                score = (st["cpu"] - dem) / vm.vcpus + (st["mem"] - lim) / vm.usable_gb
                if vm.reserved:
                    score -= 2.0
                elif st["spot"]:
                    score -= p["prefer_spot"]
                elif st["ntasks"] == 0:
                    score += 1.0
                if t.cls != "mem_heavy" and vm.vm_type.startswith("mem"):
                    score += 0.5
                if best is None or score < best_score:
                    best, best_score = st, score
            if best is None:
                unplaced.append((t, k, lim, dem, rt, spot_ok))
                continue
            best["cpu"] -= dem
            best["mem"] -= lim
            best["ntasks"] += 1
            best["tenants"].append(t.tenant)
            if t.isolated:
                best["isolated"] = True
                self.owner[best["vm"].id] = t.tenant
                best["owner"] = t.tenant
            placed_on.add(best["vm"].id)
            actions.append(Place(t.id, best["vm"].id, k, lim))

        # ---------------------------------------------------- scale up
        new = []
        if unplaced:
            bins = []
            W = p["soon_window"]
            for st in state.values():
                vm = st["vm"]
                cpu, mem = st["cpu"], st["mem"]
                if vm.state == "running":
                    for r in vm.tasks:
                        rate = self.full_speed_rate(r.cls, r.cpu_share, r.threads)
                        if (r.work - r.done) / rate <= W:
                            cpu += r.cpu_share * r.threads
                            mem += r.mem_limit
                bins.append({"owner": st["owner"], "cpu": cpu, "mem": mem, "isolated": st["isolated"],
                             "tenants": list(st["tenants"]), "spot": st["spot"]})
            H = p["recycle_window"]
            for t, k, lim, dem, rt, spot_ok in unplaced:
                frac = min(1.0, rt / H)
                eff = dem * frac
                effm = lim * frac if rt < H else lim
                done = False
                for b in bins:
                    if b["cpu"] + EPS >= eff and b["mem"] + EPS >= effm and self.compatible(b, t, spot_ok):
                        b["cpu"] -= eff
                        b["mem"] -= effm
                        b["tenants"].append(t.tenant)
                        if t.isolated:
                            b["isolated"] = True
                            b["owner"] = t.tenant
                        done = True
                        break
                if done:
                    continue
                pool = self.task_pool(t, spot_ok)
                for nb in new:
                    if nb["pool"] == pool and nb["type"] in self.pool_types(pool) and nb["cpu"] + eff <= nb["cap_cpu"] + EPS and nb["mem"] + effm <= nb["cap_mem"] + EPS:
                        nb["cpu"] += eff
                        nb["mem"] += effm
                        done = True
                        break
                if not done:
                    if isinstance(pool, tuple):
                        big = max(p["restricted_types"], key=lambda n: self.types[n]["vcpus"])
                    else:
                        big = {"mem": p["mem_type"], "spot": p["spot_type"], "gen": p["general_type"]}[pool]
                        if self.types[big]["usable_gb"] < effm - EPS or self.types[big]["vcpus"] < eff - EPS:
                            pool = "gen" if pool == "spot" else pool
                            for alt in p["mem_fallback"] if pool == "mem" else p["gen_fallback"]:
                                if alt in self.types and self.types[alt]["usable_gb"] >= effm - EPS:
                                    big = alt
                                    break
                    new.append({"pool": pool, "cpu": eff, "mem": effm, "type": big,
                                "cap_cpu": self.types[big]["vcpus"], "cap_mem": self.types[big]["usable_gb"]})
            n_alive = len(view.vms)
            for nb in new:
                if n_alive >= self.max_fleet:
                    break
                vt = self.choose_iso_type(nb["cpu"], nb["mem"]) if isinstance(nb["pool"], tuple) else nb["type"]
                actions.append(Provision(vt))
                self.pending.append(nb["pool"])
                n_alive += 1

        # ---------------------------------------------------- scale down
        if not new:
            idle = [st["vm"] for vid, st in state.items()
                    if st["vm"].state == "running" and not st["vm"].tasks and vid not in placed_on
                    and not st["vm"].reserved and vid not in self.owner]
            idle.sort(key=lambda v: (-v.vcpus, v.id))
            keep = 0
            for vm in idle:
                if vm.block_end - now > 0:
                    keep += vm.vcpus
                    continue
                if keep + vm.vcpus <= p["spare_vcpus"] and vm.vm_type == p["general_type"]:
                    keep += vm.vcpus
                    continue
                actions.append(Terminate(vm.id))
        return actions
EOF_POLICY

cd /app
python3 -m fleetsim run --policy /app/policy --trace-dir /app/traces --summary
