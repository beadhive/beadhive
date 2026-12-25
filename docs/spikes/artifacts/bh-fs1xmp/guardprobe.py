"""Read-only: the host checks every lifecycle verb runs, on the live hive, without the verb."""

from beadhive import bd, config, guard, worktree

cfg = config.load()
guard.guard_capability("claim", "bh", cfg=cfg, verb="work claim")
entry, main, target, branch = worktree.locate(cfg, "bh", "bh-fs1xmp")
bd.show("bh-fs1xmp", main)
