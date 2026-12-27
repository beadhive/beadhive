# Output of [`race.py`](race.py) with the `bh-yhopnq` source

~~~text
=== A bounce lands inside approve
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
--- paused before: bd gate resolve
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✓ Gate resolved: lb-hq02
  Reason: changes requested by rev/other: planted: fix it
✓ Set review = changes-requested on lb-k42e
  Previous: pending
  Event: lb-k42e.2
✓ bounced lb-k42e (review=changes-requested) as rev/other — developer picks it up with `bh work resume lb-k42e`
  inner exit status: 0
--- resumed
✓ Gate resolved: lb-hq02
  Reason: approved by disp/rev
✓ Set review = approved on lb-k42e
  Previous: changes-requested
  Event: lb-k42e.3
✓ approved lb-k42e: resolved review gate(s) lb-hq02 as disp/rev
  outer exit status: 0
  final labels: ['review:approved']  status: in_progress
  gate: closed  close reason: changes requested by rev/other: planted: fix it
=== B approve lands inside bounce
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
--- paused before: bd gate resolve
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✓ Gate resolved: lb-0gfj
  Reason: approved by disp/rev
✓ approved lb-uelp: resolved review gate(s) lb-0gfj as disp/rev
  inner exit status: 0
--- resumed
✓ Gate resolved: lb-0gfj
  Reason: changes requested by rev/other: planted: fix it
✓ Set review = changes-requested on lb-uelp
  Event: lb-uelp.2
✓ bounced lb-uelp (review=changes-requested) as rev/other — developer picks it up with `bh work resume lb-uelp`
  outer exit status: 0
  final labels: ['review:changes-requested']  status: in_progress
  gate: closed  close reason: approved by disp/rev
=== C bounce then approve
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✓ Gate resolved: lb-ztcq
  Reason: changes requested by rev/other: planted: fix it
✓ Set review = changes-requested on lb-dz5x
  Previous: pending
  Event: lb-dz5x.2
✓ bounced lb-dz5x (review=changes-requested) as rev/other — developer picks it up with `bh work resume lb-dz5x`
  bounce exit status: 0
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✗ no open review gate for lb-dz5x — nothing to approve
  approve exit status: 1
  final labels: ['review:changes-requested']  status: in_progress
  gate: closed  close reason: changes requested by rev/other: planted: fix it
=== D approve then bounce
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✓ Gate resolved: lb-g8kf
  Reason: approved by disp/rev
✓ approved lb-nw1e: resolved review gate(s) lb-g8kf as disp/rev
  approve exit status: 0
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✓ Set review = changes-requested on lb-nw1e
  Event: lb-nw1e.2
⚠ lb-nw1e: no open review gate to resolve — recording the bounce anyway
✓ bounced lb-nw1e (review=changes-requested) as rev/other — developer picks it up with `bh work resume lb-nw1e`
  bounce exit status: 0
  final labels: ['review:changes-requested']  status: in_progress
  gate: closed  close reason: approved by disp/rev
=== E bd gate resolve on an already closed gate
✓ Gate resolved: lb-17tm
  Reason: first
  first exit status: 0
✓ Gate resolved: lb-17tm
  Reason: second
  second exit status: 0
  final labels: ['review:pending']  status: in_progress
  gate: closed  close reason: first
~~~
