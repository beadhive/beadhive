"""Phase tracer for one `bh` process: records (start, end, category, label) intervals.

Active only when BH_PHASE_TRACE names an output directory. Labels hold command words only."""

import os

_OUT = os.environ.get("BH_PHASE_TRACE")
if _OUT:
    import atexit
    import importlib._bootstrap as _boot
    import json
    import re
    import sys
    import threading
    import time

    _now = time.monotonic
    _T0 = _now()
    _IV = []

    def _add(a, cat, label):
        _IV.append((a, _now(), cat, label, threading.current_thread() is threading.main_thread()))

    def _wrap(obj, name, cat, label=None, is_async=False):
        fn = getattr(obj, name, None)
        if fn is None or getattr(fn, "_traced", False):
            return
        lab = label or (lambda *a, **k: name)
        if is_async:

            async def w(*a, **k):
                t = _now()
                try:
                    return await fn(*a, **k)
                finally:
                    _add(t, cat, lab(*a, **k))
        else:

            def w(*a, **k):
                t = _now()
                try:
                    return fn(*a, **k)
                finally:
                    _add(t, cat, lab(*a, **k))

        w._traced = True
        w.__wrapped__ = fn
        setattr(obj, name, w)

    _WORD = re.compile(r"^[a-z][a-z_-]*$")

    def _words(argv):
        if isinstance(argv, (str, bytes)):
            argv = str(argv).split()
        argv = [str(x) for x in argv]
        head = os.path.basename(argv[0]) if argv else "?"
        rest, skip = [], False
        for x in argv[1:]:
            if skip:
                skip = False
                continue
            if x in ("-C", "-c", "--directory", "--db", "--actor", "--git-dir", "--work-tree"):
                skip = True
                continue
            if _WORD.match(x):
                rest.append(x)
            if len(rest) == 2:
                break
        label = " ".join([head] + rest)
        if "bh_writer" in " ".join(argv) or "bh_epoch" in " ".join(argv):
            label += " [fence]"
        return label

    def _proc_cat(label):
        head = label.split()[0]
        if "[fence]" in label:
            return "guard"
        if head == "bd":
            if re.match(r"bd dolt (pull|push|commit|remote|fetch)", label):
                return "statesync"
            return "bd"
        if head == "dolt":
            return "statesync" if re.search(r"(push|pull|fetch|commit|fsck)", label) else "bd"
        if head in ("git", "uv", "uvx", "mise", "just", "repowise", "npm", "sh", "bash"):
            return "git"
        return "other_proc"

    def _patch_subprocess(mod):
        P = mod.Popen
        init, wait, comm = P.__init__, P.wait, P.communicate

        def __init__(self, args, *a, **k):
            t = _now()
            init(self, args, *a, **k)
            self._bh_t = t
            self._bh_l = _words(args)

        def _done(self):
            t = getattr(self, "_bh_t", None)
            if t is not None and self.returncode is not None:
                self._bh_t = None
                _add(t, _proc_cat(self._bh_l), self._bh_l)

        def w_wait(self, *a, **k):
            try:
                return wait(self, *a, **k)
            finally:
                _done(self)

        def w_comm(self, *a, **k):
            try:
                return comm(self, *a, **k)
            finally:
                _done(self)

        P.__init__, P.wait, P.communicate = __init__, w_wait, w_comm

    def _http_label(client, request, *a, **k):
        parts = [p for p in request.url.path.split("/") if p]
        parts = [p if re.match(r"^(v\d+|[a-z_]+)$", p) else "<id>" for p in parts[:4]]
        return f"http {request.method} /" + "/".join(parts)

    def _patch(name, mod):
        if name == "subprocess":
            _patch_subprocess(mod)
        elif name == "fcntl":
            _wrap(mod, "flock", "lock")
            _wrap(mod, "lockf", "lock")
        elif name == "httpx":
            _wrap(mod.Client, "send", "http", _http_label)
            _wrap(mod.AsyncClient, "send", "http", _http_label, is_async=True)
        elif name == "pymysql.connections":
            _wrap(mod.Connection, "connect", "hqsql", lambda *a, **k: "sql connect")
            _wrap(mod.Connection, "query", "hqsql", lambda *a, **k: "sql query")
        elif name == "yaml":
            for f in ("load", "safe_load"):
                _wrap(mod, f, "config", lambda *a, **k: "yaml parse")
        elif name == "beadhive.config":
            _wrap(mod, "load", "config", lambda *a, **k: "config.load")
        elif name == "beadhive.guard":
            _wrap(mod, "_guard_write", "guard", lambda *a, **k: "write guard")
            _wrap(mod, "guard_primary", "guard", lambda *a, **k: "guard_primary")
        elif name == "beadhive.state_pusher":
            _wrap(mod, "hand_off", "statesync", lambda *a, **k: "hand_off")
        elif name == "beadhive.worktree":
            _wrap(mod, "ensure", "git", lambda *a, **k: "worktree.ensure")

    _orig = _boot._find_and_load
    _depth = threading.local()

    def _find_and_load(name, import_):
        d = getattr(_depth, "d", 0)
        _depth.d = d + 1
        t = _now()
        try:
            mod = _orig(name, import_)
        finally:
            _depth.d = d
            if d == 0:
                _add(t, "import", "import")
        _patch(name, mod)
        return mod

    _boot._find_and_load = _find_and_load
    import fcntl
    import subprocess  # noqa: E401

    _patch_subprocess(subprocess)
    _patch("fcntl", fcntl)

    def _dump():
        with open(os.path.join(_OUT, f"{os.getpid()}.json"), "w") as fh:
            json.dump(
                {"start": _T0, "end": _now(), "iv": _IV, "argv": [x for x in sys.argv[1:3]]}, fh
            )

    atexit.register(_dump)
