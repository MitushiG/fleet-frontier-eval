"""Execution and memory model used by the engine.

Pure functions of a task's declared attributes, used by the engine.
"""

import math
import zlib

# Parallel-overhead coefficient per workload class (see speedup()).
ALPHA = {
    "cpu_batch": 0.08,
    "restricted": 0.08,
    "mem_heavy": 0.15,
    "io_bound": 0.0,
    "burst_short": 0.30,
}

CLASSES = tuple(sorted(ALPHA))

# Memory jitter is between 0 and MAX_JITTER (as a fraction of nominal memory).
MAX_JITTER = 0.06
# A task reaches its peak memory once it is PEAK_AT of the way through its work.
PEAK_AT = 0.5
# Memory in use right after start, as a fraction of the peak.
START_FRACTION = 0.7
# Oversubscribed VMs lose this fraction of their capacity to context switching.
OVERSUB_EFFICIENCY = 0.9


def speedup(cls, threads):
    """Throughput multiplier of `threads` threads relative to one thread.

    S(k) = k / (1 + alpha * (k - 1))
    """
    a = ALPHA[cls]
    return threads / (1.0 + a * (threads - 1))


def cpu_demand(cpu_share, threads):
    """vCPUs a running task asks for."""
    return cpu_share * threads


def full_speed_rate(cls, cpu_share, threads):
    """Work units (CPU-seconds) completed per second with no throttling."""
    return cpu_share * speedup(cls, threads)


def jitter(task_id):
    """Deterministic memory jitter fraction of a task, in [0, MAX_JITTER]."""
    return (zlib.crc32(task_id.encode("utf-8")) % 601) / 10000.0


def nominal_memory(base_mem, mem_per_thread, threads):
    return base_mem + mem_per_thread * threads


def peak_memory(task_id, base_mem, mem_per_thread, threads):
    """Highest memory (GB) the task will use with `threads` threads."""
    return nominal_memory(base_mem, mem_per_thread, threads) * (1.0 + jitter(task_id))


def memory_at(task_id, base_mem, mem_per_thread, threads, fraction_done):
    """Memory (GB) in use when `fraction_done` of the work is complete."""
    ramp = START_FRACTION + (1.0 - START_FRACTION) * min(1.0, fraction_done / PEAK_AT)
    return peak_memory(task_id, base_mem, mem_per_thread, threads) * ramp


def throttle_factor(total_demand, vcpus):
    """Fraction of its demanded CPU every task on a VM receives."""
    if total_demand <= vcpus + 1e-12:
        return 1.0
    return OVERSUB_EFFICIENCY * vcpus / total_demand


def blocks_billed(provisioned_at, end_time, block_seconds):
    """Number of billing blocks charged for a VM alive over [provisioned_at, end_time]."""
    life = end_time - provisioned_at
    return max(1, math.ceil(life / block_seconds))


def spot_lifetime(seed, vm_id, tick, mean=None):
    """Seconds a spot VM survives after becoming ready (memoryless, multiple of `tick`)."""
    from .catalog import SPOT_MEAN_LIFETIME_SECONDS
    mean = SPOT_MEAN_LIFETIME_SECONDS if mean is None else mean
    h = zlib.crc32(f"{seed}:{vm_id}".encode("utf-8"))
    u = (h + 0.5) / 4294967296.0
    life = -mean * math.log(u)
    return max(tick, int(math.ceil(life / tick)) * tick)
