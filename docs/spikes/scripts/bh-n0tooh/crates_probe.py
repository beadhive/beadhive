"""Live crates.io metadata for every Rust candidate named in the inventory (bh-n0tooh spike).

For each crate: newest stable version and its release date and licence, total and 90-day
("recent") downloads, first-publish date, version count and repository. Polite client: one
request per 1.1 s and a generic User-Agent. Not part of any gate.

    python3 crates_probe.py results/crates.json
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

CRATES = """
clap clap_complete serde serde_json schemars jsonschema garde validator figment
tracing tracing-subscriber tracing-opentelemetry opentelemetry opentelemetry_sdk opentelemetry-otlp
reqwest axum tower-http hyper tokio rmcp sqlx mysql_async mysql rustls ring aws-lc-rs
jsonwebtoken josekit jose-jws jose-jwk biscuit ssh-key ed25519-dalek p256 rsa sigstore
semver pep440_rs pep508_rs directories dirs etcetera
yaml-edit nondestructive yamlpatch yamlpath saphyr serde_yaml serde_yml serde_norway serde_yaml_ng
serde-saphyr yaml-rust2 yaml_serde noyalib fyaml marked-yaml libyaml-safer tree-sitter-yaml rowan
octocrab http-cache-reqwest tokio-postgres postgres pulldown-cmark comrak markdown markdown-it
progenitor openapiv3 typify anthropic-sdk anthropic misanthropy clust async-openai baml genai
rig-core proptest fs4 fd-lock rustix wait-timeout anstream owo-colors sha2 hex base64 serde_with
time jiff chrono uuid tempfile ignore globset indexmap serde_path_to_error pyo3
""".split()

# Reverse-dependency counts (how many published crates depend on it) for the rows that matter.
REVERSE = """
yaml-edit yamlpatch nondestructive rmcp progenitor mysql_async sqlx octocrab sigstore ssh-key
jsonwebtoken pep440_rs opentelemetry jsonschema
""".split()

UA = {"User-Agent": "spike-dependency-inventory/0.1 (generic client)"}


def fetch(name: str) -> dict:
    req = urllib.request.Request(f"https://crates.io/api/v1/crates/{name}", headers=UA)
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    crate = data["crate"]
    versions = [v for v in data.get("versions", []) if not v.get("yanked")]
    stable = crate.get("max_stable_version") or crate.get("max_version")
    row = next((v for v in versions if v["num"] == stable), versions[0] if versions else {})
    return {
        "version": stable,
        "max_version": crate.get("max_version"),
        "released": (row.get("created_at") or "")[:10],
        "license": row.get("license"),
        "downloads": crate.get("downloads"),
        "recent_downloads": crate.get("recent_downloads"),
        "created": (crate.get("created_at") or "")[:10],
        "num_versions": crate.get("num_versions"),
        "repository": crate.get("repository"),
        "rust_version": row.get("rust_version"),
        "description": (crate.get("description") or "").strip()[:140],
    }


def reverse_dependencies(name: str) -> int:
    url = f"https://crates.io/api/v1/crates/{name}/reverse_dependencies?per_page=1"
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as resp:
        return json.load(resp)["meta"]["total"]


def main() -> None:
    out = {"probed_at": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime()), "crates": {}}
    for name in CRATES:
        try:
            out["crates"][name] = fetch(name)
        except urllib.error.HTTPError as exc:
            out["crates"][name] = {"error": exc.code}
        time.sleep(1.1)
    for name in REVERSE:
        out["crates"][name]["reverse_dependencies"] = reverse_dependencies(name)
        time.sleep(1.1)
    with open(sys.argv[1], "w") as fh:
        json.dump(out, fh, indent=1, sort_keys=True)
        fh.write("\n")


if __name__ == "__main__":
    main()
