# bh-y2pzwq reports written by rust-anything

## Core recording, last replay (the M0 container source)

### replay-report.md

~~~~markdown
# App replay

Build: `/usr/bin/env BHY2_BH=<worktree>/docs/spikes/scripts/bh-y2pzwq/work/../../../../../.venv /usr/bin/python3 <worktree>/docs/spikes/scripts/bh-y2pzwq/fixture.py bh`

Passed: 10/10

Fallback rate: not reported by this build

Every case matches.
~~~~

## Drift: recorded on 0.42.4, original now 0.42.5, build still 0.42.4

### drift-report.md

~~~~markdown
# App drift

Original: 9/10 cases match

Build: `/usr/bin/env BHY2_BH=<worktree>/docs/spikes/scripts/bh-y2pzwq/work/venvs/v0.42.4 /usr/bin/python3 <worktree>/docs/spikes/scripts/bh-y2pzwq/fixture.py bh`: 10/10 cases match

## Changed upstream

The original no longer gives what was recorded. If the change is intended, record again (`rust-anything app record`) and port it.

### version (original changed, port still old)

Arguments: `--version`

at stdout, line 1, column 6, char 5: expected "0.42.⟨4⟩", got "0.42.⟨5⟩"

stdout:

```diff
- 0.42.4
+ 0.42.5
```
~~~~

## Replay of the scratch front door

### replay-report.md

~~~~markdown
# App replay

Build: `<worktree>/docs/spikes/scripts/bh-y2pzwq/work/front-door-scratch/rust/app/target/release/bh`

Passed: 10/10

Fallback rate: 100.0% (10/10 cases answered by the original)

Every case matches.
~~~~
