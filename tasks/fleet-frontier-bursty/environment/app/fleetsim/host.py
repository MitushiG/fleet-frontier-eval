"""Policy host: runs a policy package in its own process.

The engine starts `python -m fleetsim.host <policy_dir>` and talks to it over
stdin/stdout, one JSON document per line:

  engine -> host  {"type": "init", "catalog": {...}}
  host -> engine  {"ok": true}
  engine -> host  {"type": "reserve"}
  host -> engine  {"ok": true, "reservations": {...}}
  engine -> host  {"type": "tick", "now": T, "view": {...}}
  host -> engine  {"ok": true, "actions": [...]}

The policy package must define `Policy` in its __init__.py.
"""

import importlib.util
import json
import os
import sys
import traceback

from .api import action_to_dict, view_from_dict


def load_policy_class(policy_dir):
    policy_dir = os.path.abspath(policy_dir)
    init = os.path.join(policy_dir, "__init__.py")
    name = os.path.basename(policy_dir.rstrip("/")) or "policy"
    spec = importlib.util.spec_from_file_location(name, init, submodule_search_locations=[policy_dir])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module.Policy


def main(argv):
    policy_dir = argv[0]
    out = sys.stdout
    # Anything the policy prints goes to stderr so it cannot corrupt the protocol.
    sys.stdout = sys.stderr
    policy = None
    for line in sys.stdin:
        msg = json.loads(line)
        try:
            if msg["type"] == "init":
                cls = load_policy_class(policy_dir)
                policy = cls(msg["catalog"])
                reply = {"ok": True}
            elif msg["type"] == "reserve":
                fn = getattr(policy, "reservations", None)
                res = fn() if fn is not None else {}
                if res is None:
                    res = {}
                reply = {"ok": True, "reservations": dict(res) if isinstance(res, dict) else res}
            elif msg["type"] == "tick":
                view = view_from_dict(msg["view"])
                actions = policy.decide(msg["now"], view) or []
                reply = {"ok": True, "actions": [action_to_dict(a) for a in actions]}
            else:
                break
        except Exception:
            reply = {"ok": False, "error": traceback.format_exc()}
        out.write(json.dumps(reply) + "\n")
        out.flush()
        if not reply["ok"]:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
