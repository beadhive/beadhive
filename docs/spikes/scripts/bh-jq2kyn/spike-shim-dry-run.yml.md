# `.github/workflows/spike-shim-dry-run.yml` (bh-jq2kyn spike, throwaway branch copy)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`.
`materialize_dryrun.py` extracts the fenced block back to its real path on a throwaway
branch. Never merge it to main.

```yaml
name: spike-shim-dry-run

# bh-jq2kyn SPIKE. A release DRY RUN for the Rust shim crate. It lives only on the throwaway branch
# spike/bh-jq2kyn-release-dry-run and must never reach main.
#
# It builds, installs and ATTESTS (build provenance) the shim's release artifacts for four targets.
# It PUBLISHES NOTHING: no GitHub Release, no tag, no crates.io upload (`cargo publish --dry-run`
# only), no PyPI, no homebrew-tap commit. cargo-dist is used only through `dist build` (its own
# host/release/publish steps are never run); every artifact stays a workflow artifact.
on:
  push:
    branches:
      - spike/bh-jq2kyn-release-dry-run
  workflow_dispatch:

permissions:
  contents: read

env:
  DIST_VERSION: v0.34.0

jobs:
  # Plan: what dist would build, recorded as a workflow artifact.
  plan:
    runs-on: ubuntu-22.04
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - name: Install dist (pinned release asset, sha256 checked)
        run: |
          set -euo pipefail
          curl --proto '=https' --tlsv1.2 -fsSL -o dist.tar.xz \
            "https://github.com/axodotdev/cargo-dist/releases/download/${DIST_VERSION}/cargo-dist-x86_64-unknown-linux-gnu.tar.xz"
          echo '7fee44ff3ff71ed0064b32d4ec62fee6b58bd37c5887b12a86aedddc5af0c7b5  dist.tar.xz' | sha256sum --check
          mkdir -p "$HOME/.local/bin"
          tar -xJf dist.tar.xz --strip-components=1 -C "$HOME/.local/bin" cargo-dist-x86_64-unknown-linux-gnu/dist
          echo "$HOME/.local/bin" >> "$GITHUB_PATH"
      - name: dist plan
        run: |
          dist plan | tee dist-plan.txt
          dist plan --output-format=json > dist-plan.json
      - uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: dryrun-plan
          path: |
            dist-plan.txt
            dist-plan.json
          if-no-files-found: error
          retention-days: 7

  # One native runner per target: binaries + the per-target archive, attested.
  build-local:
    strategy:
      fail-fast: false
      matrix:
        include:
          - target: x86_64-unknown-linux-gnu
            runner: ubuntu-22.04
            dist_asset: cargo-dist-x86_64-unknown-linux-gnu
            dist_sha256: 7fee44ff3ff71ed0064b32d4ec62fee6b58bd37c5887b12a86aedddc5af0c7b5
          - target: aarch64-unknown-linux-gnu
            runner: ubuntu-22.04-arm
            dist_asset: cargo-dist-aarch64-unknown-linux-gnu
            dist_sha256: 58efb33edf01342875bfd0c3ce2befa9d73075579ca1b3e5dd75b98c88f92e83
          - target: aarch64-apple-darwin
            runner: macos-15
            dist_asset: cargo-dist-aarch64-apple-darwin
            dist_sha256: d1eec30e63eed23e5a5bd48fe96eae314799811bffca254ec1d2264638ba1890
          - target: x86_64-apple-darwin
            runner: macos-15-intel
            dist_asset: cargo-dist-x86_64-apple-darwin
            dist_sha256: 6aa89bb1e7c18f51ae8b148ce2fc6ab00ac46ed8173d4f2ed9afa12101218773
    runs-on: ${{ matrix.runner }}
    permissions:
      contents: read
      id-token: write      # keyless Sigstore signing
      attestations: write
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - name: Install dist (pinned release asset, sha256 checked)
        shell: bash
        run: |
          set -euo pipefail
          curl --proto '=https' --tlsv1.2 -fsSL -o dist.tar.xz \
            "https://github.com/axodotdev/cargo-dist/releases/download/${DIST_VERSION}/${{ matrix.dist_asset }}.tar.xz"
          echo '${{ matrix.dist_sha256 }}  dist.tar.xz' > dist.sha
          shasum -a 256 -c dist.sha
          mkdir -p "$HOME/.local/bin"
          tar -xJf dist.tar.xz --strip-components=1 -C "$HOME/.local/bin" "${{ matrix.dist_asset }}/dist"
          echo "$HOME/.local/bin" >> "$GITHUB_PATH"
      - name: Build the archive (dist build, local artifacts only)
        shell: bash
        run: |
          set -euo pipefail
          dist build --artifacts=local --target=${{ matrix.target }} --print=linkage --output-format=json > dist-manifest.json
          cp dist-manifest.json "target/distrib/${{ matrix.target }}-dist-manifest.json"
          ls -la target/distrib
          jq -r '.linkage[] | "\(.binary): \(.target)", (.libraries[]? | "  \(.path // .name)")' dist-manifest.json || true
      - name: Attest the archive (build provenance)
        id: attest
        uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6 # v4.2.2
        with:
          subject-path: target/distrib/bhshim-${{ matrix.target }}.tar.xz
      - uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: artifacts-build-local-${{ matrix.target }}
          path: |
            target/distrib/bhshim-${{ matrix.target }}.tar.xz
            target/distrib/bhshim-${{ matrix.target }}.tar.xz.sha256
            target/distrib/${{ matrix.target }}-dist-manifest.json
          if-no-files-found: error
          retention-days: 7

  # Installer + Homebrew formula + source tarball + checksums, built from the local manifests so
  # the installer embeds the archive checksums; attested too.
  build-global:
    needs: build-local
    runs-on: ubuntu-22.04
    permissions:
      contents: read
      id-token: write
      attestations: write
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - name: Install dist (pinned release asset, sha256 checked)
        run: |
          set -euo pipefail
          curl --proto '=https' --tlsv1.2 -fsSL -o dist.tar.xz \
            "https://github.com/axodotdev/cargo-dist/releases/download/${DIST_VERSION}/cargo-dist-x86_64-unknown-linux-gnu.tar.xz"
          echo '7fee44ff3ff71ed0064b32d4ec62fee6b58bd37c5887b12a86aedddc5af0c7b5  dist.tar.xz' | sha256sum --check
          mkdir -p "$HOME/.local/bin"
          tar -xJf dist.tar.xz --strip-components=1 -C "$HOME/.local/bin" cargo-dist-x86_64-unknown-linux-gnu/dist
          echo "$HOME/.local/bin" >> "$GITHUB_PATH"
      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        with:
          pattern: artifacts-build-local-*
          path: target/distrib
          merge-multiple: true
      - name: Build the global artifacts (installer, formula, source tarball, checksums)
        run: |
          set -euo pipefail
          dist build --artifacts=global --output-format=json > dist-manifest.json
          cp dist-manifest.json target/distrib/global-dist-manifest.json
          ls -la target/distrib
          echo '--- formula ---'; cat target/distrib/bhshim.rb
      - name: Attest the installer, formula, source tarball and checksum list
        uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6 # v4.2.2
        with:
          subject-path: |
            target/distrib/bhshim-installer.sh
            target/distrib/bhshim.rb
            target/distrib/source.tar.gz
            target/distrib/sha256.sum
      - uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: artifacts-build-global
          path: |
            target/distrib/bhshim-installer.sh
            target/distrib/bhshim.rb
            target/distrib/source.tar.gz
            target/distrib/source.tar.gz.sha256
            target/distrib/sha256.sum
            target/distrib/global-dist-manifest.json
          if-no-files-found: error
          retention-days: 7

  # On each native host: run the shell installer against a local server, then build a Homebrew
  # bottle from the dist archive, attest it, and pour it back through a local tap.
  install-and-bottle:
    needs: [build-local, build-global]
    strategy:
      fail-fast: false
      matrix:
        include:
          - {target: x86_64-unknown-linux-gnu, runner: ubuntu-22.04}
          - {target: aarch64-unknown-linux-gnu, runner: ubuntu-22.04-arm}
          - {target: aarch64-apple-darwin, runner: macos-15}
          - {target: x86_64-apple-darwin, runner: macos-15-intel}
    runs-on: ${{ matrix.runner }}
    permissions:
      contents: read
      id-token: write
      attestations: write
    env:
      TARGET: ${{ matrix.target }}
    steps:
      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        with:
          pattern: artifacts-build-*
          path: target/distrib
          merge-multiple: true
      - uses: astral-sh/setup-uv@08807647e7069bb48b6ef5acd8ec9567f424441b # v8.1.0
      - name: Shell installer from a local server (checksum-verified), then run the shim
        shell: bash
        run: |
          set -euo pipefail
          (cd target/distrib && python3 -m http.server 8765 --bind 127.0.0.1 >"$RUNNER_TEMP/http.log" 2>&1 &)
          sleep 2
          export UV_BIN="$(command -v uv)"
          mkdir -p "$RUNNER_TEMP/h1"
          env HOME="$RUNNER_TEMP/h1" BHSHIM_DOWNLOAD_URL=http://127.0.0.1:8765 BHSHIM_NO_MODIFY_PATH=1 \
            sh target/distrib/bhshim-installer.sh 2>&1 | tee installer.log
          grep -i 'checksum' installer.log || true
          file "$RUNNER_TEMP/h1/.cargo/bin/bhshim"
      # Separate step: the payload install pulls beadhive==0.42.5 from PyPI (read-only). A failure
      # here is a payload finding, not a shim-packaging failure, so it must not hide the bottle.
      - name: Run the installed shim (bootstraps the payload from PyPI)
        id: payload1
        continue-on-error: true
        shell: bash
        run: |
          set -euo pipefail
          env HOME="$RUNNER_TEMP/h1" BH_UV="$(command -v uv)" "$RUNNER_TEMP/h1/.cargo/bin/bhshim" --version | tee version.txt
          grep -q '^0.42.5$' version.txt
      - name: Build a Homebrew bottle from the dist archive (local tap, no publish)
        shell: bash
        run: |
          set -euo pipefail
          if [ -x /home/linuxbrew/.linuxbrew/bin/brew ]; then eval "$(/home/linuxbrew/.linuxbrew/bin/brew shellenv)"; fi
          export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_ENV_HINTS=1
          brew --version
          ARCHIVE="$PWD/target/distrib/bhshim-${TARGET}.tar.xz"
          SHA="$(shasum -a 256 "$ARCHIVE" | cut -d' ' -f1)"
          brew tap-new --no-git local/spike
          TAP="$(brew --repository local/spike)"
          cat > "$TAP/Formula/bhshim.rb" <<EOF
          class Bhshim < Formula
            desc "bh-jq2kyn spike: shim bottle repacked from the cargo-dist archive"
            homepage "https://github.com/beadhive/beadhive"
            url "file://${ARCHIVE}"
            version "0.42.5"
            sha256 "${SHA}"
            license "MIT"
            def install
              bin.install "bhshim"
            end
          end
          EOF
          # `brew trust` exists on newer Homebrew only; a no-op elsewhere.
          brew trust local/spike || true
          brew install --build-bottle local/spike/bhshim
          mkdir -p bottle-out
          (cd bottle-out && brew bottle --json local/spike/bhshim)
          ls -la bottle-out
          cat bottle-out/*.json
          # brew writes `name--version.tag.bottle.tar.gz`; the upload name drops one dash.
          for f in bottle-out/bhshim--*.bottle.tar.gz; do mv "$f" "${f/bhshim--/bhshim-}"; done
          for f in bottle-out/bhshim--*.bottle.json; do mv "$f" "bottle-out/bhshim-${TARGET}.bottle.json"; done
          ls -la bottle-out
      - name: Attest the bottle
        uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6 # v4.2.2
        with:
          subject-path: bottle-out/bhshim-*.bottle.tar.gz
      - name: Pour the bottle from a local server and run it
        shell: bash
        run: |
          set -euo pipefail
          if [ -x /home/linuxbrew/.linuxbrew/bin/brew ]; then eval "$(/home/linuxbrew/.linuxbrew/bin/brew shellenv)"; fi
          export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_ENV_HINTS=1
          TAP="$(brew --repository local/spike)"
          BOTTLE_SHA="$(python3 -c 'import json,glob; d=json.load(open(glob.glob("bottle-out/*.bottle.json")[0])); print(list(d.values())[0]["bottle"]["tags"].popitem()[1]["sha256"])')"
          BOTTLE_TAG="$(python3 -c 'import json,glob; d=json.load(open(glob.glob("bottle-out/*.bottle.json")[0])); print(list(list(d.values())[0]["bottle"]["tags"].keys())[0])')"
          echo "bottle tag: ${BOTTLE_TAG} sha256: ${BOTTLE_SHA}"
          (cd bottle-out && python3 -m http.server 8766 --bind 127.0.0.1 >"$RUNNER_TEMP/http2.log" 2>&1 &)
          sleep 2
          # Insert the bottle block by hand (brew bottle --merge needs a git tap).
          python3 - "$TAP/Formula/bhshim.rb" "${BOTTLE_TAG}" "${BOTTLE_SHA}" <<'PY'
          import sys, pathlib
          path, tag, sha = sys.argv[1:4]
          p = pathlib.Path(path)
          t = p.read_text()
          block = '  bottle do\n    root_url "http://127.0.0.1:8766"\n    sha256 cellar: :any_skip_relocation, %s: "%s"\n  end\n' % (tag, sha)
          t = t.replace('  def install', block + '  def install', 1)
          p.write_text(t)
          PY
          brew uninstall bhshim
          brew install local/spike/bhshim
          python3 -c 'import json,subprocess,glob; r=glob.glob(subprocess.check_output(["brew","--cellar","bhshim"],text=True).strip()+"/*/INSTALL_RECEIPT.json")[0]; d=json.load(open(r)); print("poured_from_bottle", d["poured_from_bottle"]); assert d["poured_from_bottle"]'
          file "$(brew --prefix)/bin/bhshim"
      - name: Run the bottle-installed shim (bootstraps the payload from PyPI)
        continue-on-error: true
        shell: bash
        run: |
          set -euo pipefail
          if [ -x /home/linuxbrew/.linuxbrew/bin/brew ]; then eval "$(/home/linuxbrew/.linuxbrew/bin/brew shellenv)"; fi
          mkdir -p "$RUNNER_TEMP/h2"
          env HOME="$RUNNER_TEMP/h2" BH_UV="$(command -v uv)" "$(brew --prefix)/bin/bhshim" --version | tee version2.txt
          grep -q '^0.42.5$' version2.txt
      - uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: bottle-${{ matrix.target }}
          path: bottle-out/
          if-no-files-found: error
          retention-days: 7

  # crates.io: package and verify only. `cargo publish --dry-run` never uploads.
  crate-dry-run:
    runs-on: ubuntu-22.04
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - name: cargo package --list, then cargo publish --dry-run
        run: |
          set -euo pipefail
          # build.rs reads the wire index from the repo's docs/ tree, which is outside the crate.
          # The first run shows the packaged-verify failure; the second supplies it via the
          # BHSHIM_WIRE_INDEX override the build script already honours.
          cargo package --list -p bhshim --allow-dirty
          if cargo publish --dry-run --allow-dirty -p bhshim; then
            echo 'UNEXPECTED: packaged crate built without the wire index'
          else
            echo 'EXPECTED: packaged crate cannot find docs/schemas/wire/index.json'
          fi
          BHSHIM_WIRE_INDEX="$PWD/docs/schemas/wire/index.json" cargo publish --dry-run --allow-dirty -p bhshim

  # Verify every attestation from a clean runner, with the public CLI path, and tabulate.
  verify:
    needs: [build-local, build-global, install-and-bottle]
    if: ${{ !cancelled() }}
    runs-on: ubuntu-22.04
    permissions:
      contents: read
    env:
      GH_TOKEN: ${{ github.token }}
    steps:
      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        with:
          pattern: '{artifacts-build-*,bottle-*}'
          path: collected
      - name: gh attestation verify, every attested subject
        shell: bash
        run: |
          set -uo pipefail
          fail=0
          printf '| subject | verified |\n|---|---|\n' >> "$GITHUB_STEP_SUMMARY"
          while IFS= read -r f; do
            if gh attestation verify "$f" --repo beadhive/beadhive --signer-workflow beadhive/beadhive/.github/workflows/spike-shim-dry-run.yml >verify.out 2>&1; then
              printf '| %s | yes |\n' "$(basename "$f")" >> "$GITHUB_STEP_SUMMARY"
            else
              cat verify.out; fail=1
              printf '| %s | NO |\n' "$(basename "$f")" >> "$GITHUB_STEP_SUMMARY"
            fi
          done < <(find collected -type f \( -name '*.tar.xz' -o -name 'bhshim-installer.sh' -o -name 'bhshim.rb' -o -name 'source.tar.gz' -o -name 'sha256.sum' -o -name '*.bottle.tar.gz' \) | sort)
          exit $fail
```
