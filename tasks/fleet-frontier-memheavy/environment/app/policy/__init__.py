"""Fleet scheduling and autoscaling policy (first cut).

One machine type for everything, first-come-first-served placement, every task
gets as many threads as it can use, and the fleet grows whenever work is
waiting and shrinks as soon as a machine goes idle.
"""

from fleetsim import Place, Provision, Terminate

VM_TYPE = "std-8"


class Policy:
    def __init__(self, catalog):
        self.catalog = catalog
        self.spec = catalog["vm_types"][VM_TYPE]

    def decide(self, now, view):
        actions = []
        free = {}
        for vm in view.vms:
            if vm.state == "running":
                free[vm.id] = [vm.vcpus - vm.cpu_committed, vm.usable_gb - vm.mem_committed]

        waiting = 0
        for task in view.queue:
            threads = task.max_threads
            # 5% headroom over the nominal footprint, a bit more after each OOM.
            mem = (task.base_mem + task.mem_per_thread * threads) * (1.05 + 0.1 * task.attempts)
            placed = False
            for vm_id, (cpu, ram) in free.items():
                if cpu >= task.cpu_share * threads and ram >= mem:
                    actions.append(Place(task.id, vm_id, threads, mem))
                    free[vm_id][0] -= task.cpu_share * threads
                    free[vm_id][1] -= mem
                    placed = True
                    break
            if not placed:
                waiting += 1

        booting = sum(1 for vm in view.vms if vm.state == "booting")
        if waiting and not booting and len(view.vms) < self.catalog["max_fleet"]:
            actions.append(Provision(VM_TYPE))

        for vm in view.vms:
            if vm.state == "running" and not vm.tasks and vm.id in free:
                if not any(isinstance(a, Place) and a.vm_id == vm.id for a in actions):
                    actions.append(Terminate(vm.id))
        return actions
