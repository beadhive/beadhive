#!/usr/bin/env python3
"""bh-nv6v67: deterministic post-pass over an existing counts.json (no transcript re-read).

Rewrites every key (bh, by_kind, shapes[].key, durations_from_transcripts) through the same
safe_key rule count_shapes.py now applies at count time: command words and flag names stay, any
other token (a path, a shell variable, a quoted value) becomes P.  Counts of keys that collapse
together are summed.  Duration rows of a rewritten key are dropped (their percentiles cannot be
merged and each had n < 3, so the ranking used the floor for them anyway).

usage: sanitise_counts.py counts.json   (rewrites in place)
"""

import collections
import json
import re
import sys

FLAG = re.compile(r"^(-{1,2}[A-Za-z][\w-]*)(=.*)?$")
WORD = re.compile(r"^[a-z][a-z0-9-]*$")


def safe_key(key):
    out = ["bh"]
    for t in key.split()[1:]:
        m = FLAG.match(t)
        out.append(m.group(1) if m and "=" not in t else (t if WORD.match(t) else "P"))
    return " ".join(out)


def fold(counter):
    out = collections.Counter()
    for k, n in counter.items():
        out[safe_key(k)] += n
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


d = json.load(open(sys.argv[1]))
rewritten = {k for k in d["bh"] if safe_key(k) != k}
d["bh"] = fold(d["bh"])
d["by_kind"] = {kind: fold(v) for kind, v in d["by_kind"].items()}
sh = collections.Counter()
for s in d["shapes"]:
    sh[(safe_key(s["key"]), tuple(s["shape"]))] += s["n"]
d["shapes"] = [{"key": k, "shape": list(s), "n": n} for (k, s), n in sh.most_common()]
d["durations_from_transcripts"] = {
    k: v for k, v in d["durations_from_transcripts"].items() if k not in rewritten
}
d["sanitised_keys"] = len(rewritten)
json.dump(d, open(sys.argv[1], "w"), indent=1)
print(f"rewrote {len(rewritten)} keys")
