# Spike bh-qiehr2: item load on merged beads

Generated 2026-12-22T12:27Z by `make_results.py`. Every `chore(merge): bead <id>` commit on any ref,
with committer date in the window, diffed against its first parent (what the bead brought; a
reconcile leaf therefore carries the main-side changes it merged). Items are counted per bead.
Reproducible while the merged refs exist; the 2026-12-21 table lists every bead.

## 2026-12-21 (Pacific), with the registry's detectors: full table

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py load
# registry sha256:0fa32c3eb7f393e9367860c0af781717deaaa321b66c96bb7ffb2220cdb30f54; 28 items; findings: none
# bead merges with committer date in [2026-12-21T08:00:00Z, 2026-12-22T08:00:00Z): 24; ADR scope narrowed by the registry's detectors
bead | merge | paths | judgment items | machine items
bh-xx29pj | 4608f6425 | 14 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,TRU-6 | CFG-1:verdict,CFG-2:verdict,CFG-4:verdict,CFG-5:verdict,INT-2:verdict,INT-3:verdict,INV-1:verdict,INV-2:verdict,INV-5:verdict,TRU-1:verdict
bh-vzvy5c | 7db45c30a | 1 | REV-draft-1,REV-draft-2,TRU-6 | INT-2:verdict,INT-3:verdict
bh-rn5oyv | 6d8cab5db | 4 | - | INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-5:verdict
bh-pragwl | e2b627f36 | 2 | REV-draft-2 | INT-2:verdict,INT-3:verdict
bh-qxzifj.5 | 135f2dd71 | 41 | INT-4,INV-4,REV-draft-1,REV-draft-2,TRU-3,TRU-4,TRU-6 | CFG-1:verdict,CFG-2:verdict,CFG-4:verdict,CFG-5:verdict,INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-5:verdict,TRU-1:verdict,TRU-2:verdict
bh-qxzifj.4 | 49540a74a | 2 | CFG-3 | CFG-1:verdict,CFG-2:verdict,INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-2:verdict
bh-pxwg1m | e29864f9a | 9 | - | INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-5:verdict
bh-00n4zk.6 | 8b6cd3fb1 | 27 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,TRU-6 | CFG-1:verdict,CFG-2:verdict,CFG-4:verdict,CFG-5:verdict,INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-2:verdict,INV-5:verdict,TRU-1:verdict
bh-qxzifj.3 | b614039ad | 67 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,INV-6,REV-draft-1,REV-draft-2,TRU-6 | CFG-1:verdict,CFG-2:verdict,CFG-4:verdict,CFG-5:verdict,INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-2:verdict,INV-3:verdict,INV-5:verdict,TRU-1:verdict,TRU-2:verdict,TRU-7:verdict
bh-y6kiac | 75f1c5f10 | 1 | REV-draft-2 | INT-2:verdict,INT-3:verdict
bh-ecvn5w.5 | 58061fdd9 | 1 | - | INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-5:verdict
bh-ecvn5w.4 | b7ff08db6 | 48 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,INV-6,REV-draft-1,REV-draft-2,TRU-6 | CFG-1:verdict,CFG-2:verdict,CFG-4:verdict,CFG-5:verdict,INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-2:verdict,INV-3:verdict,INV-5:verdict,TRU-1:verdict,TRU-2:verdict,TRU-7:verdict
bh-k4g7z0 | 261009d46 | 19 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,TRU-6 | CFG-1:verdict,CFG-2:verdict,CFG-4:verdict,CFG-5:verdict,INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-2:verdict,INV-5:verdict,TRU-1:verdict
bh-7yqvzp | 161b07203 | 21 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,TRU-6 | CFG-1:verdict,CFG-2:verdict,CFG-4:verdict,CFG-5:verdict,INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-2:verdict,INV-5:verdict,TRU-1:verdict
bh-00n4zk.5 | 3073afb00 | 45 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,INV-6,REV-draft-2,TRU-6 | CFG-1:verdict,CFG-2:verdict,CFG-4:verdict,CFG-5:verdict,INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-2:verdict,INV-3:verdict,INV-5:verdict,TRU-1:verdict,TRU-7:verdict
bh-x66bre | 3e104bab9 | 3 | REV-draft-1,REV-draft-2,TRU-6 | INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-5:verdict,TRU-1:verdict,TRU-2:verdict
bh-00n4zk.4 | 92b001e70 | 1 | - | INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-5:verdict
bh-jur4jg.4 | ab130fae1 | 3 | - | INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-5:verdict
bh-yorvtd | 6390dec1d | 2 | - | INT-2:verdict,INT-3:verdict
bh-envkyx | d6f6f5f9e | 25 | INT-4,INV-4,TRU-3,TRU-4,TRU-6 | CFG-1:verdict,CFG-2:verdict,CFG-4:verdict,CFG-5:verdict,INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-5:verdict,TRU-1:verdict,TRU-2:verdict
bh-jur4jg.3 | 45d1c28c4 | 103 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,INV-6,REV-draft-1,REV-draft-2,TRU-3,TRU-4,TRU-6 | CFG-1:verdict,CFG-2:verdict,CFG-4:verdict,CFG-5:verdict,INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-2:verdict,INV-3:verdict,INV-5:verdict,TRU-1:verdict,TRU-2:verdict,TRU-7:verdict
bh-00n4zk.3 | 97ebab455 | 56 | INT-4,INV-4,REV-draft-1,REV-draft-2,TRU-3,TRU-4,TRU-6 | INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-2:verdict,INV-3:verdict,INV-5:verdict,TRU-1:verdict,TRU-2:verdict
bh-rcpr76.5 | 3f41eb077 | 1 | - | INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-2:verdict,INV-5:verdict
bh-rcpr76.4 | edcfc75a5 | 20 | INT-4,INV-4,REV-draft-2,TRU-6 | INT-2:verdict,INT-3:verdict,INT-7:verdict,INV-1:verdict,INV-2:verdict,INV-3:verdict,INV-5:verdict,TRU-1:verdict

# beads: 24; judgment items per bead: median 3.5, max 11
# beads with no judgment item: 7 of 24
# change-review items per bead (plan-reviewer items excluded): median 2.0, max 9; beads with none: 7 of 24
# judgment items in total: 93; machine items in total: 189
# beads whose change adds or widens a config key: 8 of 24
# beads carrying each judgment item:
#   CFG-11 [reviewer]: 8
#   CFG-3 [reviewer]: 1
#   CFG-6 [reviewer]: 8
#   CFG-7 [reviewer]: 8
#   INT-4 [plan-reviewer]: 12
#   INT-6 [reviewer]: 0
#   INV-4 [reviewer]: 12
#   INV-6 [reviewer]: 4
#   RAT-draft-1 [reviewer]: 0
#   REV-draft-1 [independent-reviewer]: 7
#   REV-draft-2 [reviewer]: 11
#   TRU-3 [reviewer]: 4
#   TRU-4 [reviewer]: 4
#   TRU-6 [plan-reviewer]: 14
```

## 2026-12-21 (Pacific), ADR scope only

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py load --scope-only
# bead merges with committer date in [2026-12-21T08:00:00Z, 2026-12-22T08:00:00Z): 24; ADR scope only
# beads: 24; judgment items per bead: median 5.5, max 11
# beads with no judgment item: 7 of 24
# change-review items per bead (plan-reviewer items excluded): median 4.0, max 9; beads with none: 7 of 24
# judgment items in total: 120; machine items in total: 189
# beads carrying each judgment item:
#   CFG-11 [reviewer]: 10
#   CFG-3 [reviewer]: 1
#   CFG-6 [reviewer]: 10
#   CFG-7 [reviewer]: 12
#   INT-4 [plan-reviewer]: 12
#   INT-6 [reviewer]: 0
#   INV-4 [reviewer]: 12
#   INV-6 [reviewer]: 14
#   RAT-draft-1 [reviewer]: 0
#   REV-draft-1 [independent-reviewer]: 7
#   REV-draft-2 [reviewer]: 11
#   TRU-3 [reviewer]: 13
#   TRU-4 [reviewer]: 4
#   TRU-6 [plan-reviewer]: 14
```

## 2026-12-21 (Pacific), detectors, the 3 retired generated files dropped

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py load --retired-gone
# bead merges with committer date in [2026-12-21T08:00:00Z, 2026-12-22T08:00:00Z): 24; ADR scope narrowed by the registry's detectors; the 3 retired generated files dropped
# beads: 24; judgment items per bead: median 3.5, max 11
# beads with no judgment item: 7 of 24
# change-review items per bead (plan-reviewer items excluded): median 2.0, max 9; beads with none: 7 of 24
# judgment items in total: 87; machine items in total: 189
# beads whose change adds or widens a config key: 8 of 24
# beads carrying each judgment item:
#   CFG-11 [reviewer]: 8
#   CFG-3 [reviewer]: 1
#   CFG-6 [reviewer]: 8
#   CFG-7 [reviewer]: 8
#   INT-4 [plan-reviewer]: 12
#   INT-6 [reviewer]: 0
#   INV-4 [reviewer]: 6
#   INV-6 [reviewer]: 4
#   RAT-draft-1 [reviewer]: 0
#   REV-draft-1 [independent-reviewer]: 7
#   REV-draft-2 [reviewer]: 11
#   TRU-3 [reviewer]: 4
#   TRU-4 [reviewer]: 4
#   TRU-6 [plan-reviewer]: 14
```

## 2026-12-01 to 2026-12-21 (Pacific), with the registry's detectors

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py load --after 2026-12-01T08:00:00Z
# bead merges with committer date in [2026-12-01T08:00:00Z, 2026-12-22T08:00:00Z): 492; ADR scope narrowed by the registry's detectors
# beads: 492; judgment items per bead: median 1.0, max 13
# beads with no judgment item: 181 of 492
# change-review items per bead (plan-reviewer items excluded): median 1.0, max 11; beads with none: 204 of 492
# judgment items in total: 1101; machine items in total: 2800
# beads whose change adds or widens a config key: 48 of 492
# beads carrying each judgment item:
#   CFG-11 [reviewer]: 48
#   CFG-3 [reviewer]: 19
#   CFG-6 [reviewer]: 48
#   CFG-7 [reviewer]: 48
#   INT-4 [plan-reviewer]: 141
#   INT-6 [reviewer]: 21
#   INV-4 [reviewer]: 145
#   INV-6 [reviewer]: 45
#   RAT-draft-1 [reviewer]: 0
#   REV-draft-1 [independent-reviewer]: 84
#   REV-draft-2 [reviewer]: 158
#   TRU-3 [reviewer]: 40
#   TRU-4 [reviewer]: 59
#   TRU-6 [plan-reviewer]: 245
```

## 2026-12-01 to 2026-12-21 (Pacific), ADR scope only

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py load --after 2026-12-01T08:00:00Z --scope-only
# bead merges with committer date in [2026-12-01T08:00:00Z, 2026-12-22T08:00:00Z): 492; ADR scope only
# beads: 492; judgment items per bead: median 2.0, max 13
# beads with no judgment item: 116 of 492
# change-review items per bead (plan-reviewer items excluded): median 1.0, max 11; beads with none: 119 of 492
# judgment items in total: 1463; machine items in total: 2800
# beads carrying each judgment item:
#   CFG-11 [reviewer]: 64
#   CFG-3 [reviewer]: 19
#   CFG-6 [reviewer]: 74
#   CFG-7 [reviewer]: 94
#   INT-4 [plan-reviewer]: 141
#   INT-6 [reviewer]: 21
#   INV-4 [reviewer]: 145
#   INV-6 [reviewer]: 261
#   RAT-draft-1 [reviewer]: 0
#   REV-draft-1 [independent-reviewer]: 84
#   REV-draft-2 [reviewer]: 158
#   TRU-3 [reviewer]: 98
#   TRU-4 [reviewer]: 59
#   TRU-6 [plan-reviewer]: 245
```

## 2026-12-01 to 2026-12-21 (Pacific), detectors, the 3 retired files dropped

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py load --after 2026-12-01T08:00:00Z --retired-gone
# bead merges with committer date in [2026-12-01T08:00:00Z, 2026-12-22T08:00:00Z): 492; ADR scope narrowed by the registry's detectors; the 3 retired generated files dropped
# beads: 492; judgment items per bead: median 1.0, max 13
# beads with no judgment item: 183 of 492
# change-review items per bead (plan-reviewer items excluded): median 1.0, max 11; beads with none: 213 of 492
# judgment items in total: 1051; machine items in total: 2779
# beads whose change adds or widens a config key: 48 of 492
# beads carrying each judgment item:
#   CFG-11 [reviewer]: 48
#   CFG-3 [reviewer]: 19
#   CFG-6 [reviewer]: 48
#   CFG-7 [reviewer]: 48
#   INT-4 [plan-reviewer]: 141
#   INT-6 [reviewer]: 21
#   INV-4 [reviewer]: 101
#   INV-6 [reviewer]: 45
#   RAT-draft-1 [reviewer]: 0
#   REV-draft-1 [independent-reviewer]: 84
#   REV-draft-2 [reviewer]: 158
#   TRU-3 [reviewer]: 40
#   TRU-4 [reviewer]: 59
#   TRU-6 [plan-reviewer]: 239
```
