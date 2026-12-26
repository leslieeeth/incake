"""Local MCP transport to the same guarded business API as the desktop app."""
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import threading
import subprocess
import sys


class LedgerToolError(ValueError):
    def __init__(self, detail, code="ledger_error", status=400):
        super().__init__(detail)
        self.code = code
        self.status = status
        self.detail = detail


def _installation_id(manifest):
    """Identify a physical install, including same-version replacement."""
    resources = manifest.parent
    scripts = resources / "app/scripts"
    files = (manifest, resources / "runtime/bin/python3.12", scripts / "ledger_mcp.py",
             *sorted(scripts.glob("mcp_*.py")))
    observations = []
    for path in files:
        try:
            info = path.stat()
        except FileNotFoundError:
            observations.append(None)
        else:
            observations.append((path.name, info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns))
    return sha256(json.dumps(observations).encode()).hexdigest()


@dataclass(frozen=True)
class BookBinding:
    data_home: Path
    ledger_id: str
    expected_root: Path
    installation: Path | None = None
    installed_version: str | None = None
    installation_id: str | None = None
    sdk: Path | None = None
    grant: str | None = None
    access: str = "read"
    _book_identity: tuple[int, int] | None = field(init=False, default=None, repr=False)

    def __post_init__(self):
        if self.installation and self.installation_id is None and self.installation.is_file():
            object.__setattr__(self, "installation_id", _installation_id(self.installation))
        # Capture at connection time, not when the first tool is called.
        if self.expected_root.is_dir():
            st = self.expected_root.stat()
            object.__setattr__(self, "_book_identity", (st.st_dev, st.st_ino))

    def check_installation(self):
        if self.installation is None:
            return
        try:
            current = json.loads(self.installation.read_text(encoding="utf-8"))
            matches = (current["version"] == self.installed_version and
                       (self.installation_id is None or self.installation_id == _installation_id(self.installation)) and
                       Path(current["data_home"]).expanduser().resolve() == self.data_home.resolve())
        except (OSError, KeyError, TypeError, ValueError, RuntimeError):
            matches = False
        if not matches:
            raise LedgerToolError("Ledger 安装已更新，请重新连接后再操作。", "installation_changed", 409)
        self._check_access(current["data_home"])

    def _check_access(self, data_home):
        """Re-read the opt-in before each operation, including legacy connections."""
        default = Path.home().resolve() / "Library/Application Support/LedgerMCP/active.json"
        active = None
        if self.sdk and self.sdk.parts[-3:] == ("releases", self.installed_version, "sdk"):
            active = self.sdk.parents[2] / "active.json"
        changed = LedgerToolError("MCP 权限已变更，请重新连接。", "permission_changed", 409)
        if self.grant is not None and (not active or not isinstance(self.grant, str)
                                       or not re.fullmatch("[0-9a-f]{32}", self.grant)):
            raise changed
        # A direct --installation call cannot skip a managed grant by omitting
        # --sdk-dir. A separate SDK may belong to another installed application.
        scopes = {"read": 0, "daily": 1, "monthly": 2, "client": 2}
        for path in dict.fromkeys((default, active)):
            if path is None:
                continue
            try:
                if path.resolve() != path:
                    raise changed
                state = json.loads(path.read_bytes())
            except FileNotFoundError:
                if ((self.grant is not None and path == active)
                        or (path == default and os.path.lexists(path.with_name("ledger-mcp")))):
                    raise changed from None
                continue
            except (OSError, ValueError, RuntimeError):
                raise changed from None
            if not isinstance(state, dict):
                raise changed
            if self.grant is None and path != default and state.get("installation") != str(self.installation):
                continue  # SDK borrowed by a separate, isolated app.
            if state.get("enabled") is False:
                raise LedgerToolError("MCP 已停用。", "mcp_disabled", 409)
            if (state.get("format") != 2 or state.get("version") != self.installed_version
                    or state.get("identifier") != "io.github.leslieeeth.incake"
                    or state.get("installation") != str(self.installation)
                    or state.get("runtime") != str(self.installation.parent / "runtime/bin/python3.12")
                    or state.get("data_home") != data_home):
                raise changed
            if self.grant is None and not {"enabled", "generation", "access"}.intersection(state):
                continue  # Standalone installer predating desktop opt-in.
            limit = state.get("access")
            if (self.grant is None or path != active or state.get("enabled") is not True
                    or state.get("generation") != self.grant or not isinstance(limit, str)
                    or self.access not in ("read", "daily", "monthly") or scopes[self.access] > scopes.get(limit, -1)):
                raise changed

    def resolve(self):
        from core import workspaces
        from core.composition import desktop_upgrade

        self.check_installation()
        try:
            desktop_upgrade.prepare(self.data_home, check_only=True)
        except (OSError, ValueError, RuntimeError):
            raise LedgerToolError("无法确认数据格式兼容，请先用兼容的桌面应用检查账本。",
                                  "incompatible_schema", 409) from None
        registry = workspaces.load_registry(self.data_home)
        if self.ledger_id == "main" and registry["main"] != "main":
            raise LedgerToolError("登记的主账本已改变，请重新绑定。", "binding_changed", 409)
        rows = [row for row in registry["ledgers"] if row["id"] == self.ledger_id]
        if len(rows) != 1:
            raise LedgerToolError("账本登记已失效，请重新选择账本。", "binding_changed")
        root = Path(rows[0]["root"])
        if (not root.is_absolute() or root.resolve() != self.expected_root
                or not all((root / name).is_file() for name in ("main.bean", "accounts.bean", "opening.bean"))):
            raise LedgerToolError("已登记账本与授权目录不一致，请重新绑定。", "binding_changed")
        if self._book_identity is not None:
            st = root.stat()
            if (st.st_dev, st.st_ino) != self._book_identity:
                raise LedgerToolError("账本目录已被替换，请重新连接。", "binding_changed", 409)
        return self.expected_root, rows[0]["name"]


def native_confirmation(title, message):
    """Only the local OS dialog can approve; callers cannot supply an approval flag."""
    if sys.platform == "darwin":
        script = ('on run argv\nset resultDialog to display dialog (item 2 of argv) '
                  'with title (item 1 of argv) buttons {"取消", "确认"} '
                  'default button "取消" cancel button "取消" giving up after 150\n'
                  'if gave up of resultDialog then return "cancelled"\n'
                  'return button returned of resultDialog\nend run')
        command = ["/usr/bin/osascript", "-e", script, "--", title, message]
    else:
        dialog = ('import sys, tkinter as tk; from tkinter import messagebox; '
                  'root=tk.Tk(); root.withdraw(); '
                  'print("确认" if messagebox.askokcancel(sys.argv[1], sys.argv[2], '
                  'parent=root, default=messagebox.CANCEL) else "cancelled")')
        command = [sys.executable, "-I", "-X", "utf8", "-c", dialog, title, message]
    try:
        process = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True, encoding="utf-8", timeout=160, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise LedgerToolError("无法获得本机确认，本次操作已停止。", "confirmation_unavailable") from None
    if process.returncode or process.stdout.strip() != "确认":
        raise LedgerToolError("未获得本机用户确认，本次操作已停止。", "confirmation_declined")


class LocalLedger:
    def __init__(self, binding, code_root, confirm=native_confirmation):
        self.binding = binding
        self.root, self.book_label = binding.resolve()
        self.code_root = Path(code_root).resolve()
        if binding.installation:
            resources = binding.installation.parent
            if (resources / "app" != self.code_root or Path(__file__).resolve().parent != self.code_root / "scripts"
                    or Path(sys.executable).resolve() != resources / "runtime/bin/python3.12"):
                raise LedgerToolError("应用与服务不匹配，请重新连接。", "installation_changed", 409)
        from flask import Flask
        from core.composition.policy_commands import for_workspace
        from scripts import api_ops, api_routes, report_routes

        stat = self.root.stat()
        self.identity = stat.st_dev, stat.st_ino
        self._confirm = confirm
        # Mount in-process only. The main-root resolver here has no fallback to
        # another registered book, even if a registration changes mid-request.
        app = Flask("ledger_mcp", static_folder=None)
        commands = replace(api_ops.workspace_commands(), directory=self)
        api_routes.register_routes(app, code_root, code_root, commands,
                                   policy_commands=for_workspace(commands.queries))
        report_routes.ReportRoutes(commands.queries, commands.list_archives, api_ops.resolve_root).register(app)
        self._client = app.test_client(use_cookies=False)

    def main_root(self, _default):
        root, _ = self.binding.resolve()
        return root

    def confirm(self, title, message):
        self.main_root(None)
        self._confirm("incake · " + str(title), message)
        self.main_root(None)

    def formal_archive(self, month):
        # workflow derives this field from the guarded existing formal_archive reader.
        return self.get("/api/months/" + month)["workflow"]["financial"].get("issued_archive")

    def _request(self, method, path, params, body=None):
        self.main_root(None)
        if not path.startswith("/api/") or "?" in path or "%" in path or ".." in path or "\\" in path:
            raise LedgerToolError("请求的业务对象无效。", "invalid_target")
        query = {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in params.items() if v is not None}
        response = self._client.open(path, method=method, query_string=query, json=body)
        payload = response.get_json(silent=True)
        if not 200 <= response.status_code < 300:
            error = payload if isinstance(payload, dict) else {}
            detail = error.get("detail") or error.get("error") or "Ledger 无法完成本次操作。"
            if not isinstance(detail, str) or response.status_code >= 500 or any(
                    part in detail for part in (str(self.root), str(self.binding.data_home), "Traceback")):
                detail = "Ledger 暂时无法处理此请求，请查看本机应用中的状态。"
            raise LedgerToolError(detail[:600], error.get("code") or error.get("reason") or "ledger_request_failed",
                                  response.status_code)
        if payload is None:
            raise LedgerToolError("Ledger 未返回预期的业务回执。", "invalid_receipt")
        return payload

    def get(self, path, **query):
        return self._request("GET", path, query)

    def post(self, path, body, **query):
        if not re.fullmatch(r"/api/corrections/cor-[a-f0-9]{32}/(preview|execute)", path):
            return self._request("POST", path, query, body)
        self.main_root(None)
        # The existing worker validates its launcher's identity through commit.
        # A short-lived stdio client cannot own that lease. An isolated one-shot
        # process admits the request and stays alive until Ledger's watcher exits.
        helper = Path(__file__).with_name("mcp_job_owner.py")
        flags = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
                 if os.name == "nt" else {"start_new_session": True})
        owner = subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", str(helper)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True, encoding="utf-8", **flags)
        try:
            with owner.stdin:
                json.dump(dict(code=str(self.code_root), home=str(self.binding.data_home),
                               ledger=self.binding.ledger_id, root=str(self.root), identity=self.identity,
                               installation=str(self.binding.installation) if self.binding.installation else None,
                               version=self.binding.installed_version,
                               installation_id=self.binding.installation_id,
                               sdk=str(self.binding.sdk) if self.binding.sdk else None,
                               grant=self.binding.grant, access=self.binding.access,
                               path=path, body=body, query=query), owner.stdin)
            with owner.stdout:
                line = owner.stdout.readline()
            if not line:
                raise LedgerToolError("连接已中断，请用原草稿编号核实任务。", "job_status_unknown", 409)
            result = json.loads(line)
        finally:
            threading.Thread(target=owner.wait, daemon=True).start()
        if "error" in result:
            raise LedgerToolError(result["error"], result["code"], result["status"])
        return result["value"]

    def patch(self, path, body, **query):
        return self._request("PATCH", path, query, body)

    def put(self, path, body, **query):
        return self._request("PUT", path, query, body)
