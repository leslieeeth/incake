"""Native settings and the same locked installer used after an in-place swap."""
import json
from pathlib import Path
from types import SimpleNamespace
import subprocess
from zipfile import ZipFile

import pytest

from core import workspaces
from core.composition.mcp_settings import IDENTIFIER, McpSettings, desktop_mcp


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "packaging"))
    import build_local_mcp as builder
    import install_local_mcp as installer

    res = tmp_path / "incake.app/Contents/Resources"
    res.mkdir(parents=True)
    sdk = tmp_path / "sdk"
    (sdk / "mcp").mkdir(parents=True)
    (sdk / "mcp/__init__.py").write_text("")
    info = sdk / f"mcp-{installer.SDK}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Name: mcp\nVersion: {installer.SDK}\nLicense-Expression: MIT\n")
    (res / installer.CONTROLLER).write_bytes(Path(installer.__file__).read_bytes())
    home = tmp_path / "data"
    root = home / "ledgers/main"
    root.mkdir(parents=True)
    for file in ("main.bean", "accounts.bean", "opening.bean"):
        (root / file).touch()
    workspaces.register_main(root, home)
    dest = tmp_path / "client"
    conf = {"data_home": "~/data"}
    monkeypatch.setattr(installer, "app_info", lambda app: (res, conf, IDENTIFIER))
    monkeypatch.setattr(installer.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(installer.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(installer.subprocess, "check_output", lambda *a, **kw: "cpython-312")
    calls = []

    def run(args, **options):
        calls.append(args)
        return SimpleNamespace(stdout=json.dumps(dict(version=conf["version"], launcher=conf["version"])))

    monkeypatch.setattr(installer.subprocess, "run", run)

    def swap(version):
        conf["version"] = version
        (res / "installation.json").write_text(json.dumps(conf))
        (res / "mcp-compatibility.json").write_text(json.dumps(dict(
            version=version, sdk=installer.SDK, abi="cpython-312", format=2)))
        archive = res / f"incake-{version}-mcp-macos-arm64.zip"
        if not archive.exists():
            builder.build(archive, sdk, version)
        return archive

    first = swap("1.0.0")
    api = McpSettings(res, conf, installer, dest)
    return SimpleNamespace(api=api, dest=dest, swap=swap, root=root, first=first, calls=calls,
                           active=dest / "active.json", installer=installer)


def test_only_native_window_can_configure(desktop, tmp_path):
    from scripts.desktop import DesktopApi
    assert desktop_mcp(tmp_path, desktop.api.resources) is None
    url = "http://127.0.0.1:1111/app"
    bridge = DesktopApi(tmp_path, url)
    bridge._mcp = desktop.api
    assert bridge.mcp_settings("enable") is None
    for path in (url + "s", url.replace("1111", "2222"), "https://example.org/app"):
        bridge._window = SimpleNamespace(get_current_url=lambda: path)
        assert bridge.mcp_settings("enable") is None
    bridge._window = SimpleNamespace(get_current_url=lambda: url + "/month?year=2026")
    assert bridge.mcp_settings("status") == {"enabled": False, "access": "read"}
    assert not desktop.dest.exists()


def test_opt_in_check_disable_and_reenable(desktop):
    api = desktop.api
    api.sync()
    assert not desktop.dest.exists()
    assert api.call("sync") is None and api.call("enable", "monthly") is None
    assert api.call("access", "client") is None
    assert api.call("access", "daily")["error"] == "stale"
    assert not desktop.dest.exists()
    enabled = api.call("enable")
    assert enabled == dict(enabled=True, access="read", command=str(api.entry))
    assert "--probe" in desktop.calls[-1]
    assert api.call("check") == enabled and desktop.calls[-1] == [api.entry, "--check"]
    assert api.call("access", "monthly")["access"] == "monthly"
    before = desktop.active.read_bytes()
    assert api.call("disable") == dict(enabled=False, access="read")
    desktop.swap("1.0.1")
    api.sync()
    assert not (desktop.dest / "releases/1.0.1").exists()
    with pytest.raises(ValueError, match="disabled"):
        desktop.installer.managed(api.resources, api.dest, "monthly", False)
    assert api.call("enable") == enabled
    assert before != desktop.active.read_bytes()


def test_upgrade_downgrade_and_permissions(desktop, monkeypatch):
    api = desktop.api
    api.call("enable")
    api.call("access", "daily")
    command = api.entry.read_bytes()
    original = api._read()
    desktop.swap("1.0.1")
    api.sync()
    assert api._read()["version"] == "1.0.1"
    assert api._read()["generation"] != original["generation"]
    assert api.entry.read_bytes() == command
    grant = api._read()
    for arg, mode in [("monthly", "daily"), ("read", "read"), ("configured", "daily")]:
        assert desktop.installer.effective_access(grant, arg) == mode
    api.sync()
    assert api._read() == grant
    # Clients can reconnect even before the next GUI launch.
    desktop.swap("1.0.0")
    launched = []
    monkeypatch.setattr(desktop.installer, "start", lambda *args: launched.append(args))
    desktop.installer.managed(api.resources, api.dest, "configured", False)
    assert launched == [(api.dest / "releases/1.0.0", "configured", False)]
    assert api._read()["access"] == "daily" and api._read()["version"] == "1.0.0"


def test_legacy_entry_migrates_once(desktop):
    api = desktop.api
    api.call("enable")
    old = api._read()
    desktop.installer.save_binding(api.dest, {k:v for k,v in old.items() if k not in ("access", "enabled", "generation")})
    api.entry.write_bytes(desktop.installer.launcher(Path(old["runtime"]), api.dest / "releases/1.0.0/install.py"))
    desktop.swap("1.0.1")
    api.sync()
    assert api.call("status")["access"] == "client"
    assert api._read()["version"] == "1.0.1"
    for level in desktop.installer.LEVELS:
        assert desktop.installer.effective_access(api._read(), level) == level
    assert desktop.installer.effective_access(api._read(), "configured") == "read"


def test_setup_and_failing_import_never_activate(desktop, monkeypatch):
    opening = desktop.root / "opening.bean"
    opening.unlink()
    assert desktop.api.call("enable")["error"] == "setup"
    opening.touch()
    def failed(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "probe")
    monkeypatch.setattr(desktop.installer.subprocess, "run", failed)
    assert desktop.api.call("enable") == dict(enabled=False, access="read", error="install")
    assert not desktop.active.exists() and not desktop.api.entry.exists()


def test_never_overwrite_another_binding_or_entry(desktop):
    api = desktop.api
    api.call("enable")
    api.entry.write_bytes(b"another program")
    before = desktop.active.read_bytes()
    desktop.swap("1.0.1")
    api.sync()
    assert api.call("repair")["error"] == "binding"
    assert desktop.active.read_bytes() == before
    assert api.entry.read_bytes() == b"another program"


@pytest.mark.parametrize("failure", ["archive", "contract", "link", "member", "commit"])
def test_failed_upgrade_preserves_old_install(desktop, failure, monkeypatch):
    api = desktop.api
    api.call("enable")
    saved = desktop.active.read_bytes(), api.entry.read_bytes()
    archive = desktop.swap("1.0.1")
    if failure == "archive":
        archive.write_bytes(b"truncated")
    elif failure == "contract":
        (api.resources / "mcp-compatibility.json").write_text("{}")
    elif failure == "link":
        archive.unlink()
        archive.symlink_to(desktop.first)
    elif failure == "member":
        with ZipFile(archive, "a") as package:
            package.writestr("LedgerMCP/../escape", b"bad")
    else:
        def fail(*args):
            raise OSError("disk full")
        monkeypatch.setattr(desktop.installer, "save_binding", fail)
    api.sync()
    assert (desktop.active.read_bytes(), api.entry.read_bytes()) == saved
    assert api.call("status")["error"] == "install"
    desktop.swap("1.0.0")
    assert api.call("check")["command"] == str(api.entry)


def test_disabled_during_upgrade_cannot_be_reactivated(desktop):
    api = desktop.api
    api.call("enable")
    snapshot = api._read()
    api.call("disable")
    desktop.swap("1.0.1")
    with pytest.raises(desktop.installer.BindingError):
        desktop.installer.embedded(api.resources.parents[1], api.dest, snapshot)
    assert not api._read()["enabled"]


def test_explicit_repair_preserves_broken_cache(desktop):
    api = desktop.api
    api.call("enable")
    file = api.dest / "releases/1.0.0/sdk/mcp/__init__.py"
    file.write_bytes(b"changed")
    assert api.call("repair")["enabled"]
    assert file.read_bytes() == b""
    assert next(api.dest.glob("releases/*.damaged-*/sdk/mcp/__init__.py")).read_bytes() == b"changed"

def test_retry_after_disabled_cache_corruption(desktop):
    api = desktop.api
    api.call("enable")
    api.call("disable")
    marker = api.dest / "releases/1.0.0/sdk/mcp/__init__.py"
    marker.write_bytes(b"damaged")
    api.sync()
    assert marker.read_bytes() == b"damaged"
    assert api.call("enable") == dict(enabled=True, access="read", command=str(api.entry))
    assert marker.read_bytes() == b""
