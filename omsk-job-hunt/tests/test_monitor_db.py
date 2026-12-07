import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

from jobhunt.db import DB


def test_monitor_restart_preserves_cursor_and_alert_claims(tmp_path):
    path = tmp_path / "monitor.db"
    with closing(DB(path)) as db:
        assert db.monitor_add("channel", -100, None, 10, limit=2) == "added"
        activation = db.monitor_sources()[0]["activation_id"]
        assert db.monitor_advance(activation, -100, 11, matched=True)
        assert not db.monitor_advance(activation, -100, 12, matched=False)

    with closing(DB(path)) as db:
        row, = db.monitor_sources()
        assert isinstance(row, sqlite3.Row)
        assert dict(row) == {
            "label": "channel", "peer_id": -100, "post_id": None,
            "cursor": 12, "activation_id": activation,
        }
        assert not db.monitor_advance(activation, -100, 12, matched=True)
        assert db.monitor_add("thread", -100, 3, 10, limit=2) == "added"
        thread = db.monitor_sources()[1]["activation_id"]
        assert not db.monitor_advance(thread, -100, 11, matched=True)
        # An unmatched message advanced one cursor but did not claim an alert.
        assert db.monitor_advance(thread, -100, 12, matched=True)


def test_monitor_deduplicates_aliases_by_peer_and_post():
    with closing(DB(":memory:")) as db:
        assert db.monitor_add("channel", -100, None, 10, limit=5) == "added"
        assert db.monitor_add("channel-alias", -100, None, 20, limit=5) == "exists"
        assert db.monitor_add("thread", -100, 3, 11, limit=5) == "added"
        assert db.monitor_add("thread-alias", -100, 3, 20, limit=5) == "exists"
        assert db.monitor_add("other-thread", -100, 4, 12, limit=5) == "added"
        assert db.monitor_add("other-channel", -200, 3, 13, limit=5) == "added"
        assert db.monitor_add("channel", -300, None, 20, limit=5) == "exists"
        assert [(row["label"], row["cursor"]) for row in db.monitor_sources()] == [
            ("channel", 10), ("thread", 11), ("other-thread", 12), ("other-channel", 13),
        ]


def test_monitor_overlapping_sources_claim_once_across_connections(tmp_path):
    path = tmp_path / "monitor.db"
    with closing(DB(path)) as db:
        assert db.monitor_add("channel", -100, None, 10, limit=3) == "added"
        assert db.monitor_add("thread", -100, 3, 10, limit=3) == "added"
        assert db.monitor_add("other-peer", -200, None, 10, limit=3) == "added"
        channel, thread, other = db.monitor_sources()
        ready = Barrier(2)

        def advance(activation_id):
            with closing(DB(path)) as worker_db:
                ready.wait(timeout=10)
                return worker_db.monitor_advance(activation_id, -100, 11, matched=True)

        with ThreadPoolExecutor(max_workers=2) as workers:
            claims = list(workers.map(advance, (channel["activation_id"], thread["activation_id"])))
        assert sorted(claims) == [False, True]
        assert [row["cursor"] for row in db.monitor_sources()] == [11, 11, 10]
        assert db.monitor_advance(other["activation_id"], -200, 11, matched=True)


def test_monitor_remove_and_readd_rejects_stale_activation(tmp_path):
    path = tmp_path / "monitor.db"
    with closing(DB(path)) as db:
        assert db.monitor_add("channel", -100, None, 10, limit=1) == "added"
        old = db.monitor_sources()[0]["activation_id"]
        assert db.monitor_active(old)
        assert db.monitor_advance(old, -100, 11, matched=True)
        assert db.monitor_remove("channel")
        assert not db.monitor_remove("channel")
        assert not db.monitor_active(old)
        assert db.monitor_sources() == []

    with closing(DB(path)) as db:
        assert db.monitor_add("channel", -100, None, 10, limit=1) == "added"
        new = db.monitor_sources()[0]["activation_id"]
        assert new != old
        assert not db.monitor_active(old)
        assert db.monitor_active(new)
        assert not db.monitor_advance(old, -100, 12, matched=True)
        assert not db.monitor_advance(new, -200, 12, matched=True)
        assert not db.monitor_advance(new, -100, 9, matched=True)
        assert db.monitor_sources()[0]["cursor"] == 10
        assert not db.monitor_advance(new, -100, 11, matched=True)
        assert db.monitor_advance(new, -100, 12, matched=True)


def test_monitor_source_limit_counts_only_active_sources():
    with closing(DB(":memory:")) as db:
        assert db.monitor_add("first", -100, None, 0, limit=0) == "full"
        assert db.monitor_add("first", -100, None, 0, limit=1) == "added"
        assert db.monitor_add("alias", -100, None, 0, limit=1) == "exists"
        assert db.monitor_add("second", -200, None, 0, limit=1) == "full"
        assert db.monitor_remove("first")
        assert db.monitor_add("second", -200, None, 0, limit=1) == "added"
        assert [row["label"] for row in db.monitor_sources()] == ["second"]
