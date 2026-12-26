import os

import yaml

p = os.environ["BH_HOME"] + "/config.yaml"
c = yaml.safe_load(open(p))
c["managed_repos"] = [
    {
        "provider": "github",
        "org": "demo",
        "repo": "lab",
        "prefix": "lb",
        "kind": "personal",
        "work": {
            "validate_cmd": "true",
            "review_gate": "human",
            "integration_branch": "main",
            "beads": {"route": "api"},
        },
        "hive": {"sync": {"single_pusher": True}},
    }
]
print(sorted(c.keys()))
yaml.safe_dump(c, open(p, "w"), sort_keys=False)
