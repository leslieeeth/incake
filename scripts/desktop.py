""
































































# 全仓库账本文件 I/O 实测已全部显式传 `encoding="utf-8"`（逐个核对过




































import os
import locale
import sys

_REEXEC_GUARD = "_LEDGER_DESKTOP_UTF8_REEXEC"


def _ensure_utf8_mode():
    ""












    if sys.flags.utf8_mode or os.environ.get(_REEXEC_GUARD):
        return False
    if getattr(sys, "frozen", False):
        return False  # 冻结后重新拉起也不会有任何效果，见上面大段注释
    import subprocess
    env = dict(os.environ, PYTHONUTF8="1")
    env[_REEXEC_GUARD] = "1"
    cmd = [sys.executable, os.path.abspath(__file__), *sys.argv[1:]]
    r = subprocess.run(cmd, env=env)
    sys.exit(r.returncode)


def _force_utf8_console():
    ""











    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            pass









import ctypes  # noqa: E402
import json  # noqa: E402
import signal  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

WINDOWS = os.name == "nt"

# 开发期：desktop.py 与 webapp.py 同在 scripts/ 下，直接 import 就够；
# 但仍显式补一遍 sys.path（webapp.py 顶部也会做同样的事），因为
# `from core.workspaces import data_home` 要先于 `import webapp` 也能跑通
# ——不依赖"谁先 import 谁"的顺序。冻结后 PyInstaller 自带的
# FrozenImporter 已经能解出所有被静态分析到的模块，这段不需要也不会跑。
if not getattr(sys, "frozen", False):
    _REPO_ROOT = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(_REPO_ROOT / "scripts"))
    sys.path.insert(0, str(_REPO_ROOT))

from core import workspaces  # noqa: E402
from core.runs import _pid_alive  # noqa: E402  （复用坑 33/30 已验证的探活实现）
from core.workspaces import data_home  # noqa: E402

APP_TITLE = "incake"
LOCK_NAME = "desktop.lock"
MAIN_LEDGER_NAME = "主账本"


# ── 首次启动：这台机器上的主账本住哪 ─────────────────────────────
#
# 桌面形态与「在仓库里跑 scripts/web.ps1」的唯一实质差别就是这一件事：
# 绿色包的代码目录里**一个 .bean 都没有**（`build_portable.py` 的账本数据
# 硬闸保证了这点），所以「主账根回落代码根」这条既有兼容路径在这里会
# 落到一个根本不是账本的目录上。
#
# **不另造一套解析**：解析仍然只有 `core/workspaces.py` 那一套，web 层
# （`api_ops._main_root()`）与本文件读的是同一张注册表。本函数只在注册表
# 还没有主账本时补一次**建账**，补完之后一切照旧走既有解析。
#
# 判据用「代码根像不像一个账本」（`workspaces.exists()`，即有没有
# main.bean），不用「是不是绿色包」这类模式开关——开发机的仓库根有
# main.bean，这里必定原样返回、零行为变化；绿色包必定没有，走建账。
# 多一个「我是不是被打包了」的布尔量，就多一处会与现实脱节的状态。
def _bootstrap_main_ledger(app_root):
    """注册表没有主账本且代码根不是账本时，建一本空的并登记为 main。

    返回登记行；什么都没做时返回 None。

    目录固定 `<data_home>/ledgers/main/`——路径由保留 id 派生，不由任何
    输入决定（坑 29 推到账本这一层）。脚手架走 `workspaces.scaffold()`，
    与建账页、dist 出包**同一份实现**：accounts.bean/opening.bean 是空的
    自动块而不是一行注释，`booking.can_write()` 才判 True，用户一进去就是
    正常的建账引导而不是「请自己粘贴片段」（坑 40）。

    用 `scaffold()+register_main()` 而不是 `create_ledger()`：后者按名字
    铸 id，中文名铸出来的是 `ledger`（`_slug` 对非 ASCII 名字没有音译，
    退回 `ledger`），而「主账本」这个位置的 id 必须是保留字 `main`——
    `create_ledger()` 明确拒绝铸保留 id。硬凑的话会在注册表里留下两行
    指向同一个目录的登记，账本菜单当场显示两本一模一样的账。
    """
    doc = workspaces.load_registry()
    mid = doc.get("main")
    if mid and workspaces.get(mid):
        return None          # 已登记：与 web 完全同一条路径，本函数无事可做
    if workspaces.exists(app_root):
        return None          # 开发机仓库根：照旧回落它，逐字节零变化

    root = workspaces.data_home() / workspaces.LEDGERS_DIR / workspaces.MAIN_ID
    if not workspaces.exists(root):
        workspaces.scaffold(root, MAIN_LEDGER_NAME)
    row = workspaces.register_main(root, name=MAIN_LEDGER_NAME)
    print(f"·· 首次启动：已建空账本并登记为主账本 → {root}")
    return row


# ── 单例锁：能在进程崩溃后自愈 ────────────────────────────────────────
#
# 与 core/runs.py 的工作区级锁（防止同一账本被两个结账任务同时改）是
# 两回事——这里锁的是"这台机器上只准开一个桌面窗口"，粒度是整个应用、
# 不分账本（账本切换走应用内的账本菜单，不是靠开多个进程）。
# 自愈的判据完全借用 core.runs._pid_alive：锁文件存在但记录的 pid 已经
# 不在了（上次是被任务管理器强杀、蓝屏、拔电源），下一次启动直接覆盖，
# 不需要用户手动删锁文件。
class SingleInstance:
    def __init__(self, path):
        self.path = Path(path)
        self.acquired = False
        self._record = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                info = json.loads(self.path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                info = {}
            pid = info.get("pid")
            if pid and _pid_alive(int(pid)):
                return False
            # 陈旧锁：记录的进程已经不在了，自愈——直接覆盖，不报错
        payload = {"pid": os.getpid(), "started": time.time()}
        self.path.write_text(json.dumps(payload), encoding="utf-8")
        self._record = payload
        self.acquired = True
        return True

    def release(self):
        if not self.acquired:
            return
        try:
            if json.loads(self.path.read_text(encoding="utf-8")) == self._record:
                self.path.unlink()
        except (OSError, ValueError):
            pass
        finally:
            self.acquired = False


def _notify_duplicate():
    """重复启动时给用户一个**看得见**的提示（打包后是纯窗口程序，没有
    控制台，print 到 stderr 用户永远看不到）。"""
    msg = f"{APP_TITLE}已经在运行。\n请切换到已经打开的窗口，或先关闭它再重新启动。"
    if WINDOWS:
        MB_ICONINFORMATION = 0x40
        ctypes.windll.user32.MessageBoxW(0, msg, APP_TITLE, MB_ICONINFORMATION)
    else:
        print(msg, file=sys.stderr)


# ── Flask：复用 webapp 的 app 对象，随机空闲端口 ─────────────────────

def _serve(app):
    """用 werkzeug 的 make_server 而不是 app.run()：后者要么阻塞主线程，
    要么裸起一个不易拿到"实际绑定了哪个端口"的服务；make_server 绑定后
    立刻知道 server_port，且能从外部干净地 shutdown()，不必等它自己
    的循环轮询退出信号。"""
    from werkzeug.serving import make_server
    app.config["INCAKE_REQUIRE_SCOPE"] = True
    httpd = make_server("127.0.0.1", 0, app, threaded=True)
    port = httpd.server_port
    t = threading.Thread(target=httpd.serve_forever, daemon=True,
                          name="ledger-flask")
    t.start()
    return httpd, port






















def _shutdown(httpd, lock, exit_code=0):
    try:
        httpd.shutdown()
        httpd.server_close()
    except Exception:
        pass

    # 是否有本进程派生出去、可能还活着的结账子进程？只有起过任务才会
    # 有记录；没起过任务时 _procs 是空字典，直接走干净退出即可，不必
    # 整树杀——那是给"确实可能有孤儿风险"时才用的重手段。
    try:
        from core.runs import _procs as _active_child_procs
        from core.runs import kill_tree as _kill_tree
    except Exception:
        _active_child_procs, _kill_tree = {}, None

    # 注：两个 import 同在一个 try 里，任一失败都把 _procs 一起清空 →
    # 下面这个分支进不来，所以 WINDOWS 分支里 _kill_tree 必非 None。
    if _active_child_procs:
        if WINDOWS:
            try:
                _kill_tree(os.getpid())
            except Exception:
                pass
            # 上面这一下会把本进程也杀掉；正常情况下代码不会执行到这行
            # 之后。万一整树杀本身失败（例如权限问题），退化为下面
            # 兜底的 os._exit，好过挂在原地。
        else:
            for proc in list(_active_child_procs.values()):
                if proc.poll() is not None:
                    continue
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    try:
                        proc.kill()
                    except Exception:
                        pass
    lock.release()
    # os._exit 而不是 sys.exit：pywebview/werkzeug 起的非守护资源不保证
    # 都能被 GC 或图形库自己的收尾流程及时放开，直接终止进程是"关窗后
    # 确保退出、不留孤儿"这条验收里最不含糊的一种写法。
    os._exit(exit_code)


def _register_macos_termination(httpd, lock):
    """Cocoa Quit can terminate without returning from webview.start()."""
    if sys.platform != "darwin":
        return lambda: None
    from AppKit import NSApplicationWillTerminateNotification
    from Foundation import NSNotificationCenter

    center = NSNotificationCenter.defaultCenter()
    observer = center.addObserverForName_object_queue_usingBlock_(
        NSApplicationWillTerminateNotification, None, None,
        lambda notification: _shutdown(httpd, lock))

    def remove():
        center.removeObserver_(observer)

    return remove





















def _save_dialog_type(webview):
    ""
    fd = getattr(webview, "FileDialog", None)
    if fd is not None and hasattr(fd, "SAVE"):
        return fd.SAVE
    return getattr(webview, "SAVE_DIALOG", None)


def _normalize_dialog_result(res):
    """`create_file_dialog` 的返回值 → 单个路径字符串或 None。

    取消时返回 None，选中时可能返回路径字符串或只含该路径的元组。
    """
    if not res:
        return None
    if isinstance(res, str):
        return res
    try:
        return str(res[0])
    except (IndexError, TypeError):
        return None


class SaveDialogApi:
    ""


































    def __init__(self):
        self._window = None

    def pick_save_path(self, suggested_name="报表.xlsx", directory=""):
        """弹原生「另存为」，回 `{ok, path?, reason?}`。

        `reason` ∈ `unavailable`（这台机器上没有可用的对话框能力）/
        `cancelled`（用户按了取消）/ `error`（对话框自己炸了，附 detail）。
        三者前端处置不同：unavailable 要永久退回双轨的另一轨，cancelled
        什么都不做，error 该给用户看一句。
        """
        webview = sys.modules.get("webview")
        dialog_type = _save_dialog_type(webview) if webview else None
        win = self._window
        if win is None or dialog_type is None or not hasattr(
                win, "create_file_dialog"):
            return {"ok": False, "reason": "unavailable"}
        try:
            res = win.create_file_dialog(
                dialog_type, directory=directory or "",
                save_filename=suggested_name or "报表.xlsx",
                file_types=("Excel 工作簿 (*.xlsx)",))
        except Exception as e:                      # 图形层的问题不该炸壳
            return {"ok": False, "reason": "error", "detail": repr(e)}
        path = _normalize_dialog_result(res)
        if not path:
            return {"ok": False, "reason": "cancelled"}
        if not path.lower().endswith(".xlsx"):
            # 有的后端不替用户补后缀。补在这里而不是后端：后端那份
            # （report_export.parse_save_to）是防线，这份是体验。
            path += ".xlsx"
        return {"ok": True, "path": path}


class DesktopApi(SaveDialogApi):
    """Native window actions and two presentation preferences for this device."""

    def __init__(self, home, app_url=None):
        super().__init__()
        from core.composition.device_appearance import DeviceAppearance
        from core.composition.app_updates import UpdateCheck

        from core.composition.device_icons import DeviceIcons
        self._icons = DeviceIcons(home)
        self._appearance = DeviceAppearance(home)
        from core.composition.mcp_settings import desktop_mcp
        resources = Path(__file__).resolve().parents[2]
        self._updates = UpdateCheck(home, resources)
        self._app_url = app_url
        self._mcp = desktop_mcp(home, resources) if app_url else None
        if self._mcp:
            threading.Thread(target=self._mcp.sync, name="mcp-sync", daemon=True).start()

    def mcp_settings(self, action, value=None):
        if not self._mcp or self._window is None:
            return None
        from urllib.parse import urlsplit
        current = urlsplit(self._window.get_current_url() or "")
        if (current.scheme, current.netloc) != urlsplit(self._app_url)[:2] or not (
                current.path == "/app" or current.path.startswith("/app/")):
            return None
        return self._mcp.call(action, value)

    def channel_icons(self, action, value=None):
        return self._icons.call(action, value)

    def app_updates(self, action):
        return self._updates.call(action)

    def save_manual_template(self, language):
        """Write only the bundled blank template, exclusively to a native user selection."""
        from incake_connectors.manual_csv import template
        if language not in ("zh", "en"):
            return "error"
        dialog = _save_dialog_type(sys.modules.get("webview"))
        if dialog is None or self._window is None:
            return "unavailable"
        try:
            result = self._window.create_file_dialog(dialog, save_filename="incake-" + language + ".csv",
                                                     file_types=("CSV (*.csv)",))
            name = _normalize_dialog_result(result)
            if not name:
                return "cancelled"
            path = Path(name if name.lower().endswith(".csv") else name + ".csv")
            if not path.is_absolute():
                return "error"
            content = template(language)
            with path.open("xb") as out:
                out.write(content)
            return "saved"
        except FileExistsError:
            return "exists"
        except Exception:
            return "error"

    def appearance_preferences(self, value=None):
        return self._appearance.read() if value is None else self._appearance.save(value)


def save_dialog_capability():
    """壳的「另存为桥」是否可用（`--diag` 与验收脚本用，不起窗口）。

    只做**静态**判定：pywebview 能不能 import、SAVE 常量拿不拿得到、
    `Window.create_file_dialog` 在不在。真正弹窗要有显示环境，验收机上
    没有；但这三项全过就意味着桥在有显示环境的机器上必然接得上。
    """
    out = {"pywebview": False, "save_dialog_const": None,
           "create_file_dialog": False, "usable": False}
    try:
        import webview
    except ImportError as e:
        out["detail"] = repr(e)
        return out
    out["pywebview"] = True
    try:
        from importlib.metadata import version
        out["version"] = version("pywebview")
    except Exception:
        pass
    dt = _save_dialog_type(webview)
    out["save_dialog_const"] = None if dt is None else str(dt)
    out["create_file_dialog"] = hasattr(webview.Window, "create_file_dialog")
    out["usable"] = bool(dt is not None and out["create_file_dialog"])
    return out


def _legacy_dependencies():
    """打包工具不随应用分发；绑定的解释器也可能在构建后被改动。"""
    from importlib.metadata import distributions
    from importlib.util import find_spec
    import re

    modules = ("beancount", "beangulp", "fava", "beanprice", "beanquery", "pymupdf",
               "fitz", "tariochbctools", "camelot")
    installed = {re.sub(r"[-_.]+", "-", d.name).lower() for d in distributions() if d.name}
    legacy = installed.intersection((*modules, "camelot-py", "pymupdfb"))
    legacy.update(name for name in modules if find_spec(name) is not None)
    return sorted(legacy)


def _diag():
    """`--diag` 不起窗口，只把运行时事实打印出来（绿色包的 `诊断.bat`
    跑的就是它）。不是产品功能，是「起不来的时候看得见根因」的探针——
    P6 试产用它证伪冻结路线，P6b 之后继续用它验收绿色包与排障。
    """
    out = {}
    out["utf8_mode"] = sys.flags.utf8_mode
    out["sys_path"] = sys.path
    out["reexec_guard_env"] = os.environ.get(_REEXEC_GUARD)
    out["stdout_encoding"] = getattr(sys.stdout, "encoding", None)
    out["locale_preferred_encoding"] = locale.getpreferredencoding()
    try:
        from importlib.metadata import version
        import pdfminer.high_level
        out["pdfminer_import"] = f"ok, version={version('pdfminer.six')}"
    except Exception as e:
        out["pdfminer_import"] = f"FAIL: {e!r}"

    try:
        import ibflex, importers.ingestion
        out["ingestion_import"] = f"ok, ibflex={version('ibflex')}"
    except Exception as e:
        out["ingestion_import"] = f"FAIL: {e!r}"

    # 原生「另存为」桥：报表按需导出的 save_to 从哪来（F-36①）
    out["save_dialog"] = save_dialog_capability()

    out["frozen"] = bool(getattr(sys, "frozen", False))
    out["sys_executable"] = sys.executable
    out["meipass"] = getattr(sys, "_MEIPASS", None)

    # 数据根三件事：注册表在哪、主账本登记成什么、实际会用哪个目录。
    # 「起来了但看到的是空账/别人的账」这类问题的第一现场就在这三行。
    out["data_home"] = str(data_home())
    out["registry"] = str(workspaces.registry_path())
    reg = workspaces.load_registry()
    out["registry_main"] = reg.get("main")
    out["registry_ledgers"] = [r["id"] for r in reg.get("ledgers") or []]

    try:
        import webapp
        out["webapp_file"] = webapp.__file__
        out["webapp_ROOT"] = str(webapp.ROOT)
        webstatic_app = webapp.ROOT / "scripts" / "webstatic" / "app" / "index.html"
        out["webstatic_index_exists_at_ROOT_path"] = webstatic_app.exists()
        main_root = workspaces.main_root(webapp.ROOT)
        out["main_root_would_be"] = str(main_root)
        out["main_root_is_a_ledger"] = workspaces.exists(main_root)
    except Exception as e:
        out["webapp_import"] = f"FAIL: {e!r}"

    try:
        import core.journal.loader  # noqa: F401
        out["bean_check_impl"] = "进程内 core.journal.loader"
    except Exception as e:
        out["bean_check_impl"] = f"FAIL: core.journal.loader 进不来 {e!r}"


    out["js_api_surface"] = sorted(
        n for n in dir(DesktopApi(data_home())) if not n.startswith("_"))

    try:
        from core.runs import _venv_python


        cand = _venv_python(webapp.ROOT)
        out["runs_venv_python_would_use"] = str(cand)
        out["close_month_cmd_would_be"] = str(
            webapp.ROOT / "scripts" / "close_month.py")
        out["close_month_py_exists_there"] = (
            webapp.ROOT / "scripts" / "close_month.py").exists()
    except Exception as e:
        out["runs_venv_python"] = f"FAIL: {e!r}"

    for k, v in out.items():
        print(f"{k} = {v}")
    return 0


def main():
    # 坑 1/2 的两道处置，**必须是本函数的头两件事**，尤其要在 `--diag`
    # 分支之前：`_diag()` 的头一行打印的就是 `sys.flags.utf8_mode`，让它
    # 绕过重执行就等于让探针撒谎。放在这里而不是模块级，是因为
    # `_ensure_utf8_mode()` 会拿 `sys.argv[1:]` 重新拉起自己——模块级调用
    # 时那是 import 方的 argv，会挂死 import 它的进程（见文件顶部注释）。
    if _ensure_utf8_mode():
        return 0  # pragma: no cover — 上面已经 sys.exit，这行不会到达
    _force_utf8_console()
    # ── 到这里：开发期本进程已经是真 UTF-8 模式；冻结产物里控制台输出
    # 已经强制转 UTF-8，但 utf8_mode 本身仍是 0（见文件顶部大段注释与
    # docs/desktop-notes.md「硬骨头」）─────────────────────────────────

    legacy = _legacy_dependencies()
    if legacy:
        print("运行环境含遗留依赖，请更换运行环境：" + ", ".join(legacy), file=sys.stderr)
        return 1
    if "--diag" in sys.argv[1:]:
        return _diag()

    lock = SingleInstance(data_home() / LOCK_NAME)
    if not lock.acquire():
        _notify_duplicate()
        return 1

    try:
        import webapp

        if not webapp.app.config.get("LEDGER_STANDALONE_FIRST_RUN"):
            _bootstrap_main_ledger(webapp.ROOT)
            webapp.migrate_secrets()

        httpd, port = _serve(webapp.app)
        url = f"http://127.0.0.1:{port}/app"

        try:
            import webview
        except ImportError:
            # 没有 pywebview 可用的运行环境（比如本次验收时没有可用的
            # 图形/WebView2 环境）：退化成"确认 Flask 起来即可"，把地址
            # 打印出来，供验收脚本或用户自己在浏览器里打开。
            print(f"·· pywebview 不可用，退化为纯服务模式：{url}")
            print("·· 按 Ctrl+C 结束。")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
            _shutdown(httpd, lock)
            return 0

        api = DesktopApi(data_home(), url)
        window = webview.create_window(APP_TITLE, url=url, js_api=api,
                                        width=1280, height=860,
                                        min_size=(960, 600))
        # 对话框要挂在窗口上，必须回填。**字段名的下划线不能去掉**：
        # pywebview 会递归遍历 js_api 上每个公开的非可调用属性，回填成
        # `api.window` 会让它走进活的 WinForms 控件并整个应用挂死
        # （坑 167，SaveDialogApi 文档串里有完整的线程栈证据）。
        api._window = window
        remove_termination_observer = _register_macos_termination(httpd, lock)
        try:
            # The external Python runtime can supply its own Dock icon.
            icon = webapp.ROOT.parent / "incake.icns"
            if sys.platform == "darwin" and webapp.ROOT.name == "app" and icon.is_file():
                from Foundation import NSProcessInfo
                NSProcessInfo.processInfo().setProcessName_(APP_TITLE)
                webview.start(icon=str(icon))
            else:
                webview.start()
        finally:
            remove_termination_observer()
        # 走到这里 = 用户关掉了窗口（webview.start() 是阻塞调用，全部
        # 窗口关闭后才返回）。
        _shutdown(httpd, lock)
        return 0
    except BaseException:
        lock.release()
        raise


if __name__ == "__main__":
    sys.exit(main() or 0)
