# Spike bh-qiehr2: review-gate resolutions on 2026-12-21 (Pacific)

Generated 2026-12-22T12:27Z by `make_results.py`. Read from hive `bh` through `bh bd` (read verbs
only).

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/self_review_inventory.py
# window: closed_at in [2026-12-21T08:00:00Z, 2026-12-22T08:00:00Z)
gate | bead | sha | closed_at | verb | submitter | assignee | resolver | named rev/ | today | named
bh-sp2w0u | bh-rcpr76.4 | cef218cdf | 2026-12-21T18:10:40Z | approve | dev/ledger | dev/ledger | rev/ledger-r | - | - | -
bh-ujes0q | bh-rcpr76.5 | 5ef87c0da | 2026-12-21T19:34:28Z | approve | dev/ledger2 | dev/ledger2 | rev/ledger2-r | - | - | -
bh-t4ld6t | bh-00n4zk.3 | b2adf02e8 | 2026-12-21T21:46:51Z | approve | dev/lc-rec | dev/lc-rec | rev/lc-6 | - | - | -
bh-jig9y4 | bh-jur4jg.3 | fb221b19b | 2026-12-21T21:47:14Z | approve | dev/reconcile | dev/reconcile | disp/jur4jg | - | - | -
bh-hn8baa | bh-envkyx | 3fc93d7cf | 2026-12-21T22:09:56Z | bounce | dev/lc-leg | dev/lc-leg | rev/lc-7 | - | - | -
bh-1fkrb3 | bh-envkyx | c496328fc | 2026-12-21T22:20:51Z | approve | dev/lc-leg | dev/lc-leg | rev/lc-9 | - | - | -
bh-uxh36d | bh-yorvtd | 13aba297d | 2026-12-21T22:31:07Z | bounce | dev/lc-rb | dev/lc-rb | rev/lc-10 | - | - | -
bh-ggdspk | bh-yorvtd | e0a2de186 | 2026-12-21T22:36:46Z | approve | dev/lc-rb | dev/lc-rb | rev/lc-11 | - | - | -
bh-0q4ts0 | bh-jur4jg.4 | 51b5aed2c | 2026-12-22T01:31:02Z | approve | dev/guardfix | dev/guardfix | rev/jur4jg | - | - | -
bh-vwgpn7 | bh-00n4zk.4 | 7eb970f2e | 2026-12-22T01:45:45Z | approve | dev/lc-fix | dev/lc-fix | disp/lc | - | - | -
bh-c3dfvc | bh-7yqvzp | f2e19cf22 | 2026-12-22T01:52:59Z | bounce | dev/ecvn5w | dev/ecvn5w | rev/ecvn5w | - | COLLIDE | -
bh-xg6jv1 | bh-x66bre | 5d0aa8ba0 | 2026-12-22T01:56:05Z | bounce | dev/d1 | dev/d1 | disp/d1 | - | COLLIDE | -
bh-d23i0t | bh-x66bre | 3afe3df7e | 2026-12-22T02:07:27Z | approve | dev/d1 | dev/d1 | disp/d1 | - | COLLIDE | -
bh-5shct5 | bh-00n4zk.5 | 386b9f435 | 2026-12-22T02:11:00Z | approve | dev/lc-fix | dev/lc-fix | rev/lc | - | - | -
bh-3dsboy | bh-7yqvzp | 645de1c6a | 2026-12-22T02:22:33Z | approve | dev/ecvn5w | dev/ecvn5w | rev/ecvn5w | - | COLLIDE | -
bh-4rqarm | bh-k4g7z0 | 991d43078 | 2026-12-22T02:51:28Z | approve | dev/qx1 | dev/qx1 | rev/qx | - | - | -
bh-5i987j | bh-ecvn5w.4 | 5d0c08387 | 2026-12-22T03:04:46Z | approve | dev/recon1 | dev/recon1 | rev/zk9 | - | - | -
bh-wurg6x | bh-ecvn5w.5 | 55763b83c | 2026-12-22T03:35:42Z | approve | dev/fx5 | dev/fx5 | rev/qm7 | - | - | -
bh-d2eqea | bh-y6kiac | 2a6e071ce | 2026-12-22T05:14:29Z | approve | dev/inv | dev/inv | rev/inv | - | COLLIDE | -
bh-7mvgvg | bh-qxzifj.3 | 75bbbbd35 | 2026-12-22T05:16:35Z | approve | dev/qx2 | dev/qx2 | rev/qx9 | - | - | -
bh-p4fw14 | bh-00n4zk.6 | a3ef9ba0c | 2026-12-22T05:32:07Z | approve | dev/lc-fix | dev/lc-fix | rev/lc | - | - | -
bh-22e3ys | bh-pxwg1m | 94f423701 | 2026-12-22T05:50:29Z | approve | dev/perf1 | dev/perf1 | rev/perf | - | - | -
bh-r7fv5m | bh-qxzifj.4 | c2b22958a | 2026-12-22T05:57:03Z | approve | dev/qx3 | dev/qx3 | rev/qx10 | - | - | -
bh-3a6h9g | bh-qxzifj.5 | 3bcfa191b | 2026-12-22T06:09:50Z | approve | dev/qx4 | dev/qx4 | rev/qx11 | - | - | -
bh-rdp5a3 | bh-pragwl | 11460fae8 | 2026-12-22T06:10:43Z | approve | dev/mech | dev/mech | rev/mech | - | COLLIDE | -
bh-r9cr7b | bh-rn5oyv | 6a5284b8f | 2026-12-22T06:11:43Z | approve | dev/perf2 | dev/perf2 | rev/perf | - | - | -
bh-q3y2m6 | bh-vzvy5c | f352551be | 2026-12-22T06:20:59Z | approve | dev/adr | dev/adr | rev/adr | - | COLLIDE | -
bh-4j56uc | bh-xx29pj | bf655744a | 2026-12-22T07:20:46Z | bounce | dev/perf3 | dev/perf3 | rev/perf2 | - | - | -
bh-pi8g9e | bh-b2uvm1 | 0924396d1 | 2026-12-22T07:55:18Z | bounce | dev/docsa | dev/docsa | rev/auditq | - | - | -
bh-ywiqdo | bh-xx29pj | 4bce2f647 | 2026-12-22T07:56:50Z | approve | dev/perf3 | dev/perf3 | rev/perf2 | - | - | -

# review-gate resolutions: 30 (24 approve, 6 bounce)
# approvals by a rev/ seat: 21
# approvals relayed by another seat: 3 {'disp': 3}
# approvals the guard sees as self-review (today's rule): 5
#   bh-x66bre: disp/d1 approved dev/d1's bead
#   bh-7yqvzp: rev/ecvn5w approved dev/ecvn5w's bead
#   bh-y6kiac: rev/inv approved dev/inv's bead
#   bh-pragwl: rev/mech approved dev/mech's bead
#   bh-vzvy5c: rev/adr approved dev/adr's bead
# resolutions whose named reviewer shares the assignee's handle: 0
# approvals by the assignee's exact seat: 0
```
