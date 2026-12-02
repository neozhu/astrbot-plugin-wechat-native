import sqlite3
from datetime import datetime, timedelta

from conftest import module


def test_statistics_deduplicate_and_preserve_outcomes_across_days(tmp_path, monkeypatch):
    state_module = module("state")
    now = datetime.now().astimezone()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(state_module, "datetime", Clock, raising=False)
    path = tmp_path / "state.sqlite3"
    state = state_module.StateStore(path)
    try:
        assert state.accept("1", "m1", "p", "1", "queued")
        assert not state.accept("2", "m1", "p", "1", "queued")
        state.mark_message("m1", "replied")
        state.mark_message("m1", "replied")
        state.accept("3", "m2", "p", "2", "queued")
        state.mark_message("m2", "replied")
        state.mark_message("m2", "failed")
        state.accept("4", "m3", "p", "3", "failed")
        state.accept("5", "m4", "p", "4", "queued")
        state.accept("6", "outgoing", "p", "5", "ignored", received=False)
        first_day = now.date().isoformat()
        now += timedelta(days=1)
        state.accept("7", "m5", "p", "6", "ignored")
        result = state_module.read_statistics(path)
        assert len(result["days"]) == 7
        previous = result["days"][-2]
        assert previous == {
            "date": first_day,
            "received": 4,
            "replied": 1,
            "failed": 1,
            "partial": 1,
        }
        assert result["today"]["received"] == 1
        assert result["pending_review"] == 1
        assert state.message_status("m4") == "queued", "panel must not run startup recovery"
        assert result["days"][0]["received"] is None
    finally:
        state.close()
    state = state_module.StateStore(path)
    try:
        result = state_module.read_statistics(path)
        assert result["days"][-2]["received"] == 4
        assert result["days"][-2]["replied"] == 1
        assert result["pending_review"] == 2
    finally:
        state.close()


def test_statistics_missing_legacy_and_independent_journals(tmp_path):
    state_module = module("state")
    missing = tmp_path / "missing.sqlite3"
    assert state_module.read_statistics(missing)["available"] is False
    assert not missing.exists()
    legacy = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(legacy) as db:
        db.execute("CREATE TABLE messages (id TEXT PRIMARY KEY, status TEXT)")
        db.execute("INSERT INTO messages VALUES ('old', 'queued')")
    before = legacy.read_bytes()
    assert state_module.read_statistics(legacy)["available"] is False
    assert legacy.read_bytes() == before
    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not a sqlite database")
    unavailable = state_module.read_statistics(corrupt)
    assert unavailable["available"] is False
    assert unavailable["reason"] == "无法读取统计，请检查机器人状态库是否可用"
    assert corrupt.read_bytes() == b"not a sqlite database"
    a = state_module.StateStore(tmp_path / "a.sqlite3")
    b = state_module.StateStore(tmp_path / "b.sqlite3")
    try:
        a.accept("1", "same-id", "p", "1", "replied")
        assert state_module.read_statistics(tmp_path / "a.sqlite3")["today"]["received"] == 1
        assert state_module.read_statistics(tmp_path / "b.sqlite3")["today"]["received"] == 0
    finally:
        a.close()
        b.close()


def test_upgrade_keeps_old_messages_out_of_new_daily_totals(tmp_path):
    state_module = module("state")
    path = tmp_path / "state.sqlite3"
    state = state_module.StateStore(path)
    state.accept("1", "old", "p", "1", "replied")
    state.db.execute("DROP TABLE message_days")
    state.db.execute("DELETE FROM settings WHERE key='statistics_since'")
    state.db.commit()
    state.close()
    state = state_module.StateStore(path)
    try:
        assert state_module.read_statistics(path)["today"]["received"] == 0
        assert not state.accept("2", "old", "p", "1", "replied")
        state.accept("3", "new", "p", "2", "ignored")
        result = state_module.read_statistics(path)
        assert result["today"]["received"] == 1
        assert result["today"]["replied"] == 0
    finally:
        state.close()


def test_range_days_thread_ranking_split_and_legacy_db(tmp_path, monkeypatch):
    state_module = module("state")
    base = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
    current = base - timedelta(days=15)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current

    monkeypatch.setattr(state_module, "datetime", Clock, raising=False)
    path = tmp_path / "state.sqlite3"
    state = state_module.StateStore(path)
    try:
        # 15 days ago: visible in 30d window only
        assert state.accept("1", "old_g1", "g1@chatroom", "s1", "replied")
        current = base - timedelta(days=3)
        # 3 days ago: visible in 7d and 30d windows
        assert state.accept("2", "d3_g1_1", "g1@chatroom", "s2", "ignored")
        assert state.accept("3", "d3_g1_2", "g1@chatroom", "s3", "replied")
        assert state.accept("4", "d3_p1", "wxid_alice", "s4", "failed")
        current = base
        # Today: visible in 1d, 7d, 30d windows
        assert state.accept("5", "t_g2_1", "g2@chatroom", "s5", "ignored")
        assert state.accept("6", "t_g2_2", "g2@chatroom", "s6", "queued")
        assert state.accept("7", "t_p1", "wxid_alice", "s7", "replied")
        assert state.accept("8", "out_only", "g2@chatroom", "s8", "ignored", received=False)
        state.mark_message("t_g2_2", "needs_review")

        day1 = state_module.read_statistics(path, range_days=1)
        assert day1["range_days"] == 1
        assert day1["summary"] == {
            "received": 3,
            "replied": 1,
            "failed": 0,
            "partial": 0,
            "pending_review": 1,
            "group_received": 2,
            "private_received": 1,
            "group_replied": 0,
            "private_replied": 1,
            "active_threads": 2,
            "active_groups": 1,
            "active_privates": 1,
        }
        assert [t["thread"] for t in day1["threads"]] == ["g2@chatroom", "wxid_alice"]
        assert day1["threads"][0]["pending_review"] == 1
        assert day1["threads"][0]["admitted"] == 1

        day7 = state_module.read_statistics(path, range_days=7)
        assert day7["summary"]["received"] == 6
        assert day7["summary"]["active_threads"] == 3
        assert day7["summary"]["active_groups"] == 2
        assert day7["summary"]["active_privates"] == 1
        by_thread = {t["thread"]: t for t in day7["threads"]}
        assert by_thread["g1@chatroom"]["received"] == 2
        assert by_thread["g1@chatroom"]["replied"] == 1
        assert by_thread["g1@chatroom"]["kind"] == "group"
        assert len(by_thread["g1@chatroom"]["spark"]) == 7
        assert isinstance(by_thread["g1@chatroom"]["last_active_at"], float)
        assert by_thread["wxid_alice"]["kind"] == "private"
        assert by_thread["wxid_alice"]["failed"] == 1

        day30 = state_module.read_statistics(path, range_days=30)
        assert day30["summary"]["received"] == 7
        assert day30["daily_split"][-1]["group_received"] == 2
        assert day30["daily_split"][-1]["private_received"] == 1
        assert day30["daily_split"][-1]["private_replied"] == 1

        # Legacy DB without thread_activity table still reads cleanly.
        state.db.execute("DROP TABLE thread_activity")
        state.db.commit()
        legacy_ok = state_module.read_statistics(path, range_days=7)
        assert legacy_ok["available"] is True
        assert all(t["last_active_at"] is None for t in legacy_ok["threads"])
    finally:
        state.close()
