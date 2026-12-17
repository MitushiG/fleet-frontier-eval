"""Policy-facing data types.

A policy receives a `View` every tick and returns a list of actions
(`Provision`, `Terminate`, `Place`). Views are rebuilt from scratch every
tick; mutating them has no effect on the simulation.
"""

from dataclasses import dataclass, field
from typing import Dict, List


# ---------------------------------------------------------------- actions

@dataclass(frozen=True)
class Provision:
    vm_type: str

    def to_dict(self):
        return {"op": "provision", "vm_type": self.vm_type}


@dataclass(frozen=True)
class Terminate:
    vm_id: str

    def to_dict(self):
        return {"op": "terminate", "vm_id": self.vm_id}


@dataclass(frozen=True)
class Place:
    task_id: str
    vm_id: str
    threads: int
    mem_limit: float  # GB

    def to_dict(self):
        return {"op": "place", "task_id": self.task_id, "vm_id": self.vm_id,
                "threads": self.threads, "mem_limit": self.mem_limit}


def action_to_dict(action):
    if isinstance(action, dict):
        return dict(action)
    to_dict = getattr(action, "to_dict", None)
    if to_dict is None:
        raise TypeError(f"not an action: {action!r}")
    return to_dict()


# ---------------------------------------------------------------- view

@dataclass
class QueuedTask:
    id: str
    tenant: str
    cls: str
    isolated: bool
    arrival: int
    work: float            # CPU-seconds at one thread
    base_mem: float        # GB
    mem_per_thread: float  # GB per thread
    max_threads: int
    cpu_share: float       # vCPU used per running thread
    attempts: int          # times the task was started before and lost (OOM or eviction)


@dataclass
class RunningTask:
    id: str
    tenant: str
    cls: str
    isolated: bool
    arrival: int
    work: float
    base_mem: float
    mem_per_thread: float
    max_threads: int
    done: float            # CPU-seconds of work completed so far
    threads: int
    mem_limit: float
    cpu_share: float
    started_at: int


@dataclass
class VMView:
    id: str
    vm_type: str
    state: str             # "booting" or "running"
    provisioned_at: int
    ready_at: int          # time the VM is (or was) ready to accept tasks
    block_end: int         # terminating at or before this time costs no further block
    vcpus: int
    usable_gb: float
    spot: bool = False
    reserved: bool = False
    tasks: List[RunningTask] = field(default_factory=list)

    @property
    def mem_committed(self):
        return sum(t.mem_limit for t in self.tasks)

    @property
    def cpu_committed(self):
        return sum(t.cpu_share * t.threads for t in self.tasks)


@dataclass
class View:
    now: int
    queue: List[QueuedTask]
    vms: List[VMView]
    metrics: Dict


def view_from_dict(d):
    queue = [QueuedTask(**q) for q in d["queue"]]
    vms = []
    for v in d["vms"]:
        v = dict(v)
        v["tasks"] = [RunningTask(**t) for t in v["tasks"]]
        vms.append(VMView(**v))
    return View(now=d["now"], queue=queue, vms=vms, metrics=d["metrics"])
