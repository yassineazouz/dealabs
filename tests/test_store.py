import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from dealabs_mcp.errors import StoreError
from dealabs_mcp.models import Criteria, Deal
from dealabs_mcp.store import RETENTION, DealStore, default_path

NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
EVER = datetime(2000, 1, 1, tzinfo=timezone.utc)


def deal(id="1", title="Écran", **fields):
    url = f"https://www.dealabs.com/bons-plans/x-{id}"
    return Deal(id=id, kind="deal", title=title, url=url, **fields)


def test_round_trip_without_the_summary(store):
    original = deal(
        merchant="Fnac", price=99.9, expires_at=NOW, expired=False, temperature=12, summary="long"
    )
    assert store.record([original], NOW) == 1
    [found] = store.search(EVER)
    assert found.first_seen == found.last_seen == NOW
    fields = set(Deal.model_fields) - {"summary", "last_seen"}
    assert found.model_dump(include=fields) == original.model_dump(include=fields)
    assert found.summary is None
    assert b"long" not in store.path.read_bytes()


def test_update_keeps_first_seen(store):
    later = NOW + timedelta(hours=1)
    store.record([deal(price=10)], NOW)
    assert store.record([deal(title="Nouveau", price=10), deal("2")], later) == 1
    found = {d.id: d for d in store.search(EVER)}
    assert (found["1"].title, found["1"].first_seen, found["1"].last_seen) == (
        "Nouveau",
        NOW,
        later,
    )


def test_older_data_never_replaces_newer(store):
    store.record([deal(price=10)], NOW)
    for age in (0, 60):
        store.record([deal(price=99)], NOW - timedelta(seconds=age))
    assert store.search(EVER)[0].price == 10
    assert [p.price for p in store.prices("1")] == [10]


def test_only_price_changes_are_kept(store):
    for hour, price in enumerate([10, 10, None, 8, 8, 10, 0]):
        store.record([deal(price=price)], NOW + timedelta(hours=hour))
    assert [p.price for p in store.prices("1")] == [10, 8, 10, 0]
    assert store.prices("unknown") == []


def test_partial_data_keeps_what_is_known(store):
    store.record(
        [deal(price=10, original_price=20, temperature=50, expired=True, voucher_code_hidden=True)],
        NOW,
    )
    rss = deal(title="Titre RSS", price=9, temperature=None, merchant="Fnac")
    store.record([rss], NOW + timedelta(hours=1), partial=True)
    [found] = store.search(EVER)
    assert (found.title, found.price, found.merchant) == ("Titre RSS", 9, "Fnac")
    assert (found.original_price, found.temperature, found.expired) == (20, 50, True)
    assert found.voucher_code_hidden
    assert [d.id for d in store.search(EVER, "fnac rss")] == ["1"]


def test_search(store):
    store.record([deal("1", "Écran OLED"), deal("2", "Écran 100% plat", merchant="Fnac")], NOW)
    store.record([deal("3", "Casque")], NOW - timedelta(days=10), group="audio")

    def ids(*args, **kwargs):
        return {d.id for d in store.search(*args, **kwargs)}

    assert ids(EVER) == {"1", "2", "3"}
    assert ids(EVER, "ECRAN oled") == {"1"}
    assert ids(EVER, "fnac") == {"2"}
    assert ids(EVER, "100%") == {"2"}
    assert ids(EVER, "%") == {"2"}
    assert ids(EVER, "' OR 1=1 --") == set()
    assert ids(NOW - timedelta(days=1)) == {"1", "2"}
    assert ids(EVER, group="audio") == {"3"}


def test_group_is_added_even_when_the_deal_is_already_up_to_date(store):
    store.record([deal()], NOW)
    store.record([deal()], NOW, group="audio")
    assert len(store.search(EVER, group="audio")) == 1


def test_mark_expired(store):
    store.record([deal(expired=False)], NOW)
    store.mark_expired("1")
    store.mark_expired("unknown")
    assert [d.expired for d in store.search(EVER)] == [True]


def test_old_deals_are_deleted_with_their_prices(store):
    store.record([deal(price=10)], NOW, group="audio")
    store.record([deal("2")], NOW + RETENTION + timedelta(seconds=1))
    assert [d.id for d in store.search(EVER)] == ["2"]
    assert store.prices("1") == []
    assert store.search(EVER, group="audio") == []


def test_bad_row_does_not_hide_the_others(store):
    store.record([deal("1"), deal("2")], NOW)
    db = sqlite3.connect(store.path)
    db.execute("UPDATE deals SET data = '{}' WHERE id = '1'")
    db.commit()
    db.close()
    assert [d.id for d in store.search(EVER)] == ["2"]


def test_stats(store):
    assert (store.stats().deals, store.stats().since) == (0, None)
    store.record([deal("1"), deal("2")], NOW)
    assert (store.stats().deals, store.stats().since) == (2, NOW)


def test_failed_record_changes_nothing(store):
    store.record([deal("1")], NOW)
    with pytest.raises(AttributeError):
        store.record([deal("2"), None], NOW)
    assert [d.id for d in store.search(EVER)] == ["1"]


def test_unreadable_file(store):
    store.path.parent.mkdir()
    store.path.write_text("this is not a database" * 100)
    with pytest.raises(StoreError, match="unavailable"):
        store.record([deal()], NOW)


def test_unwritable_folder(tmp_path):
    (tmp_path / "file").write_text("")
    with pytest.raises(StoreError, match="unavailable"):
        DealStore(tmp_path / "file" / "deals.db").stats()


def test_file_from_a_newer_version_is_left_alone(store):
    store.record([deal()], NOW)
    db = sqlite3.connect(store.path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(StoreError, match="newer version"):
        store.record([deal("2")], NOW)


def test_several_writers(store):
    """Several Claude sessions and the collector may share the file."""
    errors = []

    def write(worker):
        try:
            for i in range(10):
                DealStore(store.path).record([deal(f"{worker}{i}", price=i)], NOW)
        except StoreError as error:
            errors.append(error)

    threads = [threading.Thread(target=write, args=(worker,)) for worker in range(1, 6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert store.stats().deals == 50


def test_default_path(monkeypatch):
    monkeypatch.setenv("DEALABS_MCP_DB", "/data/x.db")
    assert default_path() == Path("/data/x.db")
    monkeypatch.delenv("DEALABS_MCP_DB")
    monkeypatch.setenv("XDG_DATA_HOME", "/xdg")
    assert default_path() == Path("/xdg/dealabs-mcp/deals.db")
    monkeypatch.delenv("XDG_DATA_HOME")
    assert default_path() == Path.home() / ".local/share/dealabs-mcp/deals.db"


def test_estimates_are_computed_and_not_stored(store):
    store.record([deal(title="Jeu (via 30€ sur la carte)", price=20)], NOW)
    assert store.search(EVER)[0].pay_now == 50
    assert b"pay_now" not in store.path.read_bytes()


def test_file_from_before_alerts(store):
    store.record([deal()], NOW)
    db = sqlite3.connect(store.path)
    db.executescript("DROP TABLE alert_hits; DROP TABLE alerts;")
    db.close()
    alert = store.add_alert("Écrans", Criteria(query="écran"), NOW, ["1"])
    assert store.alerts() == [alert]
    assert [d.id for d in store.alert_deals(alert.id, 5)] == ["1"]
    db = sqlite3.connect(store.path)
    assert db.execute("PRAGMA user_version").fetchone() == (1,)  # older copies can still open it
    db.close()


def test_alert_deleted_during_a_check(store):
    alert = store.add_alert("Écrans", Criteria(query="écran"), NOW, ["1"])
    store.delete_alert(alert.id)
    assert store.alert_hits(alert.id) == set()
    store.add_alert_hits(alert.id, ["2"], NOW)
    store.mark_checked(alert.id, NOW)
    assert store.alert_hits(alert.id) == set()
    assert store.add_alert("Autre", Criteria(query="x"), NOW).id != alert.id


def test_file_from_before_paused_alerts(store):
    db = sqlite3.connect(store.path.parent.mkdir() or store.path)
    db.executescript(
        "CREATE TABLE alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
        "criteria TEXT NOT NULL, created_at INTEGER NOT NULL, last_checked INTEGER);"
        "INSERT INTO alerts (name, criteria, created_at) VALUES ('Écrans', '{\"query\":\"x\"}', 1);"
        "PRAGMA user_version = 1;"
    )
    db.close()
    [alert] = store.alerts()
    assert not alert.paused
    paused = store.update_alert(alert.id, alert.name, alert.criteria, True, NOW)
    assert paused.paused and store.alerts() == [paused]


def test_resuming_restarts_the_checks(store):
    alert = store.add_alert("Écrans", Criteria(query="écran"), EVER)
    store.mark_checked(alert.id, EVER)
    kept = store.update_alert(alert.id, "Écrans", alert.criteria, False, NOW, ["1"])
    assert kept.last_checked == EVER
    restarted = store.update_alert(alert.id, "Écrans", alert.criteria, False, NOW, restart=True)
    assert restarted.last_checked == NOW
    assert store.alert_hits(alert.id) == {"1"}
