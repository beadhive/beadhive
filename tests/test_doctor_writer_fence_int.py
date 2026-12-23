"""``bh doctor``'s writer-fence section on planted cut-over hives (bh-6kjvwd).

* Dolt CLI hives (the ``test_fence_data_int`` fixtures): clones of one adopted ``file://``
  remote under a scratch workspace root. The fanned-out section reads each hive's store a fixed
  number of times and fetches its remote once, so N and 2N hives cost exactly 1x and 2x; its
  rows equal the old one-hive-at-a-time loop's.
* A server-mode bd frame (the ``test_fence_cutover_int`` fixtures): the status a
  :func:`beadhive.fence_data.read_only` node reads is the one the plain node reads, with every
  query through ``bd --readonly sql``.

Every assertion counts calls; none depends on elapsed time.
"""

from __future__ import annotations

import shutil
import threading
from collections import Counter
from pathlib import Path

import pytest

from beadhive import doctor, host_adopt
from beadhive import fence_cutover as fc
from beadhive import fence_data as fd
from beadhive import writer_adopt as wa
from harness.writer_fencing import BD_SERVER
from test_fence_cutover_int import _HQ, _cutover, _legacy_state
from test_fence_cutover_int import _node as _frame_node
from test_fence_data_int import _clone, _node, _Placement, _repo

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        shutil.which("bd") is None or shutil.which("dolt") is None, reason="bd/dolt not installed"
    ),
]

#: Planted hives: 2N of them, the first N read alone.
_N = 2


@pytest.fixture
def planted(tmp_path, monkeypatch):
    """2N cut-over hives under ``<tmp>/ws/gh/fx/h<i>``: ``a`` founds at epoch 1, ``b`` adopts
    at epoch 2 and publishes, and each hive is a fresh clone of that remote."""
    url = f"file://{tmp_path / 'remote'}"
    a = _repo(tmp_path, "a")
    node_a = _node(a)
    node_a.install("a", 1)
    node_a.provision_ident("a")
    a.ok("remote", "add", "origin", url)
    a.ok("push", "origin", "main")
    b = _clone(tmp_path, "b", url)
    node_b = _node(b)
    node_b.provision_ident("b")
    assert wa.run_step2(node_b, _Placement("b", 2), prefix="fx", frame="b", epoch=2).landed
    root = tmp_path / "ws"
    nodes, entries = {}, []
    for i in range(2 * _N):
        repo = _clone(root / "gh" / "fx", f"h{i}", url)
        nodes[repo.dir] = _node(repo)
        entries.append({"provider": "gh", "org": "fx", "repo": f"h{i}", "prefix": f"fx{i}"})
    monkeypatch.setattr(doctor, "workspace_root", lambda: root)
    monkeypatch.setattr(host_adopt, "fence_data_for", lambda prefix, path: nodes[Path(path)])
    monkeypatch.setattr(doctor.guard, "primary_state", lambda **kw: None)
    return entries


@pytest.fixture
def counted(monkeypatch):
    """``(store, "query" | "fetch") -> calls`` over every Dolt CLI engine."""
    calls: Counter = Counter()
    lock = threading.Lock()
    query, fetch = fd.DoltCliEngine.query, fd.DoltCliEngine.fetch

    def counting(kind, real):
        def call(self, *args):
            with lock:
                calls[(self.store.name, kind)] += 1
            return real(self, *args)

        return call

    monkeypatch.setattr(fd.DoltCliEngine, "query", counting("query", query))
    monkeypatch.setattr(fd.DoltCliEngine, "fetch", counting("fetch", fetch))
    return calls


def _section(entries) -> list[dict]:
    doctor._fence_status_cache.clear()
    return doctor._data_writer_fence({"managed_repos": entries})


def test_n_and_2n_hives_cost_one_and_two_times_and_each_hive_one_fetch(planted, counted):
    rows = {}
    per_hive = {}
    for hives in (_N, 2 * _N):
        counted.clear()
        rows[hives] = _section(planted[:hives])
        stores = {store for store, _ in counted}
        per_hive[hives] = {
            kind: {counted[(store, kind)] for store in stores} for kind in ("query", "fetch")
        }
        assert stores == {f"h{i}" for i in range(hives)}
    assert per_hive[_N] == per_hive[2 * _N]  # a fixed cost per hive, whatever the fleet size
    assert per_hive[_N]["fetch"] == {1}  # one remote read per hive
    (queries,) = per_hive[_N]["query"]
    assert sum(counted.values()) == 2 * _N * (queries + 1)
    assert [r["hive"] for r in rows[2 * _N]] == [f"fx{i}" for i in range(2 * _N)]
    assert all(r["cut_over"] and r["epoch"] == 2 for r in rows[2 * _N])


def test_the_section_equals_the_one_hive_at_a_time_loop(planted, monkeypatch):
    monkeypatch.setattr(doctor, "_FENCE_WORKERS", 1)
    sequential = _section(planted)
    monkeypatch.setattr(doctor, "_FENCE_WORKERS", len(planted))
    assert _section(planted) == sequential
    assert len(sequential) == len(planted)


@pytest.mark.dolt_server
def test_a_read_only_node_reads_the_same_status_through_bd_readonly(rewound_cluster, monkeypatch):
    cluster = rewound_cluster([("a", BD_SERVER)])
    a = cluster["a"]
    _legacy_state(cluster)
    a.create_issue("pre-cutover").check()
    a.push().check()
    assert _cutover(cluster, a).audit.ok
    sent: list[list[str]] = []
    run = fd.run

    def recorded(cmd, **kw):
        sent.append(list(cmd))
        return run(cmd, **kw)

    monkeypatch.setattr(fd, "run", recorded)
    status = {}
    calls = {}
    for name, node in (("plain", _frame_node(a)), ("read_only", fd.read_only(_frame_node(a)))):
        sent.clear()
        status[name] = fc.status(node, prefix="fx", placement=_HQ(cluster).read()).as_dict()
        calls[name] = Counter(
            "fetch" if "DOLT_FETCH" in c[-1] else c[3] for c in sent if c[0] == "bd"
        )
    assert status["read_only"] == status["plain"]
    assert status["plain"]["cut_over"] and status["plain"]["findings"] == []
    reads = calls["plain"]["sql"]
    assert calls == {
        "plain": Counter(fetch=1, sql=reads),
        "read_only": Counter({"fetch": 1, "--readonly": reads}),
    }
