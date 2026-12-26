"""Phase tracer for one `bh` process, loaded by bhtrace.py through PYTHONPATH.

Records names only: program and subcommand words from fixed lists. No argument values, no
environment, no output, no SQL text, no host names. Recording errors are swallowed."""

import os

_OUT = os.environ.pop("BH_PHASE_TRACE", None)
if _OUT:
    # Put the environment and import path back, so no child process is traced or changed.
    _prior = os.environ.pop("BH_PHASE_PRIOR_PYTHONPATH", None)
    if _prior is None:
        os.environ.pop("PYTHONPATH", None)
    else:
        os.environ["PYTHONPATH"] = _prior

    import atexit
    import functools
    import importlib._bootstrap as _boot
    import json
    import resource
    import sys
    import threading
    import time

    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _here]

    _now, _cpu = time.monotonic, time.process_time
    _T0, _C0 = _now(), _cpu()
    _IV = []  # (start, end, category, label, cpu_start, cpu_end, child_cpu)

    _SUB = set(
        "add approve archive assign auth blocked branch cat-file check checkout children claim "
        "clone close commit comments config context count create defer dep diff diff-tree "
        "dolt download export fetch for-each-ref gate get get-url hash-object init label list "
        "log ls-files ls-remote ls-tree merge merge-base merge-tree pr prune pull push query "
        "read-tree ready remote remove reopen reset resolve rev-list rev-parse run search serve "
        "set set-state setup show show-ref sign sql state status swarm switch symbolic-ref "
        "sync trust update update-ref verify verify-commit version view work workflow "
        "worktree".split()
    )
    _SKIP_NEXT = {"-C", "-c", "--directory", "--db", "--actor", "--git-dir", "--work-tree"}
    _PATHS = set(
        "v0 v1 v2 beads issues ready context config healthz comments labels dependencies gates "
        "leases lease hives hive placements placement frames frame session sessions".split()
    )

    def _safe(name):
        name = os.path.basename(name)
        ok = name and len(name) < 40 and all(c.isalnum() or c in "._-" for c in name)
        return name if ok else "other"

    def _words(args, shell=False):
        if shell or isinstance(args, (str, bytes)):
            return "sh" if shell else _safe(os.fsdecode(args))
        if isinstance(args, os.PathLike):
            return _safe(os.fsdecode(args))
        argv = [os.fsdecode(x) for x in args]
        if not argv:
            return "other"
        out, skip = [_safe(argv[0])], False
        for x in argv[1:]:
            if skip:
                skip = False
            elif x in _SKIP_NEXT:
                skip = True
            elif x.startswith("-"):
                continue
            elif x in _SUB:
                out.append(x)
                if len(out) == 3:
                    break
            else:
                break
        label = " ".join(out)
        if out[0] in ("bd", "dolt") and any("bh_writer" in x or "bh_epoch" in x for x in argv):
            label += " [fence]"
        return label

    def _category(label):
        head = label.split()[0]
        if "[fence]" in label:
            return "guard"
        if head == "bd":
            sync = label.startswith(("bd dolt pull", "bd dolt push", "bd dolt commit"))
            return "statesync" if sync or label.startswith("bd dolt fetch") else "bd"
        if head == "dolt":
            words = label.split()[1:]
            return "statesync" if {"push", "pull", "fetch", "commit"} & set(words) else "bd"
        if head in ("git", "uv", "uvx", "mise", "just", "repowise", "npm", "sh", "bash"):
            return "git"
        return "other_proc"

    def _add(t, c, cat, label, child=0.0):
        try:
            _IV.append((t, _now(), cat, label, c, _cpu(), child))
        except Exception:
            pass

    def _children_cpu():
        r = resource.getrusage(resource.RUSAGE_CHILDREN)
        return r.ru_utime + r.ru_stime

    def _label(make, a, k):
        try:
            return make(*a, **k)
        except Exception:
            return "other"

    def _wrap(obj, name, cat, make=None, is_async=False):
        fn = getattr(obj, name, None)
        if fn is None or getattr(fn, "_bh_traced", False):
            return
        make = make or (lambda *a, **k: name)
        if is_async:

            @functools.wraps(fn)
            async def w(*a, **k):
                t, c = _now(), _cpu()
                try:
                    return await fn(*a, **k)
                finally:
                    _add(t, c, cat, _label(make, a, k))
        else:

            @functools.wraps(fn)
            def w(*a, **k):
                t, c = _now(), _cpu()
                try:
                    return fn(*a, **k)
                finally:
                    _add(t, c, cat, _label(make, a, k))

        w._bh_traced = True
        setattr(obj, name, w)

    def _patch_subprocess(mod):
        popen = mod.Popen
        if getattr(popen, "_bh_traced", False):
            return
        init, wait, communicate, poll = popen.__init__, popen.wait, popen.communicate, popen.poll

        def done(self, before):
            start = getattr(self, "_bh_start", None)
            if start is not None and self.returncode is not None:
                self._bh_start = None
                label = self._bh_label
                _add(start[0], start[1], _category(label), label, _children_cpu() - before)

        @functools.wraps(init)
        def new_init(self, args, *a, **k):
            t, c = _now(), _cpu()
            init(self, args, *a, **k)
            try:
                self._bh_label = _words(args, bool(k.get("shell")))
                self._bh_start = (t, c)
            except Exception:
                pass

        def timed(fn):
            @functools.wraps(fn)
            def w(self, *a, **k):
                before = _children_cpu()
                try:
                    return fn(self, *a, **k)
                finally:
                    done(self, before)

            return w

        popen.__init__, popen._bh_traced = new_init, True
        popen.wait, popen.communicate, popen.poll = timed(wait), timed(communicate), timed(poll)

    def _http(client, request, *a, **k):
        local = request.url.host in ("127.0.0.1", "localhost", "::1")
        parts = [p for p in request.url.path.split("/") if p][:4]
        path = "/".join(p if p in _PATHS else "x" for p in parts)
        method = request.method if request.method.isalpha() else "?"
        return f"http {'local' if local else 'remote'} {method} /{path}"

    def _patch(name, mod):
        if name == "subprocess":
            _patch_subprocess(mod)
        elif name == "httpx":
            _wrap(mod.Client, "send", "http", _http)
            _wrap(mod.AsyncClient, "send", "http", _http, is_async=True)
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
        t, c = _now(), _cpu()
        try:
            mod = _orig(name, import_)
        finally:
            _depth.d = d
            if d == 0:
                _add(t, c, "import", "import")
        try:
            _patch(name, mod)
        except Exception:
            pass
        return mod

    _boot._find_and_load = _find_and_load
    import fcntl
    import subprocess

    _patch_subprocess(subprocess)
    _wrap(fcntl, "flock", "lock")
    _wrap(fcntl, "lockf", "lock")
    _sleep = time.sleep

    @functools.wraps(_sleep)
    def sleep(*a, **k):
        t, c = _now(), _cpu()
        try:
            return _sleep(*a, **k)
        finally:
            if threading.current_thread() is threading.main_thread():
                _add(t, c, "sleep", "sleep")

    time.sleep = sleep

    def _dump():
        try:
            path = os.path.join(_OUT, f"{os.getpid()}.json")
            with open(path, "w") as fh:
                json.dump({"t0": _T0, "c0": _C0, "t1": _now(), "c1": _cpu(), "iv": _IV}, fh)
        except Exception:
            pass

    atexit.register(_dump)  # registered first, so it runs after bh's own exit handlers
