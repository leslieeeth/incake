"""No real books. Test the host boundary independently of child availability."""
from hashlib import sha256
import json
from pathlib import Path

import pytest

from core.adapters import csv_service as service, csv_facts
from incake_connectors import check, manual_csv

CSV = b"Date,Description,Amount\n2026-03-15,Example,1.25\n"
DIR = Path(check.__file__).parent / 'connectors/south-demo'


def reply(monkeypatch, value, *, wrong=False):
    def respond(payload):
        return json.dumps(dict(request="x" if wrong else sha256(payload).hexdigest(), result=value)).encode()
    monkeypatch.setattr(service, '_exchange', respond)


@pytest.mark.parametrize('field,value', [('row', True), ('row', 3), ('booking_date', '2026-02-30'),
    ('account_delta', '0'), ('account_delta', '-3e6'), ('account_delta', 'NaN'),
    ('description', ' '), ('native_id', 'inject'), ('target_book', 'other')])
def test_manual_distrusts_child(monkeypatch, field, value):
    opts = dict(currency='EUR', product='deposit')
    facts = manual_csv.parse(CSV, **opts)
    facts['transactions'][0][field] = value
    reply(monkeypatch, facts)
    with pytest.raises(manual_csv.Invalid):
        service.Manual.parse(CSV, **opts)


def test_facts_must_match_scope_and_balance():
    facts = check.parse((DIR/'mapping.json').read_bytes(), (DIR/'fixtures/sample.csv').read_bytes())
    unit = facts['currency']
    validate = lambda: csv_facts.validate(facts, unit, identity_required=True)
    assert validate() == facts
    with pytest.raises(ValueError):
        csv_facts.validate(facts, 'ZZZ', identity_required=True)
    with pytest.raises(ValueError):
        csv_facts.validate(facts, unit, identity_required=False)
    facts['transactions'][0]['account_delta'] = '9999'
    with pytest.raises(ValueError):
        validate()


def test_stale_and_malformed_replies(monkeypatch):
    reply(monkeypatch, {}, wrong=True)
    with pytest.raises(ValueError, match="service_unavailable"):
        service.describe(b'{}')
    for response in (b'{}', b'{"error":1,"error":1}', b'[]', b'not json'):
        monkeypatch.setattr(service, '_exchange', lambda _: response)
        with pytest.raises(ValueError, match="service_unavailable"):
            service.describe(b'{}')


@pytest.mark.parametrize('body', [
    'raise SystemExit(4)',
    'print("incake-csv/2 fake", flush=True); input()',
    'import time; time.sleep(3)',
    'print("incake-csv/1 test",flush=True); import sys; sys.stdin.read(); print("x"*5000)',
])
def test_broken_child_never_falls_back(tmp_path, monkeypatch, body):
    path = tmp_path / 'fake.py'
    path.write_text(body)
    monkeypatch.setattr(service, 'WORKER', path)
    monkeypatch.setattr(service, '_expected', lambda: b'incake-csv/1 test\n')
    monkeypatch.setattr(service, 'digest', lambda _: 'test')
    monkeypatch.setattr(service, 'MAX_REPLY', 1024)
    monkeypatch.setattr(service, 'TIMEOUT', .6)
    monkeypatch.setattr(manual_csv, 'parse', lambda *a, **k: pytest.fail('unsafe fallback'))
    with pytest.raises(manual_csv.Invalid, match='service_unavailable'):
        service.Manual.parse(CSV, currency='EUR', product='credit_card')


def test_mapping_only_receives_rule_bytes(monkeypatch):
    sent = []
    def respond(payload):
        sent.append(json.loads(payload))
        return json.dumps(dict(request=sha256(payload).hexdigest(), error="invalid_mapping_json"))
    monkeypatch.setattr(service, '_exchange', respond)
    with pytest.raises(ValueError, match='invalid_mapping_json'):
        service.describe(b'{}')
    assert sent == [['describe','e30=','',None,None]]
    with pytest.raises(ValueError, match='input_size'):
        service.Manual.parse(b'x'*(4194304+1), currency='EUR', product='deposit')
    assert len(sent) == 1


def test_real_child_isolated_or_stopped():
    opts = dict(currency='EUR', product='deposit')
    try:
        result = service.Manual.parse(CSV, **opts)
    except manual_csv.Invalid as error:
        assert error.code == 'service_unavailable'
        pytest.skip('OS sandbox unavailable. Release requires the standalone isolation probe.')
    assert result == manual_csv.parse(CSV, **opts)


def test_replaced_component_stops_before_start(monkeypatch, tmp_path):
    # Relative paths are fixed by the host. Simulate a changed file after its first check.
    for component in service.COMPONENTS:
        path = tmp_path / component
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"original")
    original = service.digest(tmp_path)
    monkeypatch.setattr(service, "ROOT", tmp_path)
    monkeypatch.setattr(service, "_expected", lambda: b"incake-csv/1 " + original.encode() + b"\n")
    monkeypatch.setattr(service.subprocess, "Popen", lambda *a, **kw: pytest.fail("started changed code"))
    (tmp_path / service.COMPONENTS[0]).write_bytes(b"changed")
    with pytest.raises(manual_csv.Invalid, match="service_unavailable"):
        service.Manual.parse(CSV, currency="EUR", product="deposit")


def test_excess_resident_memory_stops_before_input(monkeypatch, tmp_path):
    path = tmp_path / "wait.py"
    path.write_text("import time; time.sleep(5)")
    monkeypatch.setattr(service, "WORKER", path)
    monkeypatch.setattr(service, "sys", type("Darwin", (), dict(platform="darwin", executable=service.sys.executable)))
    seen = []

    def oversized(pid):
        seen.append(pid)
        return 256 * 1024**2 + 1

    monkeypatch.setattr(service, "_memory", oversized)
    with pytest.raises(manual_csv.Invalid, match="service_unavailable"):
        service.Manual.parse(CSV, currency="EUR", product="deposit")
    assert len(seen) == 1


@pytest.mark.parametrize("exiting", [True, False])
def test_lost_task_info_requires_confirmed_exit(monkeypatch, exiting):
    from subprocess import TimeoutExpired
    from unittest.mock import Mock

    child = Mock(pid=123)
    child.poll.return_value = None
    child.wait.return_value = 0
    monkeypatch.setattr(service, "_memory", Mock(side_effect=OSError))
    if exiting:
        service._check_memory(child)
    else:
        child.wait.side_effect = TimeoutExpired("synthetic", .05)
        with pytest.raises(TimeoutExpired):
            service._check_memory(child)
    child.wait.assert_called_once_with(timeout=.05)
