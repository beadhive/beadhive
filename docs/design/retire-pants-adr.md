# Retire Pants ADR — disable and deprecate, then remove

> Status: **Proposed** (awaiting operator acceptance). Bead bh-5tc5pd; phase A is in flight under
> epic bh-7a0ig0.
>
> **Supersedes:** bh-1dj9x.3
> ([the Pants adoption decision](../spikes/bh-1dj9x.3-pants-adoption-decision.md)) and the
> keep/demote/retire decision bead bh-ahm6x.5.

## Decision

Retire Pants as a Beadhive build and test graph. Native validation (uv, pytest, just) is the
primary and only supported path. Retirement runs in two phases so that nothing disappears before
a release has carried the warnings:

- **Phase A, disable and deprecate** (epic bh-7a0ig0): drop the scie-pants toolchain pin and the
  Pants default dependency groups; remove the Pants-only justfile recipes; emit deprecation
  warnings from the remaining Pants entry points; stop gating `bh doctor` and `bh hive ready` on
  `pants.toml`. Modules stay importable and nothing else is deleted.
- **Phase B, removal** (epic bh-58c0wv), after one release has shipped the phase A warnings:
  remove `pants.toml`, the `BUILD` files, `packages/beadhive-pants`, the Pants scripts and their
  compatibility shims, the Pants extra, dependency group and workspace member, the `3rdparty/python`
  lock (bh-vx6b4u), the Pants tests, and the `PANTS*` docs.

  Precondition for starting phase B: a shipped release carries the phase A warnings, and the
  operator confirms that no fleet hive config sets `work.attest.impact.backend: pants`.

## Context

The adoption spike chose Pants as the build and test acceleration path, and the activation and
shadow-qualification reports qualified one resolution closure. Since then:

- Native validation became the primary profile, and its selective routing (attest keys, the
  impact contract) delivers the speed-up without a second build graph to keep in sync.
- The Rust rewrite will not use Pants. The Rust front end builds with Cargo, so Pants would cover
  only the shrinking Python payload while still costing a second toolchain, a second lockfile
  view, and a second set of `BUILD` metadata.
- CI and container portability: the Pants toolchain (the scie-pants launcher, its pinned
  interpreter fetch, and its cache coordinator) is an extra bootstrap in every CI job and
  container image. Native tooling is already present everywhere the gate runs.

## What stays

The Pants backend was one implementation of a generic contract. These are tool-agnostic and are
kept unchanged in meaning:

- the impact contract and conformance kit: `src/beadhive/testing/impact/*` and
  `src/beadhive/modules/work/contracts/impact.py`;
- the build-graph impact seam that attested-green Amendment 1 relies on.

They are needed for the planned Turborepo work (bh-mwj8n), which will be the next backend for the
same contract. Only the Pants-specific backend goes.

## Consequences

- One validation path to maintain, document, and keep fast; no Pants cache coordinator or
  shadow-oracle upkeep.
- Contributors no longer need scie-pants or the Pants extra; fresh clones and container images
  get smaller and simpler.
- Pants-qualified selective routes disappear; changes route through the native selective keys or
  the full native gate. The adoption evidence is retained as archive, not as live policy.
- Anyone still calling `just check-pants`, `just check-all-pants` or `bh plugin pants` sees a
  deprecation warning in phase A and loses the command in phase B.
- Reversal after phase B means restoring from history; the archive docs stay linked here for
  that reason.
- Phase B must not start until a release carrying the phase A warnings has shipped, and must keep
  the impact contract and kit untouched.

## Documents affected

The adoption spike gains a "superseded by" note and is kept as archive. `docs/PANTS.md`,
`docs/PANTS-ACTIVATION-REPORT.md` and `docs/PANTS-SHADOW-QUALIFICATION.md` gained a deprecated
banner linking here; in phase B (bh-h292er) they moved to `docs/archive/` with a retired banner,
and `docs/design/pants-script-shim-ledger.md` was deleted (every shim it tracked is gone).
