"""Machine catalogue and global constants of the simulated cloud."""

import copy

TICK_SECONDS = 1
BILLING_BLOCK_SECONDS = 600
MAX_FLEET = 300
# Memory the hypervisor and node agent keep for themselves on every VM.
# Placements can use at most ram_gb - SYSTEM_RESERVED_GB.
SYSTEM_RESERVED_GB = 0.5

#            name       vcpus  ram_gb  usd_per_hour  boot_seconds
_TYPES = [
    ("std-2",      2,    8.0,    0.130,        90),
    ("std-4",      4,   16.0,    0.220,       100),
    ("std-8",      8,   32.0,    0.360,       120),
    ("std-16",    16,   64.0,    0.780,       150),
    ("std-32",    32,  128.0,    1.760,       180),
    ("mem-4",      4,   32.0,    0.300,       150),
    ("mem-8",      8,   64.0,    0.520,       170),
    ("mem-16",    16,  128.0,    1.000,       200),
    ("mem-32",    32,  256.0,    2.150,       240),
    ("spot-4",     4,   16.0,    0.110,       100),
    ("spot-8",     8,   32.0,    0.190,       120),
]

# Spot capacity can be reclaimed by the provider at any time (see docs).
SPOT_MEAN_LIFETIME_SECONDS = 5400
# Reserved capacity: committed before the run starts, std-* and mem-* types,
# billed at this fraction of the on-demand price for the whole run.
RESERVED_PRICE_FACTOR = 0.6
RESERVABLE_TYPES = ("std-2", "std-4", "std-8", "std-16", "std-32", "mem-4", "mem-8", "mem-16", "mem-32")

from .model import ALPHA, MAX_JITTER, OVERSUB_EFFICIENCY

CATALOG = {
    "tick_seconds": TICK_SECONDS,
    "spot_mean_lifetime_seconds": SPOT_MEAN_LIFETIME_SECONDS,
    "max_jitter": MAX_JITTER,
    "oversub_efficiency": OVERSUB_EFFICIENCY,
    "alpha": dict(ALPHA),
    "billing_block_seconds": BILLING_BLOCK_SECONDS,
    "max_fleet": MAX_FLEET,
    "system_reserved_gb": SYSTEM_RESERVED_GB,
    "reserved_price_factor": RESERVED_PRICE_FACTOR,
    "reservable_types": list(RESERVABLE_TYPES),
    "vm_types": {
        name: {
            "vcpus": vcpus,
            "ram_gb": ram,
            "usable_gb": ram - SYSTEM_RESERVED_GB,
            "usd_per_hour": price,
            "usd_per_block": price * BILLING_BLOCK_SECONDS / 3600.0,
            "boot_seconds": boot,
            "spot": name.startswith("spot-"),
        }
        for name, vcpus, ram, price, boot in _TYPES
    },
}


def load_catalog():
    """Return a private deep copy of the catalogue (safe to mutate)."""
    return copy.deepcopy(CATALOG)
