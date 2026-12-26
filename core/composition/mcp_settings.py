"""Native Mac opt-in. No HTTP endpoint, client edits or changes to a book."""
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import secrets
import subprocess
import sys
from threading import Lock
from zipfile import BadZipFile

from core import workspaces


IDENTIFIER = "io.github.leslieeeth.incake"
ERRORS = (OSError, ValueError, TypeError, KeyError, RuntimeError, BadZipFile, subprocess.SubprocessError)


def desktop_mcp(home, resources):
    """Only the packaged public desktop owns the default client command."""
    controller = resources / "mcp_launcher.py"
    if sys.platform != "darwin" or not controller.is_file() or os.environ.get("LEDGER_PUBLIC_DEMO"):
        return None
    try:
        info = plistlib.loads((resources.parent / "Info.plist").read_bytes())
        conf = json.loads((resources / "installation.json").read_bytes())
        if (info.get("CFBundleIdentifier") != IDENTIFIER or info.get("CFBundleExecutable") != "Ledger"
                or controller.resolve() != controller or Path(sys.executable) != resources / "runtime/bin/python3.12"
                or conf.get("data_home") != "~/Library/Application Support/incake"
                or Path(home) != Path(conf["data_home"]).expanduser()):
            return None
        spec = importlib.util.spec_from_file_location("_incake_mcp_launcher", controller)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        return McpSettings(resources, conf, installer, Path(home).parent / "LedgerMCP")
    except ERRORS + (ImportError, SyntaxError, plistlib.InvalidFileException):
        return None


class McpSettings:
    def __init__(self, resources, conf, installer, dest):
        self.resources = resources
        self.conf = conf
        self.installer = installer
        self.dest = dest
        self.entry = dest / "ledger-mcp"
        self._lock = Lock()

    def _read(self):
        return self.installer.read_binding(self.dest, self.resources, self.conf, IDENTIFIER)

    def _ready(self):
        home = Path(self.conf["data_home"]).expanduser()
        registry = workspaces.load_registry(home)
        root = home / "ledgers/main"
        return (registry["main"] == "main" and root.resolve() == root
                and [r["root"] for r in registry["ledgers"] if r["id"] == "main"] == [str(root)]
                and all((root / file).is_file() for file in ("main.bean", "opening.bean", "accounts.bean")))

    def _current(self, old):
        if not old or "generation" not in old or old["version"] != self.conf["version"]:
            return False
        release = self.dest / "releases" / old["version"]
        return (self.entry.is_file() and os.access(self.entry, os.X_OK)
                and self.entry.read_bytes() == self.installer.managed_entry(self.resources, self.dest)
                and release.resolve() == release and (release / "manifest.json").is_file()
                and self.installer.digest(release / "manifest.json") == old["manifest"]
                and (release / "sdk/mcp/__init__.py").is_file())

    def _state(self, old, error=None):
        enabled = bool(old and old.get("enabled", True))
        result = dict(enabled=enabled, access=old.get("access", "client") if enabled else "read")
        if error:
            result["error"] = error
        elif not self._ready():
            result["error"] = "setup"
        elif enabled:
            if self._current(old):
                result["command"] = str(self.entry)
            else:
                result["error"] = "install"
        return result

    def sync(self):
        # No new folders or grants for a user who never opted in.
        if (self.dest / "active.json").is_file():
            self._call("sync", None)

    def call(self, action, value=None):
        if action not in ("status", "enable", "disable", "access", "check", "repair"):
            return None
        if value not in (self.installer.LEVELS if action == "access" else (None,)):
            return None
        return self._call(action, value)

    def _call(self, action, value):
        with self._lock:
            old = None
            try:
                if json.loads((self.resources / "installation.json").read_bytes()) != self.conf:
                    return self._state(None, "stale")
                old = self._read()
                enabled = bool(old and old.get("enabled", True))
                if action == "status":
                    return self._state(old)
                if action == "sync" and (not enabled or (old["version"] == self.conf["version"] and "generation" in old)):
                    return None
                if action == "disable" and enabled:
                    return self._change(old, enabled=False, access="read", manifest=None)
                if not self._ready():
                    return self._state(old, "setup")
                if action == "access" and enabled and self._current(old):
                    if old["access"] == value:
                        return self._state(old)
                    return self._change(old, access=value)
                if action == "check" and enabled and self._current(old):
                    result = subprocess.run([self.entry, "--check"], check=True, capture_output=True, timeout=75)
                    report = json.loads(result.stdout)
                    if report["version"] != self.conf["version"] or report["launcher"] != report["version"]:
                        return self._state(old, "check")
                elif ((action == "enable" and not enabled)
                      or (action in ("sync", "repair") and enabled)):
                    # An explicit retry may repair a previously disabled cache.
                    # Never replace a damaged directory during background sync.
                    self.installer.embedded(self.resources.parents[1], self.dest, old,
                                            repair=action in ("enable", "repair"))
                else:
                    return self._state(old, "stale")
                return self._state(self._read())
            except self.installer.BindingError:
                return self._state(old, "stale" if old else "binding")
            except ERRORS:
                error = {"check": "check", "enable": "install", "repair": "install"}.get(action, "failed")
                return self._state(old, error)

    def _change(self, old, **changes):
        with self.installer.locked(self.dest):
            latest = self._read()
            if old != latest:
                return self._state(latest, "stale")
            updated = dict(old, **changes, generation=secrets.token_hex(16))
            self.installer.save_binding(self.dest, updated)
        return self._state(updated)
