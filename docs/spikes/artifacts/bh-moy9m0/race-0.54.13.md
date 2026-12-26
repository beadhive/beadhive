# Output of [`race.py`](race.py) with the installed `bh` 0.54.13

~~~text
=== A bounce lands inside approve
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
--- paused before: bd gate resolve
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✓ Gate resolved: lb-wdyf
  Reason: changes requested by rev/other: planted: fix it
✓ Set review = changes-requested on lb-fyc0
  Previous: pending
  Event: lb-fyc0.2
✓ bounced lb-fyc0 (review=changes-requested) as rev/other — developer picks it up with `bh work resume lb-fyc0`
  inner exit status: 0
--- resumed
✓ Gate resolved: lb-wdyf
  Reason: approved by disp/rev
✓ Set review = approved on lb-fyc0
  Previous: changes-requested
  Event: lb-fyc0.3
✓ approved lb-fyc0: resolved review gate(s) lb-wdyf as disp/rev
  outer exit status: 0
  final labels: ['review:approved']  status: in_progress
  gate: closed  close reason: changes requested by rev/other: planted: fix it
=== B approve lands inside bounce
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
--- paused before: bd gate resolve
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✓ Gate resolved: lb-830w
  Reason: approved by disp/rev
✓ approved lb-sjkl: resolved review gate(s) lb-830w as disp/rev
  inner exit status: 0
--- resumed
✓ Gate resolved: lb-830w
  Reason: changes requested by rev/other: planted: fix it
✓ Set review = changes-requested on lb-sjkl
  Event: lb-sjkl.2
✓ bounced lb-sjkl (review=changes-requested) as rev/other — developer picks it up with `bh work resume lb-sjkl`
  outer exit status: 0
  final labels: ['review:changes-requested']  status: in_progress
  gate: closed  close reason: approved by disp/rev
=== C bounce then approve
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✓ Gate resolved: lb-70st
  Reason: changes requested by rev/other: planted: fix it
✓ Set review = changes-requested on lb-qi5s
  Previous: pending
  Event: lb-qi5s.2
✓ bounced lb-qi5s (review=changes-requested) as rev/other — developer picks it up with `bh work resume lb-qi5s`
  bounce exit status: 0
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✗ no open review gate for lb-qi5s — nothing to approve
  approve exit status: 1
  final labels: ['review:changes-requested']  status: in_progress
  gate: closed  close reason: changes requested by rev/other: planted: fix it
=== D approve then bounce
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✓ Gate resolved: lb-xx8f
  Reason: approved by disp/rev
✓ approved lb-4fu5: resolved review gate(s) lb-xx8f as disp/rev
  approve exit status: 0
⚠ state unpublished since 2026-12-26T00:51:28+00:00 (flush pending)
✓ Set review = changes-requested on lb-4fu5
  Event: lb-4fu5.2
⚠ lb-4fu5: no open review gate to resolve — recording the bounce anyway
✓ bounced lb-4fu5 (review=changes-requested) as rev/other — developer picks it up with `bh work resume lb-4fu5`
  bounce exit status: 0
  final labels: ['review:changes-requested']  status: in_progress
  gate: closed  close reason: approved by disp/rev
=== E bd gate resolve on an already closed gate
✓ Gate resolved: lb-1ban
  Reason: first
  first exit status: 0
✓ Gate resolved: lb-1ban
  Reason: second
  second exit status: 0
  final labels: ['review:pending']  status: in_progress
  gate: closed  close reason: first
~~~
