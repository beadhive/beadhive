"""Read-only: the host checks a lifecycle verb runs, on the live hive, without the verb."""

from beadhive import bd, config, fence_data, guard, worktree

fence_data.register()  # every real entrypoint does this; without it the legacy HQ path is taken
cfg = config.load()
guard.guard_capability("claim", "", cfg=cfg, verb="work claim")
entry, main, target, branch = worktree.locate(cfg, "", "bh-fs1xmp")
bd.show("bh-fs1xmp", main)
