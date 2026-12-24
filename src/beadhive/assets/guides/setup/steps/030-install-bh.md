---
# yaml-language-server: $schema=https://agentguides.io/schemas/0.1/step.schema.json
step:
  id: install-bh
  title: Install bh by the chosen route, with --force
  requires: [choose-route]
  performer: agent
  action:
    type: prompt
    prompt: |
      Run the command for the route recorded at 020. Offer it and wait for
      approval before running it.

      native — the supported default, the release Rust bh. Offer the
      first the machine can run (Homebrew if `brew` is present, else the
      attested installer script):
        brew install beadhive/tap/beadhive
        gh release download v<VERSION> --repo beadhive/beadhive -p beadhive-installer.sh
        gh attestation verify beadhive-installer.sh --repo beadhive/beadhive --source-ref refs/tags/v<VERSION>
        sh beadhive-installer.sh
        cargo binstall --git https://github.com/beadhive/beadhive beadhive --no-confirm

      managed — the Nix flake, one command that installs bh AND the pinned
      toolchain. Install the stable channel bundle, never the toolchain-only
      `#default` (it carries no bh):
        nix profile add github:beadhive/beadhive/stable#stable
      That is the first install. If `nix profile list` already shows the
      bundle, upgrade it with `nix profile upgrade <name>` (the name that
      list prints); adding it again keeps the old version and exits 0.

      pypi — ONLY when 020 forced it (no other route can run). It is no
      longer the path forward. Pick the FIRST installer preflight found on
      this machine, in this order (uv, then pipx, then pip, then Homebrew):
        uv tool install --force 'beadhive[otel]'
        pipx install --force 'beadhive[otel]'
        pip install --upgrade 'beadhive[otel]'
        brew install beadhive/tap/beadhive

      <VERSION> is the release to install (for example 0.51.0); take it
      from `gh release list --repo beadhive/beadhive`, not from memory.
      `stable` is a release channel branch, not a version, so the managed
      line carries none. Use `latest#latest` instead only if the user asks
      to follow every release.

      BH-MCP: the installer script and cargo binstall ship only `bh`. The
      Claude Code plugin and OpenCode run `bh-mcp`, so offer the link after
      either: `ln -sf bh ~/.beadhive/bin/bh-mcp` (binstall: `~/.cargo/bin`).

      MOVING OFF: on the native or managed route, if `uv tool list`,
      `pipx list` or `pip show beadhive` still shows a copy, moving off is
      STRONGLY recommended immediately. FIRST check what depends on it.
      NEVER run `uv tool uninstall` on a host that has adopted the release
      pointer, even if the grep below is empty: uv deletes the pointer's
      links in ~/.local/bin (bh, bh-mcp, bh-host-daemon). It has adopted if
      `ls -l ~/.local/bin/bh*` shows links into .beadhive (or BH_HOME), or
      `bh host runtime status` names a `current` release.
      Do NOT uninstall on any other host with a daemon, frame or beadhive
      unit while a unit, drop-in or link depends on the old copy:
        grep -rn 'uv/tools/beadhive' /etc/systemd/system ~/.config/systemd/user
        (macOS: grep ~/Library/LaunchAgents the same way)
      Such a host runs `bh host runtime adopt` (non-frame; possibly with
      `--allow-unverified-launcher`), then `stage`, `switch`, `confirm`; a
      frame follows docs/runbooks/adopt-release-pointer.md. Do not uninstall
      either while the user needs the `github` or `xtdb` extra or a `--with`
      plugin package (no replacement yet), and never for a `just install`
      source build. Otherwise offer the matching command, wait for approval,
      and run it, so the old copy does not shadow the new one:
        uv tool uninstall beadhive
        pipx uninstall beadhive
        pip uninstall beadhive
      Keep `uv` itself: the native bh uses it to fetch its Python payload.

      --force / --upgrade is load-bearing on the pypi route, not
      decoration. Without it an already-installed bh makes the installer a
      no-op that still exits 0.

      If the managed command fails with `nix: command not found`, that is
      the expected fall-through and not an error to escalate: go back to
      020 and take the native route from there.
  verify:
    type: script
    script: scripts/verify-bh-version.sh
    success_exit: 0
    output_schema: text
  interactions:
    - id: approve-install
      when: before
      kind: confirm
      prompt: |
        This is the first command that changes the machine. It downloads and
        installs `bh` (and, on the managed route, bd/dolt/gh/git-workspace).
        Approve the exact command shown before it runs.
  on_failure:
    # `reason` is a kebab-case LABEL, matched against the runtime's
    # `step.failed.fields.reason`; the argument for each is in the body.
    - reason: version-mismatch
      strategy: retry
      max_retries: 1
    - reason: version-inconclusive
      strategy: ask
  effect: reversible
  estimated_duration_minutes: 5
  tags: [install, mutates]
---

This step installs `bh` by the route recorded at 020: **native** (the supported default, the
release Rust `bh`) or **managed** (the second supported path, the Nix flake bundle
`stable#stable`). **pypi** is only the forced case and is no longer the path forward.

The managed route installs the channel bundle, not the toolchain-only `#default`: `#default` has no
`bh` in it, and the bundle brings `bh` and the pinned toolchain in one command, stamped with its
release channel (`bh --version --json`). Both are offered before they run — this is the first step
that changes the machine.

On a machine that already has the bundle, `nix profile add` warns that it is already added, exits
`0` and keeps the old version. Run `nix profile list` for the entry's name, then
`nix profile upgrade <name>`. An entry added from a release tag or an exact commit does not move:
`nix profile remove <name>`, then add the new ref.

## `--force` is load-bearing

`uv tool install` without `--force` on a machine that already has `bh` prints
`Installed 2 executables: bh, bh-mcp`, exits `0`, and leaves the old binary in place. Measured
on macOS with 0.7.1 installed: the unforced command reported success and `bh --version` still
said `0.7.1` (`INSTALL.md:120-126`). A stale `bh` earlier on `PATH` produces the same failure on every
route.

So `--force` on `uv` and `pipx`, `--upgrade` on `pip`. It is a step, not a suggestion.

## Verify on the version string, not the exit code

`scripts/verify-bh-version.sh` ignores the installer's exit code entirely and compares two
things that must agree:

- what `bh --version` prints, from the `bh` that is actually first on `PATH`; and
- what the package manager says it installed (`uv tool list`, `pipx list --short`,
  `pip show beadhive`, or `brew list --versions`). The installer script and cargo binstall
  leave no package-manager record, so on those native routes this is INCONCLUSIVE (exit 2):
  compare `bh --version` with the release you asked for by hand.

A no-op install, or a stale binary shadowing the new one, makes those disagree — and that
disagreement is the only reliable signal here, because the exit code has already been measured
lying.

The script has **three** outcomes, not two:

| Exit | Meaning | `on_failure` clause | Strategy |
|---|---|---|---|
| 0 | the two versions match | — | — |
| 1 | MISMATCH: a stale `bh` is earlier on `PATH` | `version-mismatch` | `retry` once |
| 2 | INCONCLUSIVE: nothing to compare against | `version-inconclusive` | `ask` the human |

Exit 2 is deliberately not 0. An install that cannot be corroborated is not a verified install,
and quietly greening it here would reintroduce exactly the false pass this step exists to
prevent.

`reason` is a **kebab-case label**, not prose: the runtime matches it verbatim against
`step.failed.fields.reason`, so a clause labelled with a paragraph can never be selected and its
routing never fires. The reasoning goes here instead.

- **`version-mismatch` → `retry`, `max_retries: 1`.** A stale `bh` is still earlier on `PATH`.
  Re-run the route command **with `--force`**, re-open the shell, and verify again.
- **`version-inconclusive` → `ask`.** `bh` is absent, or no package manager could be queried, so
  nothing could be compared. Unlike the route- and harness-conditional clauses at 040/060/065,
  this one has no recovery Guide and is *meant* to stop: an uncorroborated install is a real
  unknown, not an expected absence, and there is nothing here to accept. Most often it is PATH —
  `uv tool` installs into `~/.local/bin` (below).

## PATH, the usual culprit

If the install reports success and `bh` is still not found, `uv tool` places binaries in
`~/.local/bin`. Add it to the shell profile and re-open the shell:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

## `nix: command not found` is a fall-through, not a failure

If the managed command fails that way, nix was never installed (step 020 offers it and waits;
this Guide never installs it). The correct response is to return to 020 and take the native
route. Do not escalate it as an install error.
