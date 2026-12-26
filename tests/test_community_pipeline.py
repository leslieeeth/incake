"""Synthetic CSV exports through production Flask routes, workers and issued reports."""
import pytest


from decimal import Decimal
from io import BytesIO
from hashlib import sha256
from pathlib import Path

from flask import Flask

from core import close_archive
from core.composition.ledger_queries import queries
from core.journal import loader
from core.journal.core.data import Transaction
from scripts import api_ops, report_routes
from test_scoped_extraction import MONTH, REPO, wait
from community_fixtures import synthetic_institutions

pytestmark = pytest.mark.usefixtures("synthetic_institutions")


BANK = 'Assets:Manual:Deposit'
NORTH = 'csv_north_demo'
SOUTH = 'csv_south_demo'
NORTH_CSV = b"""Account,Currency,Date,Reference,Description,Amount
BOOK-A,CNY,2026-08-08,S1,Bistro,-12.50
BOOK-A,CNY,2026-08-08,S2,Bistro,-12.50
"""
SOUTH_CSV = b"""Cuenta;Divisa;Inicio;Fin;Fecha;Concepto;Cargo;Abono;Inicial;Final
BOOK-A;CNY;01/08/2026;31/08/2026;;;;;100,00;75,00
BOOK-A;CNY;;;08/08/2026;Bistro;12,50;;;
BOOK-A;CNY;;;08/08/2026;Bistro;12,50;;;
"""


def client_for(root):
    (root / 'config').mkdir(parents=True)
    (root / 'ledger').mkdir()
    (root / 'config/policy.yaml').write_text('''currencies: [CNY]
functional_currency: CNY
fx:
  base_month: 2026-07
  first_month: 2026-08
''', encoding='utf-8')
    (root / 'config/durables.yaml').write_text('[]\n')
    (root / 'config/rules.yaml').write_text('rules: []\n')
    (root / 'accounts.bean').write_text(f'''2026-01-01 open {BANK} CNY
  cn_l1: "银行存款"
  cn_l2: "合成结算户"
2026-01-01 open Equity:Opening CNY
  cn_l1: "期初权益"
2026-01-01 open Equity:FXTranslation CNY
  cn_l1: "外币折算对冲"
2026-01-01 open Income:FXGainLoss CNY
  cn_l1: "汇兑损益"
2026-01-01 open Expenses:Uncategorized CNY
  cn_l1: "待分类支出"
2026-01-01 open Expenses:Food CNY
  cn_l1: "生活费用"
2026-01-01 open Expenses:Books CNY
  cn_l1: "文教娱乐"
''', encoding='utf-8')
    (root / 'opening.bean').write_text(
        f'2026-07-31 * "Opening"\n  {BANK} 100 CNY\n  Equity:Opening -100 CNY\n')
    references = ['accounts', 'opening', 'prices', 'ledger/depreciation', 'ledger/fairvalue', 'ledger/fxreval']
    for name in references[2:]:
        (root / f'{name}.bean').touch()
    (root / 'main.bean').write_text(''.join(f'include "{name}.bean"\n' for name in references))
    app = Flask(__name__)
    app.config['TESTING'] = True
    api_ops.register(app, root, scripts_root=REPO)
    report_routes.ReportRoutes(queries, lambda: [MONTH], lambda: root).register(app)
    return app.test_client()


def bind(client, provider):
    account, = [a for a in client.get('/api/setup?view=accounts').json['accounts']
                if a['beancount_accounts'] == [BANK]]
    url = f"/api/accounts/id/{account['id']}/statement-source"
    assert provider in [p['id'] for p in client.get(url).json['providers']]
    response = client.post(url, json=dict(provider=provider, identity='BOOK-A', start_month=MONTH))
    assert response.status_code == 200, response.json
    return account['id']


def submit(client, account_id, provider, raw, *, replacing=None):
    url = f'/api/uploads/{MONTH}'

    def payload():
        return dict(channel=provider, account_id=account_id, file=(BytesIO(raw), 'download.csv'))

    preview = client.post(url + '/statement-preview', data=payload())
    assert preview.status_code == 200, preview.json
    assert b'BOOK-A' not in preview.data and b'Bistro' not in preview.data
    options = {'overwrite': 'true', 'expected_version': replacing} if replacing else {}
    response = client.post(url, data={**payload(), **options, 'preview_token': preview.json['preview_token']})
    assert response.status_code == 201, response.json
    result = response.json
    assert result['statement_summary'] == preview.json['statement_summary']
    assert result['statement_summary']['transaction_count'] == 2
    assert result['statement_summary']['complete'] is (provider == SOUTH)
    return result


def run(client, stage, **options):
    result = wait(client, client.post('/api/runs', json=dict(month=MONTH, stage=stage, **options)))
    assert result['exit_code'] == 0, result
    return result


def review(client, destination):
    url = f'/api/queue/{MONTH}'
    document = client.get(url).json
    decisions = {group['id']: {'account': destination} for group in document['groups']}
    assert len(decisions) == 2, document
    response = client.patch(url, json={'rev': document['rev'], 'decisions': decisions})
    assert response.status_code == 200, response.json


def posted(root, destination):
    entries, errors, _ = loader.load_file(root / 'main.bean')
    assert not errors, errors
    txns = [e for e in entries if isinstance(e, Transaction) and e.narration == 'Bistro']
    assert len(txns) == 2
    for txn in txns:
        assert [(p.account, p.units.number, p.units.currency) for p in txn.postings] == [
            (BANK, Decimal('-12.50'), 'CNY'), (destination, Decimal('12.50'), 'CNY')]


def flow(root, provider, raw, destination):
    client = client_for(root)
    account_id = bind(client, provider)
    original = submit(client, account_id, provider, raw)
    identified = client.post(f'/api/uploads/{MONTH}/identify')
    assert identified.status_code == 200 and not identified.json['blocking'], identified.json
    item, = identified.json['files']
    assert item['recognized'] and item['account_id'] == account_id
    assert item['statement_summary'] == original['statement_summary']
    result = run(client, 'extract')
    assert result['extract_outcome'] == 'complete'
    review(client, destination)
    run(client, 'apply')
    posted(root, destination)
    retry = submit(client, account_id, provider, raw)
    assert retry['unchanged'] and retry['version'] == original['version']
    directory = client.get(f'/api/sources/{MONTH}').json
    source, = [s for s in directory['sources'] if s['account_id'] == account_id]
    assert source['channel_id'] == provider and source['status'] == 'current'
    assert source['last_success']['statement_summary'] == original['statement_summary']
    unverified = {item['source_id'] for item in directory['completeness']['advisories']
                  if item['code'] == 'source_coverage_unverified'}
    assert (source['id'] in unverified) is (provider == NORTH)
    run(client, 'extract', scope={'source_ids': [source['id']], 'revision': directory['revision']})
    run(client, 'apply')
    posted(root, destination)
    run(client, 'close')
    assert client.get(f'/api/months/{MONTH}').json['state'] == 'closed'
    report = client.get(f'/api/statements?month={MONTH}')
    assert report.status_code == 200, report.json
    issued = root / 'archives' / MONTH / 'v1'
    assert close_archive.verify(issued) == []
    inputs = issued / 'inputs'
    assert (inputs / 'imports' / MONTH / original['name']).read_bytes() == raw
    assert (inputs / 'config/community-statements.json').is_file()
    replay = close_archive.replay_statements(issued)
    frozen = client.get(f'/api/statements?month={MONTH}&asof=v1')
    assert frozen.status_code == 200 and frozen.json['as_issued']
    for view in (report.json, frozen.json, replay):
        assert view['bs']['check'] == 0 and view['bs']['a_cny'] == 75
        assert view['is']['net'] == -25
    return client, original


def sealed(root):
    archive = root / 'archives' / MONTH / 'v1'
    return {p.relative_to(archive): sha256(p.read_bytes()).digest()
            for p in archive.rglob('*') if p.is_file()}


def test_same_observed_statement_keeps_two_books_and_their_choices_independent(tmp_path):
    a, b = tmp_path / 'a', tmp_path / 'b'
    _, first = flow(a, NORTH, NORTH_CSV, 'Expenses:Food')
    before = sealed(a)
    _, second = flow(b, NORTH, NORTH_CSV, 'Expenses:Books')
    assert first['statement_summary'] == second['statement_summary']
    assert first['version'] != second['version']
    posted(a, 'Expenses:Food')
    assert sealed(a) == before


def test_full_period_replacement_does_not_change_an_issued_report(tmp_path):
    root = tmp_path / 'book'
    client, evidence = flow(root, SOUTH, SOUTH_CSV, 'Expenses:Food')
    summary = evidence['statement_summary']
    assert summary['opening'] == '100.00' and summary['closing'] == '75.00'
    before = sealed(root)
    changed = SOUTH_CSV.replace(b'Bistro', b'Revised description')
    updated = submit(client, evidence['account_id'], SOUTH, changed, replacing=evidence['version'])
    assert updated['replaced'] and updated['version'] != evidence['version']
    assert client.get(f'/api/months/{MONTH}').json['stale']['extract']['flag']
    assert sealed(root) == before
    assert close_archive.latest_archive(root, MONTH) == 'v1'
    assert close_archive.replay_statements(root / 'archives' / MONTH / 'v1')['is']['net'] == -25
    posted(root, 'Expenses:Food')


def _adopt_opening(root, balance):
    client = client_for(root)
    account_id = bind(client, SOUTH)
    raw = SOUTH_CSV.replace(b'100,00;75,00', balance + b';')
    new = submit(client, account_id, SOUTH, raw)
    assert new['statement_summary']['closing'] is None
    run(client, 'extract')
    review(client, 'Expenses:Food')
    return client


def _accounting_files(root):
    paths = ['main.bean', 'opening.bean', 'accounts.bean', 'prices.bean',
             'ledger/2026/08.bean', 'ledger/fxreval.bean', 'ledger/depreciation.bean',
             'ledger/fairvalue.bean', 'config/rules.yaml', 'config/durables.yaml',
             'config/accounts-registry.yaml', f'review/{MONTH}.yaml']
    return {name: (root / name).read_bytes() for name in paths if (root / name).is_file()}


def test_contradictory_opening_without_closing_blocks_apply_and_restores_files(tmp_path):
    root = tmp_path / 'wrong-opening'
    client = _adopt_opening(root, b'500,00')
    before = _accounting_files(root)
    failure = wait(client, client.post('/api/runs', json=dict(month=MONTH, stage='apply')))
    assert failure['exit_code'] != 0 and 'CSV 期初余额与账本不符' in failure['text']
    assert _accounting_files(root) == before
    assert not (root / 'archives' / MONTH).exists()


def test_opening_checked_again_before_issue_and_never_posted_as_a_transaction(tmp_path):
    root = tmp_path / 'changed-opening'
    client = _adopt_opening(root, b'100,00')
    run(client, 'apply')
    posted(root, 'Expenses:Food')
    entries, errors, _ = loader.load_file(root / 'main.bean')
    assert not errors
    assert len([e for e in entries if isinstance(e, Transaction)]) == 3  # one opening plus two purchases
    original = (root / 'opening.bean').read_text()
    (root / 'opening.bean').write_text(original.replace('100 CNY', '99.99 CNY'))
    before = _accounting_files(root)
    failure = wait(client, client.post('/api/runs', json=dict(month=MONTH, stage='close')))
    assert failure['exit_code'] != 0 and 'CSV 期初余额与账本不符' in failure['text']
    assert _accounting_files(root) == before
    assert not (root / 'archives' / MONTH).exists()
    (root / 'opening.bean').write_text(original)
    run(client, 'close')
    assert close_archive.replay_statements(root / 'archives' / MONTH / 'v1')['bs']['a_cny'] == 75


def test_manage_category_rules(tmp_path):
    from textwrap import indent

    import yaml
    from config import rules
    from core.domain.merchant_rules import starter_rules
    from core.adapters.import_rule_files import rules_for

    client = client_for(tmp_path)
    path = rules.rules_path(tmp_path)
    starter = starter_rules()[:1]
    path.write_text("# retain me\nrules:\n" + indent(yaml.safe_dump(starter, sort_keys=False), "  "))
    url = '/api/rules'
    initial = client.get(url).json
    draft = dict(keyword=r'Book "A"\B', account='Expenses:Books', rev=initial['rev'])
    for invalid in [dict(keyword=' '), dict(keyword='refund'), dict(account=BANK), dict(effective_from=MONTH)]:
        assert client.post(url, json={**draft, **invalid}).status_code == 400
    added = client.post(url, json=draft)
    assert added.status_code == 200, added.json
    rev = added.json['rev']
    assert client.post(url, json={**draft, 'rev': rev}).status_code == 400
    assert client.patch(url+'/0', json=dict(rev=initial['rev'], enabled=False)).status_code == 409
    assert client.patch(url+'/0', json=dict(rev=rev, enabled='false')).status_code == 400
    result = client.patch(url+'/0', json=dict(rev=rev, enabled=False))
    assert result.status_code == 200, result.json
    listed = client.get(url).json
    assert listed['rules'][0]['enabled'] is False
    active = rules_for(tmp_path, MONTH)
    assert rules_for(tmp_path, '2026-07') == active
    assert active == rules.load_rules(path, month=MONTH)
    assert [r['keywords'] for r in active] == [[draft['keyword']]]
    assert active[0]['direction'] == 'out'
    deleted = client.delete(url+'/1', query_string=dict(rev=listed['rev'])).json
    assert deleted['deleted']['account'] == 'Expenses:Books'
    assert not rules.load_rules(path)
    assert client.patch(url+'/0', json=dict(rev=deleted['rev'], enabled=True)).status_code == 200
    restored, = client.get(url).json['rules']
    assert restored['keywords'] == starter[0]['keywords'] and restored.get('enabled', True)
    assert restored['account'] == starter[0]['account']
    assert rules_for(tmp_path, MONTH)[0]['starter']
    assert '# retain me' in path.read_text()


@pytest.mark.parametrize('disabled_before_save', [True, False])
def test_disabled_rule_learning(tmp_path, disabled_before_save):
    from config import rules
    from core.adapters.import_rule_files import rules_for
    from core.application.saved_review import saved_queue

    client = client_for(tmp_path)
    submit(client, bind(client, NORTH), NORTH, NORTH_CSV)
    url = '/api/rules'
    account = 'Expenses:Books'

    def add_disabled_rule():
        added = client.post(url, json=dict(keyword='Bistro', account=account,
                                           rev=client.get(url).json['rev'])).json
        return client.patch(url+'/0', json=dict(rev=added['rev'], enabled=False)).json['rev']

    if disabled_before_save:
        rev = add_disabled_rule()
    assert not client.post(f'/api/uploads/{MONTH}/identify').json['blocking']
    run(client, 'extract')
    queue = f'/api/queue/{MONTH}'
    first, second = [g['id'] for g in client.get(queue).json['groups']]

    def categorize(gid, keywords):
        decision = dict(account=account, add_rule=keywords)
        return client.patch(queue, json=dict(rev=client.get(queue).json['rev'], decisions={gid: decision}))

    preview = client.post(queue+'/rule-preview', json=dict(
        keywords=['Bistro'], account=account, exclude_id=first)).json
    if disabled_before_save:
        assert preview['duplicate_rule'] and preview['disabled_duplicate']
        assert preview['effective'] == 0 and not preview['samples']
        assert categorize(first, ['Bistro']).status_code == 400
        assert categorize(first, []).status_code == 200
    else:
        assert not preview['duplicate_rule'] and preview['effective'] == 1
        assert categorize(first, ['Bistro']).status_code == 200
        rev = add_disabled_rule()

    blocked = client.post('/api/runs', json=dict(month=MONTH, stage='apply'))
    assert blocked.json['code'] == 'entries_unconfirmed'
    assert categorize(second, []).status_code == 200
    for _ in range(2):
        run(client, 'apply')
        posted(tmp_path, account)
        assert not saved_queue(tmp_path, MONTH).get('learned_rules')

    assert not rules_for(tmp_path, '2026-09')
    assert client.patch(url+'/0', json=dict(rev=rev, enabled=True)).status_code == 200
    assert rules.match('Bistro', '', rules_for(tmp_path, '2026-09'), direction='out') == account


@pytest.fixture
def bistro_review(tmp_path):
    """Two unrelated, unclassified payments from an already extracted month."""
    client = client_for(tmp_path)
    (tmp_path / 'ledger' / f'extracted-{MONTH}.bean').write_text(''.join(
        f'{MONTH}-{day} * "Bistro" #confirmation-needed\n'
        f'  {BANK} -12.50 CNY\n  Expenses:Uncategorized 12.50 CNY\n\n' for day in (11, 12)))
    (tmp_path / 'review').mkdir()
    (tmp_path / 'review' / f'{MONTH}.yaml').write_text(f'month: {MONTH}\nitems: []\n')
    queue = f'/api/queue/{MONTH}'
    first, second = [g['id'] for g in client.get(queue).json['groups']]

    def save(decisions):
        return client.patch(queue, json=dict(rev=client.get(queue).json['rev'], decisions=decisions))

    def preview(account='Expenses:Books', keywords=('Bistro',), exclude=first):
        return client.post(queue + '/rule-preview', json=dict(
            keywords=keywords, account=account, exclude_id=exclude)).json

    return client, first, second, save, preview


@pytest.mark.parametrize('before_save', [True, False])
@pytest.mark.parametrize('category', ['Expenses:Books', 'Expenses:Food'])
def test_learning_cannot_bring_a_future_rule_forward(tmp_path, bistro_review, before_save, category):
    from core.adapters.import_rule_files import rules_for
    from core.application.saved_review import saved_queue

    client, first, second, save, preview = bistro_review
    decision = dict(account='Expenses:Books', add_rule=['Bistro'])
    path = tmp_path / 'config/rules.yaml'
    if not before_save:
        assert preview()['effective'] == 1
        assert save({first: decision}).status_code == 200
    path.write_text(f'rules:\n  - keywords: [Bistro]\n    account: {category}\n    effective_from: "2026-09"\n')
    original = path.read_bytes()
    notice = preview()
    assert notice['duplicate_rule'] and notice['future_duplicate'] == '2026-09'
    assert not notice['disabled_duplicate'] and not notice['effective'] and not notice['samples']
    if category != decision['account']:
        assert notice['conflicting_account'] == category
    if before_save:
        assert save({first: decision}).status_code == 400
        assert save({first: dict(decision, add_rule=[])}).status_code == 200
    assert client.post('/api/runs', json=dict(month=MONTH, stage='apply')).json['code'] == 'entries_unconfirmed'
    assert save({second: dict(account='Expenses:Books')}).status_code == 200
    for _ in range(2):
        run(client, 'apply')
        posted(tmp_path, 'Expenses:Books')
        assert path.read_bytes() == original
        queue = saved_queue(tmp_path, MONTH)
        assert not queue.get('learned_rules')
        assert bool(queue.get('skipped_rules')) == (not before_save)
    assert not rules_for(tmp_path, MONTH)
    assert rules_for(tmp_path, '2026-09')[0]['account'] == category
    if not before_save:
        # Removing a rule cannot reactivate a request previously skipped at posting.
        rev = client.get('/api/rules').json['rev']
        assert client.delete('/api/rules/0', query_string=dict(rev=rev)).status_code == 200
        run(client, 'apply')
        assert not rules_for(tmp_path, '2026-09')


@pytest.mark.parametrize('disabled', [True, False])
def test_learning_checks_whole_keyword_group_and_direction(tmp_path, bistro_review, disabled):
    from core.application import review_commands
    from core.composition.review_writes import review_files

    client, first, second, save, preview = bistro_review
    (tmp_path / 'config/rules.yaml').write_text(
        'rules:\n  - keywords: [Bistro, Cafe]\n    account: Expenses:Food\n'
        f'    enabled: {str(not disabled).lower()}\n    priority: -1\n    starter: true\n')
    words = ['Cafe', 'Bistro', 'Cafe']
    assert preview('Expenses:Food', words)['duplicate_rule']
    conflict = preview('Expenses:Books', words)
    assert conflict['disabled_duplicate'] is disabled
    assert conflict['conflicting_account'] == 'Expenses:Food'
    assert not preview('Income:FXGainLoss', words)['duplicate_rule']
    assert not preview('Expenses:Books', ['BISTRO', 'Cafe'])['duplicate_rule']
    for target in ('Expenses:Books', 'Expenses:Food'):
        decision = dict(account=target, add_rule=words)
        assert save({first: decision}).status_code == 400
        with pytest.raises(review_commands.Invalid):
            review_commands.set_override(tmp_path, MONTH, first, decision, files=review_files, queries=queries)
    # A partial overlap can still beat a low-priority starter rule.
    assert preview()['effective'] == 1
    assert save({first: dict(account='Expenses:Books', add_rule=['Bistro'])}).status_code == 200
    run(client, 'apply')
    posted(tmp_path, 'Expenses:Books')


def test_pending_learning_and_explicit_edit_survive_reapply(tmp_path, bistro_review):
    from core.application.saved_review import saved_queue
    from core.adapters.import_rule_files import rules_for

    client, first, second, save, preview = bistro_review
    teaching = dict(account='Expenses:Books', add_rule=['Bistro'])
    other = dict(account='Expenses:Food', add_rule=['Bistro'])
    assert save({first: teaching, second: other}).status_code == 400
    assert preview()['effective'] == 1
    assert save({first: teaching}).status_code == 200
    assert not preview()['duplicate_rule']
    assert preview(exclude=second)['pending_duplicate']
    assert preview('Expenses:Food', exclude=second)['conflicting_account'] == 'Expenses:Books'
    assert save({second: other}).status_code == 400
    # Preserve the second payment's human category while editing the learned rule.
    assert save({second: dict(account='Expenses:Books')}).status_code == 200
    for _ in range(2):
        run(client, 'apply')
        posted(tmp_path, 'Expenses:Books')
        learned, = saved_queue(tmp_path, MONTH)['learned_rules']
        assert learned == dict(source_id=first, account='Expenses:Books', keywords=['Bistro'])
    assert not rules_for(tmp_path, '2026-07')
    assert rules_for(tmp_path, MONTH)[0]['learned_from'] == first
    assert rules_for(tmp_path, '2026-09')[0]['account'] == 'Expenses:Books'
    url = '/api/rules'
    changed = client.patch(url + '/0', json=dict(rev=client.get(url).json['rev'],
                                                 keyword='Cafe', account='Expenses:Food'))
    assert changed.status_code == 200, changed.json
    assert save({first: dict(note='checked')}).status_code == 200
    run(client, 'apply')
    posted(tmp_path, 'Expenses:Books')
    edited, = rules_for(tmp_path, MONTH)
    assert edited['keywords'] == ['Cafe'] and edited['account'] == 'Expenses:Food'
    assert not edited['learned_from']
    assert client.delete(url + '/0', query_string=dict(rev=changed.json['rev'])).status_code == 200
    run(client, 'apply')
    assert not rules_for(tmp_path, MONTH)


def test_learning_input_validation_and_just_this_entry(bistro_review):
    client, first, second, save, preview = bistro_review
    queue = f'/api/queue/{MONTH}'
    account = 'Expenses:Books'
    for words in ('Bistro', ['line\nbreak'], ['A\tB'], [1], ['refund']):
        assert client.post(queue + '/rule-preview', json=dict(keywords=words, account=account)).status_code == 400
        assert save({first: dict(account=account, add_rule=words)}).status_code == 400
    assert preview(keywords=['   '])['effective'] == 0
    assert save({first: dict(account=account, add_rule=['  '])}).status_code == 200
    assert not client.get(queue).json['rule_effects']
    assert save({second: dict(account=account, add_rule=[' Cafe ', '', 'Cafe'])}).status_code == 200
    stored = client.get(queue).json['groups']
    assert next(g for g in stored if g['id'] == second)['decision']['add_rule'] == ['Cafe']
