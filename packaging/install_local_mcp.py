"""Install or start the optional incake bridge. No copy of the accounting engine."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import runpy
import shlex
import secrets
import shutil
import stat
from zipfile import ZipFile, BadZipFile
import subprocess
import sys
import tempfile

RUNTIME = "runtime/bin/python3.12"
SDK = "1.30.0"
VERSION = r"(?:\d+\.\d+\.\d+(?:-beta\.\d+(?:\.\d+)?)?|[0-9]{8}-[0-9a-f]{8,40})"
MODULES = ("ledger_mcp", "mcp_backend", "mcp_tools_server", "mcp_job_owner", "mcp_reports",
           "mcp_daily", "mcp_month", "mcp_cash_activity", "mcp_cash_comparison", "mcp_journal")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def validate(folder, expected=None):
    require(not folder.is_symlink(), "Redirected MCP release.")
    manifest = json.loads((folder / "manifest.json").read_bytes())
    require(isinstance(manifest, dict) and manifest.get("format") == 2 and manifest.get("sdk") == SDK
            and re.fullmatch(VERSION, manifest["version"]), "Invalid MCP package version.")
    observed = {}
    for p in folder.rglob("*"):
        require(not p.is_symlink(), "Unexpected link in MCP package.")
        name = p.relative_to(folder).as_posix()
        if p.is_dir() or name == "manifest.json" or p.name == ".DS_Store":
            continue
        require(p.is_file() and not name.startswith("server/"), "Unexpected MCP payload.")
        observed[name] = digest(p)
    require(observed == manifest["sha256"] and (expected is None or manifest == expected),
            "MCP package checksum mismatch.")
    require("install.py" in observed and "sdk/mcp/__init__.py" in observed
            and f"sdk/mcp-{SDK}.dist-info/METADATA" in observed, "MCP SDK missing.")
    return manifest


def app_info(app):
    require(app.is_absolute() and app.resolve() == app and app.suffix == ".app", "Select an installed incake.app.")
    contents = app / "Contents"
    res = contents / "Resources"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    require(info["CFBundleIdentifier"] == "io.github.leslieeeth.incake"
            and info["CFBundleExecutable"] == "Ledger", "This is not the incake Mac application.")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep", str(app)], check=True, timeout=60)
    conf = json.loads((res / "installation.json").read_bytes())
    require(re.fullmatch(VERSION, conf["version"]) and conf.get("runtime", RUNTIME) == RUNTIME,
            "Unsupported application runtime or version.")
    home = Path(conf["data_home"])
    require(home.parts[:1] == ("~",) and ".." not in home.parts and len(home.parts) > 1,
            "Unexpected data home.")
    files = [res / RUNTIME, res / "installation.json", res / "app/scripts/api_ops.py",
             res / "app/core/composition/desktop_upgrade.py"]
    files += [res / "app/scripts" / (name + ".py") for name in MODULES]
    require(all(f.is_file() and f.resolve() == f for f in files), "Incomplete or redirected desktop installation.")
    require(os.access(res / RUNTIME, os.X_OK), "Application runtime unavailable.")
    return res, conf, info["CFBundleIdentifier"]


def atomic(path, data, mode):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def launcher(runtime, runner):
    # Determine no paths from PATH or the client's working directory.
    return ('#!/bin/sh\nset -eu\numask 077\nexec ' + shlex.quote(str(runtime)) +
            ' -I -B -X utf8 ' + shlex.quote(str(runner)) + ' --run "$@"\n').encode()


CONTROLLER = "mcp_launcher.py"
_UNSET = object()
LEVELS = ("read", "daily", "monthly")


class BindingError(ValueError):
    """A different installation owns the entry. Do not replace it."""


def managed_entry(res, dest):
    # Stable across in-place upgrades. Only the signed app supplies the controller.
    return ('#!/bin/sh\nset -eu\numask 077\nexec ' + shlex.join([
        str(res / RUNTIME), "-I", "-B", "-X", "utf8", str(res / CONTROLLER),
        "--managed", str(dest)]) + ' "$@"\n').encode()


def read_binding(dest, res, conf, identifier):
    active, entry = dest / "active.json", dest / "ledger-mcp"
    if (dest.resolve() != dest or active.is_symlink() or entry.is_symlink()
            or (dest / "releases").is_symlink()):
        raise BindingError("Redirected MCP installation.")
    if not active.exists():
        if entry.exists():
            raise BindingError("Unknown MCP launcher.")
        return None
    old = json.loads(active.read_bytes())
    if not isinstance(old, dict):
        raise BindingError("Invalid MCP installation.")
    if (old.get("format") != 2 or old.get("identifier") != identifier
            or old.get("installation") != str(res / "installation.json")
            or old.get("runtime") != str(res / RUNTIME) or old.get("data_home") != conf["data_home"]
            or not re.fullmatch(VERSION, old.get("version", ""))
            or old.get("access", "client") not in (*LEVELS, "client")
            or type(old.get("enabled", True)) is not bool):
        raise BindingError("Check the existing MCP application and data binding.")
    if "generation" in old:
        require(re.fullmatch(r"[0-9a-f]{32}", old["generation"]) and
                "enabled" in old and "access" in old, "Invalid MCP grant.")
    elif any(key in old for key in ("access", "enabled")):
        raise BindingError("Incomplete MCP grant.")
    if "generation" not in old:
        previous = dest / "releases" / old["version"] / "manifest.json"
        if (not entry.is_file() or not os.access(entry, os.X_OK) or previous.resolve() != previous
                or not previous.is_file() or old.get("manifest") != digest(previous)):
            raise BindingError("Cannot confirm the existing MCP installation.")
    if entry.exists():
        legacy = launcher(res / RUNTIME, dest / "releases" / old["version"] / "install.py")
        if entry.read_bytes() not in (legacy, managed_entry(res, dest)):
            raise BindingError("Unknown MCP launcher.")
    return old


@contextlib.contextmanager
def locked(dest):
    require(dest.is_absolute() and dest.resolve() == dest, "Unsafe MCP destination.")
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(dest / ".install.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def save_binding(dest, binding):
    atomic(dest / "active.json", (json.dumps(binding, ensure_ascii=False) + "\n").encode(), 0o600)


def stage_release(bundle, release, manifest, repair):
    if release.exists():
        try:
            validate(release, manifest)
            return
        except (ValueError, OSError, TypeError, KeyError):
            # Restore a managed cache only after an explicit repair. Preserve
            # the previous copy intact even when it failed validation.
            if not repair or not release.is_dir():
                raise
    with tempfile.TemporaryDirectory(dir=release.parent) as tmp:
        staged = Path(tmp) / "payload"
        shutil.copytree(bundle, staged, symlinks=True)
        validate(staged, manifest)
        if release.exists():
            previous = release.with_name(release.name + ".damaged-" + secrets.token_hex(8))
            release.rename(previous)
            try:
                staged.rename(release)
            except BaseException:
                previous.rename(release)
                raise
        else:
            staged.rename(release)


def check_contract(res, version):
    contract = json.loads((res / "mcp-compatibility.json").read_bytes())
    require(contract == dict(version=version, sdk=SDK, abi="cpython-312", format=2),
            "MCP compatibility changed. Install the matching MCP package.")


def install(bundle, dest, app, *, expected=_UNSET, access=None, probe=False, repair=False):
    require(platform.system() == "Darwin" and platform.machine() == "arm64", "Apple Silicon Mac required.")
    manifest = validate(bundle)
    res, conf, identifier = app_info(app)
    require(conf["version"] == manifest["version"], "Install the MCP package for this app version.")
    runtime = res / RUNTIME
    abi = subprocess.check_output([runtime, "-IB", "-c", "import sys;print(sys.implementation.cache_tag)"],
                                  text=True, timeout=15).strip()
    require(abi == "cpython-312", "MCP needs the app's Python 3.12.")
    require(dest.is_absolute() and dest.resolve() == dest and not dest.is_relative_to(app)
            and not dest.is_relative_to(Path(conf["data_home"]).expanduser()), "Unsafe MCP destination.")
    entry = dest / "ledger-mcp"
    with locked(dest):
        old = read_binding(dest, res, conf, identifier)
        if expected is not _UNSET and old != expected:
            raise BindingError("MCP settings changed.")
        releases = dest / "releases"
        releases.mkdir(mode=0o700, exist_ok=True)
        release = releases / manifest["version"]
        require(not release.is_symlink(), "MCP package path was redirected.")
        check_contract(res, conf["version"])
        controller = res / CONTROLLER
        require(controller.is_file() and controller.resolve() == controller
                and digest(controller) == manifest["sha256"]["install.py"],
                "MCP installer differs from the signed application.")
        stage_release(bundle, release, manifest, repair)
        if probe:
            # Test imports in a separate interpreter, before activating this version.
            subprocess.run([runtime, "-IB", "-X", "utf8", controller, "--probe", release],
                           check=True, capture_output=True, timeout=60)
        if access is None:
            access = old.get("access", "client") if old else "client"
        metadata = dict(format=2, version=manifest["version"], runtime=str(runtime), identifier=identifier,
                        installation=str(res / "installation.json"), data_home=conf["data_home"],
                        manifest=digest(release / "manifest.json"), enabled=True, access=access,
                        generation=secrets.token_hex(16))
        # The new launcher reads the old binding too. A failure before the last
        # replace must never grant access or publish half an installation.
        before = entry.read_bytes() if entry.exists() else None
        script = managed_entry(res, dest)
        if before != script or not os.access(entry, os.X_OK):
            atomic(entry, script, 0o700)
        try:
            save_binding(dest, metadata)
        except BaseException:
            if before is None:
                entry.unlink(missing_ok=True)
            elif before != script:
                atomic(entry, before, 0o700)
            raise
    return entry


def embedded(app, dest, expected, *, repair=False):
    """Upgrade only an existing opt-in, or enable read-only on explicit request."""
    res, conf, _ = app_info(app)
    version = conf["version"]
    archive = res / f"incake-{version}-mcp-macos-arm64.zip"
    require(archive.is_file() and archive.resolve() == archive, "Missing offline MCP installer.")
    with tempfile.TemporaryDirectory() as tmp, ZipFile(archive) as package:
        paths = set()
        size = 0
        for item in package.infolist():
            name = item.filename
            size += item.file_size
            require(name.startswith("LedgerMCP/") and not item.is_dir()
                    and all(p not in ("", ".", "..") for p in name.split("/"))
                    and "\\" not in name and not stat.S_ISLNK(item.external_attr >> 16)
                    and name.casefold() not in paths and size <= 128 * 1024 * 1024,
                    "Invalid MCP archive member.")
            paths.add(name.casefold())
        package.extractall(tmp)
        payload = Path(tmp) / "LedgerMCP"
        mode = expected.get("access", "client") if expected and expected.get("enabled", True) else "read"
        return install(payload, dest, app, expected=expected, access=mode, probe=True, repair=repair)


def effective_access(binding, requested):
    limit = binding.get("access", "client")
    if requested == "configured":
        return "read" if limit == "client" else limit
    return requested if limit == "client" else LEVELS[min(LEVELS.index(requested), LEVELS.index(limit))]


def managed(res, dest, access, check):
    app = res.parents[1]
    conf = json.loads((res / "installation.json").read_bytes())
    require(re.fullmatch(VERSION, conf["version"]), "Unsupported application version.")
    old = read_binding(dest, res, conf, "io.github.leslieeeth.incake")
    require(old and old.get("enabled", True), "MCP disabled. Enable it in incake settings.")
    if old["version"] != conf["version"] or "generation" not in old:
        try:
            embedded(app, dest, old)
        except BindingError:
            # The desktop or another client may have just finished the upgrade.
            current = read_binding(dest, res, conf, "io.github.leslieeeth.incake")
            if not (current and current.get("enabled") and current["version"] == conf["version"]):
                raise
    start(dest / "releases" / conf["version"], access, check)


def start(bundle, access, check):
    active = bundle.parent.parent / "active.json"
    binding = json.loads(active.read_bytes())
    require(binding["format"] == 2 and binding["version"] == bundle.name
            and binding["manifest"] == digest(bundle / "manifest.json"), "MCP installation changed. Reconnect.")
    app = Path(binding["installation"]).parents[2]
    res, conf, identity = app_info(app)
    require(identity == binding["identifier"] and conf["data_home"] == binding["data_home"] and
            Path(binding["installation"]) == res / "installation.json" and
            Path(sys.executable) == res / RUNTIME == Path(binding["runtime"]) and
            sys.implementation.cache_tag == "cpython-312", "Desktop binding changed. Reinstall the matching MCP package.")
    manifest = validate(bundle)
    require(manifest["version"] == conf["version"] == binding["version"],
            "Install the matching MCP package after this upgrade.")
    check_contract(res, conf["version"])
    require(binding.get("enabled", True), "MCP disabled.")
    access = effective_access(binding, access)
    run_server(res, conf, manifest, bundle, access, check, binding.get("generation"))


def run_server(res, conf, manifest, bundle, access, check, generation=None):
    code = res / "app"
    server = code / "scripts" / "ledger_mcp.py"
    sdk = bundle / "sdk"
    sys.path[:0] = [str(code), str(server.parent), str(sdk)]
    from core.composition.desktop_upgrade import prepare
    prepare(Path(conf["data_home"]).expanduser(), check_only=True)
    if check:
        import mcp
        import mcp_tools_server
        import core
        require(Path(mcp.__file__).is_relative_to(sdk)
                and Path(mcp_tools_server.__file__).parent == server.parent
                and Path(core.__file__).parent == code / "core", "MCP loaded an unexpected module.")
        print(json.dumps(dict(version=conf["version"], launcher=manifest["version"], sdk=SDK,
                              runtime=str(res/RUNTIME), server=str(server), engine=str(code/"core"))))
        return
    sys.argv = [str(server), "--installation", str(res/"installation.json"),
                "--sdk-dir", str(sdk), "--access", access]
    if generation:
        sys.argv.extend(["--grant", generation])
    runpy.run_path(str(server), run_name="__main__")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    bundle = Path(__file__).resolve().parent
    if sys.argv[1:2] == ["--probe"]:
        parser.add_argument("--probe", type=Path, required=True)
        release = parser.parse_args().probe
        manifest = validate(release)
        conf = json.loads((bundle / "installation.json").read_bytes())
        require(manifest["version"] == conf["version"], "MCP installation changed.")
        run_server(bundle, conf, manifest, release, "read", True)
    elif sys.argv[1:2] == ["--managed"]:
        require(len(sys.argv) >= 3, "Missing MCP installation directory.")
        dest = Path(sys.argv[2])
        parser.add_argument("--access", choices=(*LEVELS, "configured"), default="read")
        parser.add_argument("--check", action="store_true")
        opts = parser.parse_args(sys.argv[3:])
        managed(bundle, dest, opts.access, opts.check)
    elif sys.argv[1:2] == ["--run"]:
        parser.add_argument("--access", choices=["read", "daily", "monthly"], default="read")
        parser.add_argument("--check", action="store_true")
        opts = parser.parse_args(sys.argv[2:])
        start(bundle, opts.access, opts.check)
    else:
        parser.add_argument("--app", required=True, type=Path)
        parser.add_argument("--destination", type=Path, default=Path.home()/"Library/Application Support/LedgerMCP")
        opts = parser.parse_args()
        print(install(bundle, opts.destination.absolute(), opts.app.absolute()))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, BadZipFile, subprocess.SubprocessError) as error:
        sys.exit(str(error))
