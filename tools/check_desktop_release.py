"""Local release checks. Use the exact archives that will be published."""
import argparse
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from check_macos_upgrade import verify_app, require
from verify_mcp_pair import verify

SDK_TREE = "8bbfe52546dff95821afda3002399080982ee850e2f6632315f07fd99af0ebe1"
SDK_VERSION = "1.30.0"
FIRST_PAIR = "0.1.0-beta.4.2"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def content_digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def unpack_pair(archive, version, work):
    require(archive.name == f"incake-{version}-mcp-macos-arm64.zip", "wrong MCP package name")
    with ZipFile(archive) as z:
        paths = set()
        size = 0
        for item in z.infolist():
            name = item.filename
            size += item.file_size
            require(name.startswith("LedgerMCP/") and not item.is_dir()
                    and all(p not in ("", ".", "..") for p in name.split("/"))
                    and "\\" not in name and not stat.S_ISLNK(item.external_attr >> 16)
                    and name.casefold() not in paths and size <= 128 * 1024 * 1024,
                    "unexpected MCP archive member")
            paths.add(name.casefold())
        name = "LedgerMCP/manifest.json"
        record = json.loads(z.read(name))
        require(record["version"] == version and record["format"] == 2 and record["sdk"] == SDK_VERSION,
                "MCP and desktop version mismatch")
        files = record["sha256"]
        require(set(z.namelist()) == {name, *("LedgerMCP/" + k for k in files)}, "MCP inventory mismatch")
        sdk = {k[4:]:v for k,v in files.items() if k.startswith("sdk/")}
        require(content_digest(sdk) == SDK_TREE, "SDK inventory must match the independently audited tree")
        notes = ROOT / "packaging/agpl/MCP.md"
        license_file = ROOT / "packaging/agpl/AGPL-3.0.txt"
        src = {"install.py": ROOT / "packaging/install_local_mcp.py", "install.sh": ROOT / "packaging/install_mcp.sh",
               "README.md": notes if notes.exists() else ROOT / "docs/interfaces/local-mcp.md",
               "LICENSE": license_file if license_file.exists() else ROOT / "LICENSE"}
        require({k:v for k,v in files.items() if not k.startswith("sdk/")} == {k:digest(p) for k,p in src.items()},
                "MCP must contain only the audited SDK, installer, license and instructions")
        for key, expected in files.items():
            require(sha256(z.read("LedgerMCP/"+key)).hexdigest() == expected, "MCP file changed")
        z.extractall(work)
    return work / "LedgerMCP"


def check_native_extensions(sdk):
    for binary in sdk.rglob("*.so"):
        subprocess.run(["/usr/bin/lipo", binary, "-verify_arch", "arm64"], check=True, timeout=30)
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", binary], check=True, timeout=30)


def check_settings(res):
    """Exercise the packaged desktop API in a second, initially unconfigured HOME."""
    with tempfile.TemporaryDirectory(prefix="incake-mcp-settings-") as tmp:
        home = Path(tmp).resolve()
        book = home / "Library/Application Support/incake/ledgers/main"
        shutil.copytree(res / "app/demo", book)
        registry = dict(version=1, main="main", ledgers=[dict(id="main", name="Demo", root=str(book))])
        (book.parents[1] / "registry.yaml").write_text(json.dumps(registry))
        env = dict(HOME=str(home), CFFIXED_USER_HOME=str(home), TMPDIR=str(home),
                   PATH="/usr/bin:/bin:/usr/sbin:/sbin", LEDGER_CORRECTION_OFFLINE="1")
        # No window or client configuration is needed for a native bridge check.
        program = """
from pathlib import Path
from types import SimpleNamespace
import sys
root = Path(sys.executable).parents[2] / "app"
sys.path[:0] = [str(root / "scripts"), str(root)]
from desktop import DesktopApi
url = "http://127.0.0.1:50199/app"
desktop = DesktopApi(Path.home() / "Library/Application Support/incake", url)
desktop._window = SimpleNamespace(get_current_url=lambda: url + "/month")
call = desktop.mcp_settings
off = dict(enabled=False, access="read")
assert call("status") == off
active = call("enable")
assert active["enabled"] and active["access"] == "read" and active["command"]
assert call("check") == active
assert call("access", "daily") == dict(active, access="daily")
assert call("disable") == off
"""
        subprocess.run([res / "runtime/bin/python3.12", "-IB", "-X", "utf8", "-c", program],
                       check=True, env=env, cwd=home, timeout=180)
        entry = home / "Library/Application Support/LedgerMCP/ledger-mcp"
        disabled = subprocess.run([entry, "--check"], env=env, cwd=home, capture_output=True, timeout=60)
        require(disabled.returncode != 0 and b"disabled" in disabled.stderr, "MCP remained enabled")


def check_pair(app, version, archive):
    res = verify_app(app, version)
    initial = digest(archive)
    contract = res / "mcp-compatibility.json"
    if version != FIRST_PAIR or contract.exists():
        require(json.loads(contract.read_bytes()) == dict(version=version, sdk=SDK_VERSION, abi="cpython-312", format=2),
                "wrong MCP runtime contract")
    require(not any(p.name in {"desktop-icons.json", "incake-icons.json", "active.json", "registry.yaml.part"}
                    for p in app.rglob("*")), "private configuration in app")
    with tempfile.TemporaryDirectory(prefix="incake-release-pair-") as tmp:
        home = Path(tmp).resolve()
        payload = unpack_pair(archive, version, home)
        env = dict(HOME=str(home), CFFIXED_USER_HOME=str(home), TMPDIR=str(home),
                   PATH="/usr/bin:/bin:/usr/sbin:/sbin", LEDGER_CORRECTION_OFFLINE="1")
        cmd = ["/bin/sh", payload/"install.sh", app]
        folder = home / "Library/Application Support/LedgerMCP"
        for _ in range(2):
            subprocess.run(cmd, cwd=home, env=env, check=True, stdout=subprocess.PIPE, timeout=90)
        entry = folder/"ledger-mcp"
        status = json.loads(subprocess.check_output([entry,"--check"], env=env,cwd=home,timeout=60))
        require(status == dict(version=version, launcher=version, sdk=SDK_VERSION,
                               runtime=str(res/"runtime/bin/python3.12"),
                               server=str(res/"app/scripts/ledger_mcp.py"), engine=str(res/"app/core")),
                "MCP is using a different desktop or SDK")
        require(not (home/"Library/Application Support/incake").exists(), "MCP setup created desktop data")
        sdk = folder/"releases"/version/"sdk"
        check_native_extensions(sdk)
        result = asyncio.run(verify(app,sdk,entry))
        require(result["ok"] and result["app_version"] == version and len(result["entry_checks"]) == 3,
                "MCP stdio checks missing")
        if (res / "mcp_launcher.py").is_file():
            check_settings(res)
            result["settings"] = "enabled, checked, changed access, disabled"
        require(digest(archive) == initial, "MCP package changed")
        return dict(sha256=initial, sdk_sha256=SDK_TREE, **result)


def pair_path(package, version):
    return package.with_name(f"incake-{version}-mcp-macos-arm64.zip")


def check_archives(version, package):
    require(re.fullmatch(r"\d+\.\d+\.\d+(?:-beta\.\d+(?:\.\d+)?)?",version)
            and package.name == f"incake-{version}-macos-arm64.zip","wrong desktop archive")
    original = digest(package)
    with ZipFile(package) as z:
        require(all(n.startswith("incake.app/") and ".." not in Path(n).parts for n in z.namelist()),
                "unexpected desktop ZIP member")
    with tempfile.TemporaryDirectory(prefix="incake-pair-app-") as temp:
        target = Path(temp).resolve()
        subprocess.run(["/usr/bin/ditto","-x","-k",package,target],check=True,timeout=180)
        report = check_pair(target/"incake.app",version,pair_path(package,version))
    require(digest(package) == original, "desktop changed during check")
    return dict(version=version,sha256=original,mcp=report)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("version")
    cli.add_argument("package",type=Path)
    args = cli.parse_args()
    print(json.dumps(check_archives(args.version,args.package.resolve(strict=True)),sort_keys=True))
