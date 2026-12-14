"""Check or replace the pinned generated SDK from the checked-in OpenAPI source."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parents[1]
SPEC = PACKAGE / "spec/openapi.v0.yaml"
GENERATED = PACKAGE / "src/bd_api_v0_client"
EXPECTED = "98a306c8bd63b1734488f539ddfe2ae58e9f720b422c3a70cd39ba580e40c203"


def files_at(path: Path) -> dict[str, str]:
    return {
        str(file.relative_to(path)): hashlib.sha256(file.read_bytes()).hexdigest()
        for file in sorted(path.rglob("*.py"))
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="replace generated files")
    args = parser.parse_args()
    digest = hashlib.sha256(SPEC.read_bytes()).hexdigest()
    pinned = (PACKAGE / "spec/SHA256").read_text().split()[0]
    if digest != EXPECTED or pinned != EXPECTED:
        parser.error(f"OpenAPI digest drift: expected {EXPECTED}, got {digest}, pin {pinned}")
    # The generator runs Ruff from the output tree. Keep it under this repository
    # so it sees the same root formatting configuration as the checked-in SDK.
    with tempfile.TemporaryDirectory(prefix=".beads-sdk-", dir=PACKAGE) as directory:
        output = Path(directory) / "bd_api_v0_client"
        subprocess.run(
            [
                "uv",
                "run",
                "--locked",
                "--offline",
                "openapi-python-client",
                "generate",
                "--path",
                str(SPEC),
                "--meta",
                "none",
                "--output-path",
                str(output),
                "--fail-on-warning",
            ],
            cwd=ROOT,
            check=True,
        )
        before, after = files_at(GENERATED), files_at(output)
        if before != after:
            changed = sorted(set(before) | set(after))
            changed = [name for name in changed if before.get(name) != after.get(name)]
            if not args.write:
                print("Generated SDK drift:", *changed, sep="\n  ")
                return 1
            shutil.rmtree(GENERATED)
            shutil.copytree(output, GENERATED)
            print(f"Regenerated {len(after)} Python files")
        else:
            print(f"Generated SDK matches {len(after)} Python files")
    print(f"OpenAPI SHA-256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
