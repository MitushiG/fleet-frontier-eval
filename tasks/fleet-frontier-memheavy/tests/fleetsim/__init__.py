"""fleetsim: a deterministic, tick-based simulator for a batch compute fleet.

See /app/docs/fleetsim.md for the full model and the policy interface.
"""

from .api import Place, Provision, Terminate, View, QueuedTask, RunningTask, VMView
from .catalog import CATALOG, load_catalog
from . import model

__all__ = [
    "CATALOG", "load_catalog", "model",
    "Place", "Provision", "Terminate", "View", "QueuedTask", "RunningTask", "VMView",
]
