---
# yaml-language-server: $schema=https://agentguides.io/schemas/0.1/step.schema.json
step:
  id: hq-init
  title: "Level 1 — a local HQ (optional; the run already finished at 080)"
  requires: [first-hive]
  performer: agent
  action:
    type: prompt
    prompt: |
      OPT-IN ONLY. The run reached its goal at 080, and one machine needs no
      HQ. Do not enter this step unless the user asked for an HQ, or for
      something that needs one (work tracked across repos). A failed or
      unfiled `bh escalate` is not such a request.

      PROBE FIRST. Read preflight's `config.hq`, or run:
        bh hq status

      If it prints an HQ path (with or without a remote), HQ already
      exists — report ALREADY SATISFIED and move on. `bh hq init` is
      idempotent and re-running it is a clean no-op, but saying "already
      done" is better than running a command to find that out.

      Otherwise offer:
        bh hq init

      Then — and this is not optional narration — TELL THE USER THE COST,
      in these terms:

        HQ is LOCAL with no remote — the posture, not an omission. Costs:
        no backup, and no second machine until you wire one.

      Say it INLINE, at this step, in the same breath as the success
      message. Not as a footnote, not "see the docs". A user who does not
      know rung 1 is deliberately remote-less reads a local-only HQ as a
      broken install and goes looking for the setting they missed.

      Do NOT wire a remote here and do not offer `--create`. A shared HQ is
      step 090, and it is entered only when the user says "I'm setting up an
      HQ". Never guess an HQ address.
  verify:
    type: agent_judgment
  interactions:
    - id: want-level-1
      when: before
      kind: confirm
      prompt: |
        Optional, and beyond where this run already finished. A local HQ is
        only needed for features that look across your repos. It stays on
        this machine: no GitHub repo and no server. Add one now?
      required: false
    - id: approve-hq-init
      when: before
      kind: confirm
      prompt: |
        `bh hq init` stands up Factory HQ — the store that aggregates every
        hive you onboard — under ~/.beadhive. It is local-only: no remote is
        wired and nothing is pushed anywhere. Approve?
      required: false
    - id: acknowledge-local-only
      when: after
      kind: confirm
      prompt: |
        Understood: HQ is LOCAL with no remote — the posture, not an
        omission. Costs: no backup, and no second machine until you wire
        one. Wiring one is step 090 and can wait as long as you like.
  on_failure:
    strategy: ask
  effect: reversible
  terminates_at: rung-1-reached
  estimated_duration_minutes: 2
  tags: [level-1, optional, hq]
---

A local HQ is level 1 of `docs/ADOPTION.md`: one extra store on this machine, for features that
look across your repos. Most people never need it, and the run is already finished without it.

## The cost note is part of the step

The wording is not this Guide's invention and should not be paraphrased. The justfile's
`local-install` `_step5_note` already says it exactly right:

> HQ is LOCAL with no remote — the posture, not an omission. Costs: no backup, and no second
> machine until you wire one.

Three things are doing work in one sentence, which is why it survives verbatim:

- **"the posture"** — this is the designed shape of a local HQ, not an incomplete install.
- **"no backup"** — the honest cost, stated before the user finds it out the hard way.
- **"no second machine until you wire one"** — names the exact thing rung 2 unlocks, so the
  user knows what to come back for.

Say it **inline, at this step**, next to the success message. A footnote is not a disclosure. A
user who does not know a local-only HQ is deliberate will read it as a bug and go hunting for
the remote setting they think they missed — and the next thing they find is `bh hq init
--create`, which is rung 2 taken by accident.

## Do not wire a remote here

A shared HQ is a separate, advanced decision with its own cost (a private repo, and a push
discipline). It is step 090, entered only when the user says they are setting up an HQ.
Offering `--create` here turns that into an accident.

## Already done is a normal arrival state

`bh hq init` is idempotent. Probe anyway: reporting *already satisfied* costs a read, and running
a mutation command to discover it had nothing to do is the habit this Guide is trying not to
teach.
