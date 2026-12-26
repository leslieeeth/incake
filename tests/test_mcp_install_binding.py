"""A long-lived chat cannot submit to a desktop version it has not loaded."""
from dataclasses import replace
import json
from pathlib import Path
import sys

import pytest

from core import workspaces
from core.composition import desktop_upgrade
from scripts import ledger_mcp, mcp_job_owner
from scripts.mcp_backend import BookBinding, LedgerToolError, LocalLedger


@pytest.fixture(autouse=True)
def isolated_user(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))


def test_changed_installation_requires_reconnect(tmp_path):
    manifest = tmp_path / "installation.json"
    def install(version, home=tmp_path):
        manifest.write_text(json.dumps(dict(version=version, data_home=str(home))), encoding="utf-8")
    binding = BookBinding(tmp_path, "main", tmp_path / "ledgers" / "main", manifest, "release-one")
    install("release-one")
    binding.check_installation()
    install("release-two")
    with pytest.raises(LedgerToolError, match="重新连接"):
        binding.check_installation()
    install("release-one", tmp_path / "another")
    with pytest.raises(LedgerToolError, match="重新连接"):
        binding.check_installation()
    manifest.unlink()
    with pytest.raises(LedgerToolError, match="重新连接"):
        binding.check_installation()


def _app(folder):
    resources = folder / "Fixture.app/Contents/Resources"
    for name in ("runtime/bin/python3.12", "app/scripts/ledger_mcp.py",
                 "app/scripts/mcp_backend.py", "app/scripts/mcp_job_owner.py"):
        path = resources / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o700)
    manifest = resources / "installation.json"
    manifest.write_text(json.dumps(dict(version="test-1", data_home=str(folder / "data"))))
    return manifest


@pytest.mark.parametrize("grant", [[], ["--grant", "a"*32]])
def test_separate_adapter_hands_off_to_bundled_entry_before_imports(tmp_path, monkeypatch, grant):
    manifest = _app(tmp_path)
    sdk = tmp_path / "empty SDK"
    sdk.mkdir()
    runtime = manifest.parent / "runtime/bin/python3.12"

    def handoff(executable, argv):
        assert executable == runtime
        assert argv == [str(runtime), "-I", "-B", "-X", "utf8",
                        str(manifest.parent / "app/scripts/ledger_mcp.py"),
                        "--installation", str(manifest), "--access", "monthly",
                        "--sdk-dir", str(sdk), *grant]
        raise SystemExit(0)

    monkeypatch.setattr(ledger_mcp.os, "execv", handoff)
    with pytest.raises(SystemExit) as handed:
        ledger_mcp.main(["--installation", str(manifest), "--access", "monthly", "--sdk-dir", str(sdk), *grant])
    assert handed.value.code == 0
    runtime.unlink()
    with pytest.raises(SystemExit) as missing:
        ledger_mcp.main(["--installation", str(manifest)])
    assert missing.value.code != 0


def test_sdk_cannot_supply_missing_service(tmp_path, monkeypatch):
    scripts = _app(tmp_path).parent / "app/scripts"
    sdk = tmp_path / "old"
    sdk.mkdir()
    (sdk / "mcp_tools_server.py").write_text("raise AssertionError('must not import old server')")
    monkeypatch.setattr(sys, "path", [str(scripts), str(sdk)])
    for name in ("mcp_backend", "mcp_tools_server"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    with pytest.raises(ValueError, match="不完整"):
        ledger_mcp._check_adapter(scripts)


@pytest.mark.parametrize("name", ["installation.json", "runtime/bin/python3.12",
                                  "app/scripts/ledger_mcp.py", "app/scripts/mcp_backend.py"])
def test_same_version_replacement_requires_reconnect(tmp_path, name):
    manifest = _app(tmp_path)
    home = tmp_path / "data"
    binding = BookBinding(home, "main", home / "ledgers/main", manifest, "test-1")
    binding.check_installation()
    target = manifest.parent / name
    staged = target.with_name("replacement")
    staged.write_bytes(target.read_bytes())
    staged.replace(target)
    with pytest.raises(LedgerToolError) as changed:
        binding.check_installation()
    assert changed.value.code == "installation_changed"


def _book(home):
    root = home / "ledgers/main"
    root.mkdir(parents=True)
    for name in ("main.bean", "accounts.bean", "opening.bean"):
        (root / name).touch()
    workspaces.register_main(root, home)
    return root


def test_book_replaced_before_first_business_call(tmp_path):
    home = tmp_path / "data"
    root = _book(home)
    binding = BookBinding(home, "main", root)
    binding.resolve()
    root.rename(tmp_path / "old")
    _book(home)
    with pytest.raises(LedgerToolError) as changed:
        binding.resolve()
    assert changed.value.code == "binding_changed"


@pytest.mark.parametrize("marker", ['{"schema":99999}', '{"schema":false}', "invalid"])
def test_schema_check_is_read_only_and_precedes_each_business_request(tmp_path, marker, monkeypatch):
    home = tmp_path / "registry"
    root = _book(home)
    binding = BookBinding(home, "main", root)
    api = LocalLedger(binding, Path(__file__).resolve().parents[1])
    monkeypatch.setattr(api._client, "open", lambda *a, **kw: pytest.fail("Reached business endpoint"))
    path = home / desktop_upgrade.MARKER
    path.write_text(marker)
    for check in (binding.resolve, lambda: api.get("/api/months"), lambda: api.post("/api/entries", {})):
        with pytest.raises(LedgerToolError) as incompatible:
            check()
        assert incompatible.value.code == "incompatible_schema"
    assert path.read_text() == marker
    assert not list(home.parent.glob(".incake-backup-*"))


def test_owner_rejects_package_swapped_after_parent_check(tmp_path, monkeypatch):
    manifest = _app(tmp_path)
    code = manifest.parent / "app"
    home = tmp_path / "data"
    root = _book(home)
    binding = BookBinding(home, "main", root, manifest, "test-1")
    binding.resolve()
    request = dict(installation=str(manifest), code=str(code), home=str(home), root=str(root),
                   ledger="main", version="test-1", installation_id=binding.installation_id,
                   path="/api/corrections/cor-" + "0" * 32 + "/execute")
    replacement = manifest.with_suffix(".new")
    replacement.write_bytes(manifest.read_bytes())
    replacement.replace(manifest)
    monkeypatch.setattr(mcp_job_owner, "__file__", str(code / "scripts/mcp_job_owner.py"))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setitem(sys.modules, "mcp_backend", sys.modules[BookBinding.__module__])
    monkeypatch.setenv("LEDGER_DATA_HOME", str(home))
    monkeypatch.setenv("LEDGER_ROOT", str(root))
    with pytest.raises(LedgerToolError) as changed:
        mcp_job_owner.own(request)
    assert changed.value.code == "installation_changed"


@pytest.fixture
def managed(tmp_path):
    manifest = _app(tmp_path)
    home = tmp_path / "data"
    dest = tmp_path / "Library/Application Support/LedgerMCP"
    sdk = dest / "releases/test-1/sdk"
    sdk.mkdir(parents=True)
    binding = BookBinding(home, "main", _book(home), manifest, "test-1",
                          sdk=sdk, grant="a"*32, access="monthly")
    active = dest / "active.json"
    state = dict(format=2, enabled=True, generation=binding.grant, access="monthly",
                 version="test-1", data_home=str(home), installation=str(manifest),
                 runtime=str(manifest.parent / "runtime/bin/python3.12"),
                 identifier="io.github.leslieeeth.incake")
    active.write_text(json.dumps(state))
    binding.resolve()
    return binding, active, state


def test_live_disable_reenable_and_missing_grant(managed):
    binding, active, state = managed
    active.write_text(json.dumps(dict(state, enabled=False)))
    with pytest.raises(LedgerToolError) as disabled:
        binding.resolve()
    assert disabled.value.code == "mcp_disabled"
    active.write_text(json.dumps(dict(state, generation="b"*32)))
    with pytest.raises(LedgerToolError) as reopened:
        binding.resolve()
    assert reopened.value.code == "permission_changed"
    fresh = replace(binding, grant="b"*32)
    fresh.resolve()
    active.unlink()
    with pytest.raises(LedgerToolError) as deleted:
        fresh.resolve()
    assert deleted.value.code == "permission_changed"


@pytest.mark.parametrize("change", [
    dict(generation=None), dict(access="read"), dict(access="daily"), dict(access="other"),
    dict(installation="/other"), dict(identifier="other"), dict(runtime="/other"),
    dict(data_home="other"), dict(version="test-2"), dict(enabled=1), dict(format=1),
])
def test_active_grant_must_match_desktop_and_access(managed, change):
    binding, active, state = managed
    active.write_text(json.dumps(dict(state, **change)))
    with pytest.raises(LedgerToolError) as changed:
        binding.resolve()
    assert changed.value.code == "permission_changed"


def test_legacy_connection_must_reconnect_after_opt_in(managed):
    binding, active, state = managed
    active.write_text(json.dumps({k: v for k, v in state.items() if k not in ("enabled", "generation", "access")}))
    direct = replace(binding, sdk=None, grant=None)
    direct.resolve()
    active.write_text(json.dumps(dict(state, access="client")))
    binding.resolve()
    for invalid in (direct, replace(binding, grant=None), replace(binding, sdk=None)):
        with pytest.raises(LedgerToolError) as changed:
            invalid.resolve()
        assert changed.value.code == "permission_changed"


def test_unreadable_or_missing_settings_do_not_restore_direct_access(managed):
    binding, active, state = managed
    active.with_name("ledger-mcp").touch()
    direct = replace(binding, sdk=None, grant=None)
    for content in ("{}", "invalid", None):
        if content is None:
            active.unlink()
        else:
            active.write_text(content)
        with pytest.raises(LedgerToolError) as changed:
            direct.resolve()
        assert changed.value.code == "permission_changed"


def test_custom_destination_and_isolated_release_probe(managed, tmp_path):
    binding, active, state = managed
    dest = tmp_path / "Custom"
    active.parent.rename(dest)
    custom = replace(binding, sdk=dest / "releases/test-1/sdk")
    custom.resolve()
    direct = replace(custom, grant=None)
    with pytest.raises(LedgerToolError):
        direct.resolve()
    # The pair check borrows this SDK for a distinct, disposable app in another HOME.
    probe = tmp_path / "probe"
    probe_manifest = _app(probe)
    BookBinding(probe / "data", "main", _book(probe / "data"), probe_manifest,
                "test-1", sdk=custom.sdk).resolve()


def test_worker_rechecks_authorization_after_parent_admission(managed, monkeypatch):
    binding, active, state = managed
    code = binding.installation.parent / "app"
    monkeypatch.setattr(mcp_job_owner, "__file__", str(code / "scripts/mcp_job_owner.py"))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setitem(sys.modules, "mcp_backend", sys.modules[BookBinding.__module__])
    monkeypatch.setenv("LEDGER_DATA_HOME", str(binding.data_home))
    monkeypatch.setenv("LEDGER_ROOT", str(binding.expected_root))
    request = dict(installation=str(binding.installation), code=str(code), home=str(binding.data_home),
                   root=str(binding.expected_root), ledger="main", version="test-1",
                   installation_id=binding.installation_id, grant=binding.grant, sdk=str(binding.sdk),
                   access="monthly", path="/api/corrections/cor-" + "0" * 32 + "/preview")
    active.write_text(json.dumps(dict(state, enabled=False)))
    with pytest.raises(LedgerToolError) as changed:
        mcp_job_owner.own(request)
    assert changed.value.code == "mcp_disabled"
