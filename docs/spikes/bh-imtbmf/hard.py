"""Plant the hard cases in throwaway repositories with dummy files only."""

import os
import shutil
import subprocess
import sys

root = sys.argv[1]
outside = root + "-outside"
for p in (root, outside):
    shutil.rmtree(p, ignore_errors=True)
    os.makedirs(p)


def w(p, text="dummy\n"):
    p = os.path.join(root, p)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(text)


def git(d, *a):
    subprocess.run(
        [
            "git",
            "-C",
            os.path.join(root, d),
            "-c",
            "user.name=x",
            "-c",
            "user.email=x@example.invalid",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            *a,
        ],
        check=True,
        capture_output=True,
    )


for n in "abcdefgh":
    os.makedirs(f"{root}/proj-{n}")
    git(f"proj-{n}", "init", "-q")
TAG = "Signature: 8a477f597d28d172789f06886806bc55\n"
w("proj-a/pyproject.toml")
w("proj-a/setup.py")
w("proj-a/build.gradle")
for d in ("build", "lib", "var"):
    w(f"proj-a/{d}/new_module.py")
w("proj-b/package.json")
w("proj-b/dist/index.js")
git("proj-b", "add", "-A")
git("proj-b", "commit", "-qm", "x")
w("proj-b/dist/index.js", "local edit\n")
w("proj-b/dist/notes.txt")
w("proj-c/package.json")
w("proj-c/pyproject.toml")
for d in ("__pycache__", "node_modules"):
    w(f"proj-c/{d}/.env", "DUMMY=planted\n")
    w(f"proj-c/{d}/deploy.key", "planted dummy\n")
w("proj-d/Cargo.toml")
w("proj-d/target/state.sqlite3")
w("proj-d/target/debug/x.o")
w("proj-d/data.sqlite3")
w("proj-d/.gitignore", "target/\n*.sqlite3\n")
w("proj-e/sub/package.json")
w("proj-e/sub/node_modules/pkg/index.js")
w("proj-e/sub/target/plan.txt")
w("proj-f/package.json")
w("proj-f/setup.py")
for n in ("node_modules", "dist"):
    os.makedirs(f"{outside}/{n}")
    open(f"{outside}/{n}/keep.txt", "w").write("outside dummy\n")
    os.symlink(f"{outside}/{n}", f"{root}/proj-f/{n}")
w("proj-g/package.json")
w("proj-g/dist/checkout/file.txt")
git("proj-g/dist/checkout", "init", "-q")
git("proj-g/dist/checkout", "add", "-A")
git("proj-g/dist/checkout", "commit", "-qm", "only copy")
w("proj-h/.cache/CACHEDIR.TAG", TAG)
w("proj-h/.cache/deploy.key", "planted dummy\n")
w("proj-h/scratch/CACHEDIR.TAG", TAG)
w("proj-h/scratch/blob")
w("proj-h/notes/CACHEDIR.TAG", "Signature: forged\n")
w("proj-h/notes/todo.txt")
os.makedirs(f"{root}/proj-i")
git("proj-i", "init", "-q")
w("proj-i/.gitignore", "build/\n.venv/\n")
w("proj-i/setup.py")
w("proj-i/pyproject.toml")
w("proj-i/build/new_module.py")
w("proj-i/.venv/pyvenv.cfg")
w("proj-i/.venv/CACHEDIR.TAG", TAG)
w("proj-i/.venv/my-notes.md")
