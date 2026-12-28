# Join an existing HQ as a bead frame

**Most people never need this page.** One machine works with no HQ at all. Use it only when
someone who runs an HQ has asked you to join it, or you are adding your own second machine to an
HQ you set up. An agent starts this only when the user says "I'm joining an existing HQ as a bead
frame".

A **bead frame** is a machine that takes work from a shared HQ.

## What you need first

Ask whoever runs that HQ for these. If you do not have them, stop here.

- The HQ's address and how it is reached. Never guess it, and never build it from a GitHub user
  name. Beadhive's own HQ is private and is not for users.
- The role your machine should have ([roles](ADOPTION.md#roles--one-axis)).
- Whatever access and keys that HQ requires.

## Join

With `bh` [installed](../INSTALL.md) on this machine, set the address you were given **first**,
then provision. `bh` never guesses it: without one, a terminal is asked and an unattended run
refuses. An unattended install may state it as `hq.remote:` in the `--answers` file instead.

```sh
bh config init
bh config set hq.remote <owner>/<repo>    # the HQ you were given
bh host provision --role <role> --dry-run # prints the plan and changes nothing
bh host provision --role <role>
```

The full walk, with what each step does, is
[Adding a second machine](ONBOARDING.md#adding-a-second-machine--the-daily-driver-stays-hq).
For the modes an HQ can use, and what each needs from a frame, see
[frame fleet membership and HQ modes](FRAME-FLEET-MEMBERSHIP.md).

Do not run `bh hq init` on this machine: that makes a new HQ, it does not join one.
