"""Editable local rule files, legacy compatibility and isolation from issued books."""
from textwrap import indent

import pytest
import yaml

from config import rules
from core import close_archive
from core.adapters.import_rule_files import rules_for
from core.application.account_booking import references
from core.domain.merchant_rules import starter_rules
from test_community_pipeline import MONTH, NORTH, NORTH_CSV, client_for, flow, posted, sealed
from community_fixtures import synthetic_institutions

URL = "/api/rules"
BOOKS = "Expenses:Books"
FOOD = "Expenses:Food"
INCOME = "Income:FXGainLoss"


@pytest.fixture
def manage(tmp_path):
    client = client_for(tmp_path)
    path = rules.rules_path(tmp_path)

    def write(index=None, **body):
        rev = body.pop("rev", client.get(URL).json["rev"])
        if index is None:
            return client.post(URL, json=dict(rev=rev, **body))
        return client.patch(f"{URL}/{index}", json=dict(rev=rev, **body))

    return client, path, write


@pytest.mark.parametrize("empty", ["", "[]", "rules:", "rules: []", "# original\nrules: [] # keep\n"])
def test_new_rules_have_no_date_and_history_is_not_an_active_reference(tmp_path, manage, empty):
    client, path, write = manage
    path.write_text(empty)
    created = write(keywords=[' Book "A" ', "书店"], account=BOOKS)
    assert created.status_code == 200, created.json
    row, = created.json["rules"]
    assert row["keywords"] == ['Book "A"', "书店"] and row["effective_from"] is None
    assert not row["learned_from"] and row["recorded_on"] and row["direction"] == "out"
    assert rules_for(tmp_path, "2025-01") == rules_for(tmp_path, "2027-01")
    assert "config/rules.yaml" in references(tmp_path, BOOKS)
    changed = write(0, keywords=["Books", "Cafe"], account=INCOME).json
    assert changed["rules"][0]["direction"] == "in"
    assert "config/rules.yaml" not in references(tmp_path, BOOKS)
    assert rules.match("Cafe", "", rules_for(tmp_path, MONTH), direction="in") == INCOME
    assert not rules.match("Cafe", "", rules_for(tmp_path, MONTH), direction="out")
    assert client.delete(URL + "/0", query_string=dict(rev=changed["rev"])).json["count"] == 0
    assert not rules_for(tmp_path, MONTH)
    history = yaml.safe_load(path.read_bytes())["rule_history"]
    assert [e["action"] for e in history] == ["delete", "edit", "create"]
    assert history[0]["before"] == history[1]["after"]
    assert history[1]["before"] == history[2]["after"]
    assert all(e["at"] for e in history)
    if "# keep" in empty:
        assert "# keep" in path.read_text() and "# original" in path.read_text()


def test_starter_multiline_comments_and_inactive_legacy_limits(manage, tmp_path):
    client, path, write = manage
    starter = starter_rules()[:2]
    text = indent(yaml.safe_dump(starter, allow_unicode=True, sort_keys=False), "  ")
    path.write_text("# original\nrules:\n" + text.replace("麦当劳", "麦当劳 # note", 1)
                    + "  - {keywords: [Book], account: 'Expenses:Books', priority: 4, "
                      "effective_from: '2026-10', learned_from: old, enabled: false}\n")
    original = client.get(URL).json
    changed = write(0, keywords=["New"], account=BOOKS).json
    assert not changed["rules"][0].get("starter")
    assert changed["rules"][0]["priority"] == -1
    assert changed["rules"][1:] == original["rules"][1:]
    assert "# note" in path.read_text()
    assert write(1, keywords=["KFC", "肯德基", "Kentucky"], account=FOOD).status_code == 200
    assert write(2, keywords=["Book", "Bookshop"], account=FOOD).status_code == 200
    edited = client.get(URL).json["rules"][2]
    assert edited["enabled"] is False and edited["effective_from"] == "2026-10"
    assert not edited["learned_from"] and edited["priority"] == 4
    assert not any(r["priority"] == 4 for r in rules_for(tmp_path, "2026-11"))
    assert write(2, enabled=True).status_code == 200
    assert not any(r["priority"] == 4 for r in rules_for(tmp_path, "2026-09"))
    assert rules_for(tmp_path, "2026-10")[2]["account"] == FOOD
    log = yaml.safe_load(path.read_bytes())["rule_history"]
    assert log[1]["before"]["learned_from"] == "old"
    assert write(2, enabled=False).json["rules"][2]["enabled"] is False
    assert write(2, enabled=True, rev=original["rev"]).status_code == 409


@pytest.mark.parametrize("raw", [
    "rules:\n- keywords: [Shop]\n  account: Expenses:Food",
    "rules: [{keywords: [Shop], account: Expenses:Food}]\n",
    "rules:\n  - {keywords: [Shop], account: Expenses:Food}\nextra: keep\n",
])
def test_legacy_forms_and_stale_edits(manage, raw):
    client, path, write = manage
    path.write_text(raw)
    first = client.get(URL).json
    assert write(keyword="Market", account=FOOD).status_code == 200
    changed = write(0, keywords=["Shop", "Store"], account=BOOKS)
    assert changed.status_code == 200
    before = path.read_bytes()
    stale = write(0, rev=first["rev"], keyword="Ignored", account=FOOD)
    assert stale.status_code == 409 and stale.json["rules"] == changed.json
    assert path.read_bytes() == before
    assert client.delete(URL + "/0", query_string=dict(rev=changed.json["rev"])).status_code == 200
    assert client.get(URL).json["rules"][0]["keywords"] == ["Market"]
    if "extra" in raw:
        assert yaml.safe_load(path.read_bytes())["extra"] == "keep"


def test_duplicates_protected_fields_and_income_are_separate(manage):
    _, path, write = manage
    assert write(keywords=["Cafe", "Bistro"], account=FOOD).status_code == 200
    assert write(0, enabled=False).status_code == 200
    assert write(keywords=["Cafe", "Bistro"], account=INCOME).status_code == 200
    assert write(keyword="Cafe", account=BOOKS).status_code == 200
    before = path.read_bytes()
    for index in (None, 1, 2):
        response = write(index, keywords=["Bistro", " Cafe "], account=BOOKS)
        assert response.status_code == 400 and response.json["reason"] == "duplicate_rule"
        assert response.json["index"] == 0
    for invalid in (dict(enabled=True, keyword="X", account=FOOD),
                    dict(keywords=["A", ""], account=BOOKS),
                    dict(keywords="Shop", account=BOOKS),
                    dict(keyword="refund", account=BOOKS),
                    dict(keyword="A", account=FOOD, priority=5),
                    dict(keyword="A", account=FOOD, effective_from="2026-01"),
                    dict(keyword="A", account="Assets:Manual:Deposit")):
        assert write(0, **invalid).status_code == 400
    assert path.read_bytes() == before


def test_failed_write_never_records_a_change(manage, monkeypatch):
    _, path, write = manage
    assert write(keyword="Shop", account=FOOD).status_code == 200
    before = path.read_bytes()

    def fail(*args):
        raise OSError("test failure")

    monkeypatch.setattr(rules, "_write_text", fail)
    with pytest.raises(OSError):
        write(0, keyword="Store", account=BOOKS)
    assert path.read_bytes() == before


def test_rule_operations_do_not_reclassify_or_modify_an_issued_book(tmp_path, synthetic_institutions):
    client, _ = flow(tmp_path, NORTH, NORTH_CSV, FOOD)
    before = sealed(tmp_path)
    paths = [tmp_path / file for file in ("ledger/2026/08.bean", "review/2026-08.yaml",
                                          "ledger/extracted-2026-08.bean", "main.bean")]
    previous = [p.read_bytes() for p in paths]
    added = client.post(URL, json=dict(keyword="Bistro", account=BOOKS, rev=client.get(URL).json["rev"]))
    assert added.status_code == 200
    disabled = client.patch(URL + "/0", json=dict(rev=added.json["rev"], enabled=False))
    assert disabled.status_code == 200
    edited = client.patch(URL + "/0", json=dict(rev=disabled.json["rev"], keyword="Store", account=FOOD))
    assert edited.status_code == 200
    assert client.delete(URL + "/0", query_string=dict(rev=edited.json["rev"])).status_code == 200
    assert before == sealed(tmp_path)
    assert [p.read_bytes() for p in paths] == previous
    assert close_archive.verify(tmp_path / "archives" / MONTH / "v1") == []
    posted(tmp_path, FOOD)
