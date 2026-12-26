# ruff: noqa
import os

out = os.environ.pop("CALLERS_OUT", None)
if out:
    os.environ.pop("PYTHONPATH", None)
    import importlib._bootstrap as b, traceback

    orig = b._find_and_load

    def f(name, imp):
        m = orig(name, imp)
        if name == "beadhive_beads_client.session":
            enter = m.BeadsSession.__enter__

            def e(self):
                st = [
                    f"{os.path.basename(x.filename)}:{x.lineno}:{x.name}"
                    for x in traceback.extract_stack()[:-1]
                    if ("beadhive" in x.filename and "typer" not in x.filename)
                ]
                open(out, "a").write(" < ".join(reversed(st[-9:])) + "\n")
                return enter(self)

            m.BeadsSession.__enter__ = e
        return m

    b._find_and_load = f
