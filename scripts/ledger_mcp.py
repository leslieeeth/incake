"""Run Ledger's local MCP over standard input/output; no GUI or HTTP listener."""
from pathlib import Path
import argparse
import asyncio
from importlib.util import find_spec
import json
import os
import sys


def _installed_entry(manifest, sdk, access, grant=None):
    resources = manifest.parent
    runtime = resources / "runtime/bin/python3.12"
    entry = resources / "app/scripts/ledger_mcp.py"
    if (manifest.name != "installation.json" or resources.name != "Resources"
            or resources.parent.name != "Contents" or resources.parent.parent.suffix != ".app"
            or any(not f.is_file() or f.resolve() != f for f in (manifest, runtime, entry))
            or not os.access(runtime, os.X_OK)):
        raise ValueError("本机 incake 安装不完整，请重新安装应用。")
    # Even a legacy launcher calling this adapter from a separate directory
    # must use the desktop's Python and entry point before importing the SDK.
    if (Path(sys.executable).resolve() != runtime or Path(__file__).resolve() != entry
            or not sys.flags.isolated or not sys.flags.dont_write_bytecode or not sys.flags.utf8_mode):
        command = [str(runtime), "-I", "-B", "-X", "utf8", str(entry),
                   "--installation", str(manifest), "--access", access]
        if sdk:
            command.extend(["--sdk-dir", str(sdk.resolve(strict=True))])
        if grant is not None:
            command.extend(["--grant", grant])
        os.execv(runtime, command)


def _check_adapter(scripts):
    # Never fall back to a stale adapter in the separately supplied SDK.
    for name in ("mcp_backend", "mcp_tools_server", "mcp_job_owner", "mcp_reports", "mcp_daily",
                 "mcp_month", "mcp_cash_activity", "mcp_cash_comparison", "mcp_journal"):
        spec = find_spec(name)
        path = scripts / (name + ".py")
        if not spec or not spec.origin or Path(spec.origin).resolve() != path:
            raise ValueError("安装包中的 MCP 服务不完整。")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--installation", type=Path, help="installed Mac app Resources/installation.json")
    selection.add_argument("--data-home", type=Path, help="registered data directory (requires --root)")
    parser.add_argument("--root", type=Path, help="expected physical path for the selected ledger")
    parser.add_argument("--ledger", default="main")
    parser.add_argument("--access", choices=("read", "daily", "monthly"), default="read")
    parser.add_argument("--sdk-dir", type=Path, help="privately installed MCP SDK dependencies")
    parser.add_argument("--grant", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.grant is not None and not (args.installation and args.sdk_dir):
        parser.error("请通过 incake 的 MCP 入口连接。")
    manifest = installed_version = None
    if args.installation:
        if args.data_home or args.root or args.ledger != "main":
            parser.error("安装绑定只接受该应用安装时登记的主账本")
        try:
            manifest = args.installation.parent.resolve(strict=True) / args.installation.name
            _installed_entry(manifest, args.sdk_dir, args.access, args.grant)
            installed = json.loads(manifest.read_text(encoding="utf-8"))
            data_home = Path(installed["data_home"]).expanduser()
            installed_version = installed["version"]
            if (not isinstance(installed_version, str) or not installed_version
                    or installed.get("runtime", "runtime/bin/python3.12") != "runtime/bin/python3.12"):
                parser.error("不支持此安装包的 Python 运行环境。")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            parser.error("请使用 incake 安装包内的 Python 与 MCP 服务。")
        root = data_home / "ledgers" / "main"
        code = manifest.parent / "app"
    else:
        if not args.data_home.is_absolute() or not args.root or not args.root.is_absolute():
            parser.error("--data-home 和 --root 需为已登记账本的绝对路径")
        data_home, root = args.data_home, args.root
        code = Path(__file__).resolve().parents[1]
    if not data_home.is_absolute() or not (code / "scripts" / "api_ops.py").is_file():
        parser.error("本机 Ledger 安装绑定不完整")
    # No inherited public-demo mode or development overrides select a different book.
    for key in ("LEDGER_PUBLIC_DEMO", "LEDGER_TRUSTED_HOSTS"):
        os.environ.pop(key, None)
    os.environ.update(LEDGER_DATA_HOME=str(data_home), LEDGER_ROOT=str(root), PYTHONDONTWRITEBYTECODE="1")
    sdk = args.sdk_dir.resolve(strict=True) if args.sdk_dir else None
    if sdk:
        sys.path.insert(0, str(sdk))
    sys.path[:0] = [str(code / "scripts"), str(code)]
    if manifest:
        try:
            _check_adapter(code / "scripts")
        except (OSError, ValueError, ImportError):
            parser.error("安装包中的 MCP 服务不完整，请重新安装应用。")
    from mcp_backend import BookBinding, LedgerToolError
    binding = BookBinding(data_home, args.ledger, root.resolve(), manifest, installed_version,
                          sdk=sdk, grant=args.grant, access=args.access)
    try:
        binding.resolve()
    except LedgerToolError as exc:
        parser.error(exc.detail)
    from mcp_tools_server import serve
    asyncio.run(serve(binding, code, args.access))


if __name__ == "__main__":
    main()
