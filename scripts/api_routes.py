"""结账操作的写入 API（Flask Blueprint）。

与 webapp.py 里既有的三个只读 API 分开：那三个每次请求都全量重新
parse main.bean，而本蓝图的轮询端点每 700ms 被调一次，**绝不能触碰
load_all()**——状态与日志全部来自 runs 的文件与内存注册表。

路由做薄转发，状态读写全在 core/runs.py 与 core/month_state.py：
这样测试只要把 root 指向 tmp_path 就能沙箱化。

错误表达：
  请求本身非法       → 4xx（JSON）
  任务业务失败       → 200 + body 带 exit_code
不用 5xx 表达业务失败——前端裸 .json() 遇到 Werkzeug 的 HTML 错误页会 reject。
"""

import hashlib
import io
import os
import re
import secrets
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

from flask import (Blueprint, Request, abort, current_app, jsonify, request,
                   send_file)
from werkzeug.exceptions import HTTPException, InternalServerError, NotFound

from core.contracts.report_export import ExportError
from core.application.channel_catalogue import supported_channels
from config import rules as rules_mod
from core.application import durable_estimates as durables_mod
from core import accounts_registry, hierarchy, n26_binding
from core.application import entry_commands as entries_mod
from core.application import account_setup as setup_mod
from core.application import upload_commands as uploads
from scripts import api_policy_routes, manual_csv_routes, statement_format_routes
from core.application import account_booking as booking
from core.application.account_availability import guard_not_deleted, retired_account_records, retired_accounts
from core.contracts.credential_values import CredentialConflict, CredentialError, VerificationFailed
from core.contracts.errors import DeleteError, InitializationError, WalletError
from core.application import month_status as month_state, review_commands
from core import review_query
from core.contracts.operation_paths import queue_path
from core.contracts.storage_values import ReadChangedError
from core.application import corrections
from core import source_admission, source_status
from core.contracts import source_evidence
from core.contracts.run_stages import CORRECTION_STAGES, STAGES
from core.contracts.errors import Busy, NotCancellable, ViewError

# openpyxl 工作簿的 MIME（下载流用）。写全名不用 "application/octet-stream"：
# 浏览器与桌面壳据此选默认打开方式，给错了用户拿到的是一个「未知文件」。
XLSX_MIME = ("application/vnd.openxmlformats-officedocument"
             ".spreadsheetml.sheet")

@dataclass(frozen=True)
class WorkspaceCommands:
    queries: object
    publication: object
    save_reporting_facts: Callable
    credential_save: Callable
    credential_verify: Callable
    credential_clear: Callable
    credential_status: Callable
    credential_add_needs: Callable
    credential_has_need: Callable
    upload_commands: object
    register_statement: Callable
    native_card_accounts: Callable
    update_entry: Callable
    create_entry: Callable
    delete_entry: Callable
    submit_voucher: Callable
    draft_create: Callable
    draft_update: Callable
    draft_list: Callable
    draft_detail: Callable
    draft_load: Callable
    investment_reward_review: Callable
    pending_investment_funding: Callable
    confirm_investment_funding: Callable
    confirm_reward_program: Callable
    directory: object
    demo: object
    account_erase: object
    prepare_export: Callable
    refresh_quotes: Callable
    outstanding_quote_reviews: Callable
    review_quote: Callable
    month_end_fx: Callable
    create: Callable
    lock: Callable
    assert_ready: Callable
    revision: Callable
    funding_choices: Callable
    run_queries: object
    cancel_run: Callable
    declare_coverage: Callable
    start_monthly: Callable
    initial_recovery: Callable
    initial_snapshot: Callable
    save_initialization: Callable
    confirm_initialization: Callable
    recover_initialization: Callable
    delete_plan: Callable
    delete_execute: Callable
    resume_delete: Callable
    write_account_block: Callable
    read_setup: Callable
    write_setup: Callable
    review_files: object
    correction_preview: Callable
    correction_execute: Callable
    correction_recover: Callable
    correction_cancel: Callable
    correction_receipt: Callable
    correction_rejection: Callable
    list_archives: Callable
    pin_archive: Callable
    retry_archive_retention: Callable
    estimate_files: object
    estimate_append: Callable


def _workspace_routes():
    return current_app.extensions["ledger.workspace_commands"]


bp = Blueprint("ops", __name__, url_prefix="/api")
api_policy_routes.mount(bp)

_READ_PREVIEWS = {"ops.post_queue_durable_preview", "ops.post_queue_prepaid_preview", "ops.post_manual_prepaid_preview", "ops.manual_csv_preview"}


@bp.errorhandler(corrections.CorrectionError)
def _correction_error(exc):
    return jsonify(error='Conflict' if exc.status==409 else 'Bad Request',code=exc.code,
                   detail=exc.detail,field=exc.field,**exc.extra),exc.status

MONTH_RE = re.compile(r"[0-9]{4}-[0-9]{2}")
# 阶段清单要与 core/runs.py:STAGES 一致——all 与 book 都曾漏掉过，
# 症状一模一样：任务能启动，状态/日志轮询全 400（界面日志白屏）
RUN_ID_RE = re.compile(r"[0-9]{4}-[0-9]{2}-(extract|apply|close|book|all|correction_preview|correction_execute|correction_recover)-[0-9]+")

LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")

# 上传路由的请求体上限（含 multipart 封装与表单字段的余量）
UPLOAD_BODY_LIMIT = uploads.MAX_UPLOAD_BYTES + 1024 * 1024
_UPLOAD_PATH_RE = re.compile(r"/api/uploads/[0-9]{4}-[0-9]{2}(?:/statement-preview)?/?$")


class UploadRequest(Request):
    """只给上传路由放宽请求体上限。

    Flask 的 `max_content_length` 是只读属性（读 app.config），没有按请求
    覆盖的口子。把 config 全局调大等于把 JSON 端点的 1 MiB 防线一并拆掉，
    而这类保护失效**没有任何症状**（坑 26 就是这么栽的）。故按路径分流：
    上传路由用自己的上限，其余一律沿用 config 里的值，由 Werkzeug 在
    读流阶段就拒掉超限请求，不会先把整个 body 缓进内存。
    """

    @property
    def max_content_length(self):
        if self.method == "POST" and _UPLOAD_PATH_RE.match(self.path or ""):
            return UPLOAD_BODY_LIMIT
        if self.method == "POST" and self.path in ("/api/statement-formats/registration-preview",
                                                   "/api/statement-formats/registration-confirm"):
            return 9 * 1024 * 1024
        if self.method == "POST" and self.path in ("/api/statement-formats/preview", "/api/statement-formats/confirm",
                                                   "/api/statement-formats/import-preview", "/api/statement-formats/import-confirm",
                                                   "/api/statement-formats/trial-preview"):
            return 5 * 1024 * 1024
        if self.method == "POST" and self.path == "/api/statement-formats/import":
            return 33 * 1024 * 1024
        return super().max_content_length


def _allowed_origins():
    ""







    host = (request.host or "").rsplit(":", 1)
    port = f":{host[1]}" if len(host) == 2 else ""
    allowed = {f"{scheme}://{h}{port}"
               for h in LOCAL_HOSTS for scheme in ("http", "https")}
    # 请求自己的 host 天然同源——容器部署（域名不是 localhost）时，
    # 只认本地三件套会把全部写请求 403（坑 26 的教训是不硬编码端口，
    # 这里同理不硬编码主机名）
    allowed |= {f"http://{request.host}", f"https://{request.host}"}
    return allowed










SID_COOKIE, WS_COOKIE = "ledger_sid", "ledger_ws"
SID_RE = re.compile(r"[0-9a-f]{16}")
COOKIE_AGE = 30 * 86400
DEMO_TTL_SECONDS = 24 * 3600     # 会话演示账寿命（自生成起）
DEMO_MAX = 30                    # 会话演示账总数上限（超出淘汰最旧）


def _app_root():
    """本次部署的锚：代码/演示工作区所在的根（register() 传进来的那个）。

    **会话演示账永远挂在这里**，与主账本搬不搬家无关——demo-<sid>/ 是
    部署级的临时物，不该跟着注册表跑到用户数据目录里去。
    """
    return Path(current_app.config["LEDGER_MAIN_ROOT"])


def _main_root():
    """主账本数据根：**注册表说了算**（core/workspaces.py）。

    没有注册表、或注册表没登记 main → 回落 `_app_root()`（= 仓库根），
    与迁移之前逐字节同行为。这条兼容是硬规则，有测试钉死。
    按请求读盘、不缓存——长驻 Flask 进程里固化配置是坑 23。
    """
    return _app_root() if _public_demo() else _workspace_routes().directory.main_root(_app_root())


def _session_sid():
    sid = request.cookies.get(SID_COOKIE, "")
    return sid if SID_RE.fullmatch(sid) else None


def _session_demo_root():
    """该会话可用的演示工作区：优先会话目录，退回遗留 demo/（本地作者）。"""
    main = _app_root()
    sid = _session_sid()
    if sid:
        d = main / f"demo-{sid}"
        if (d / "main.bean").exists():
            return d
    legacy = main / _workspace_routes().demo.DEMO_DIR
    if (legacy / "main.bean").exists():
        return legacy
    return None


SCOPE_HEADER = "X-Incake-Workspace"


def _desktop_selection():
    return None if _public_demo() else current_app.config.get("INCAKE_SELECTION")


def _selection():
    """One physical book per request, including after the write lock is taken."""
    requested = request.cookies.get(WS_COOKIE)
    desktop = _desktop_selection()
    if desktop and requested != "demo":
        requested = desktop.restore(_workspace_routes().directory, requested, request.cookies.get("incake_book"))
        if not requested:
            return None
    requested = requested or "main"
    if requested == "main":
        root = _main_root()
        if root != _app_root() and not (root / "main.bean").is_file():
            return None
    elif requested == "demo":
        root = _session_demo_root()
        if root is None or (_session_sid() and root.name != f"demo-{_session_sid()}"):
            return None
    else:
        root = _registered_root(requested)
        if root is None:
            return None
    try:
        physical = root.resolve(strict=True)
        stat = physical.stat()
    except OSError:
        return None
    key = repr((requested, os.path.normcase(str(physical)), stat.st_dev, stat.st_ino))
    return requested, physical, hashlib.sha256(key.encode()).hexdigest()


def _root():
    pinned = request.environ.get("_incake_selection")
    if pinned:
        return pinned[1]
    # A legacy read can still discover the default book. Writes are pinned
    # before dispatch, and unavailable or stale targets never use this branch.
    selection = _selection()
    return selection[1] if selection else _main_root()


def _scope_error():
    return jsonify(error="Conflict", code="workspace_changed",
                   detail="账本已切换或不可用，请核对后再继续。"), 409


def _pin_workspace():
    if not request.path.startswith("/api/") or request.method == "OPTIONS":
        return None
    if request.path == "/api/workspace":
        return None  # explicit selection must remain available for recovery
    writing = request.method not in ("GET", "HEAD")
    if writing and (request.headers.get("Sec-Fetch-Site") == "cross-site" or
                    request.headers.get("Origin") and request.headers["Origin"] not in _allowed_origins()):
        return jsonify(error="Forbidden", detail="跨站请求被拒绝"), 403
    if _public_demo() and (request.path == "/api/ledgers" or request.path.startswith("/api/ledgers/")):
        return jsonify(error="Forbidden", detail=_PUBLIC_DEMO_MSG), 403
    expected = request.headers.get(SCOPE_HEADER)
    # Local headless tools without a workspace cookie can address the fixed
    # primary root. A browser or any cookie-selected book must name its scope.
    required = writing and (WS_COOKIE in request.cookies or "Sec-Fetch-Mode" in request.headers
                            or "Referer" in request.headers or current_app.config.get("INCAKE_REQUIRE_SCOPE"))
    if not expected and not required and request.path == "/api/ledgers":
        # Local factory creation does not operate on the active ledger.
        return None
    if required and not expected:
        return _scope_error()
    selected = _selection()
    if not selected and _desktop_selection() and request.path not in ("/api/workspaces", "/api/ledgers"):
        return _scope_error()
    if (writing or expected is not None) and (not selected or
            expected is not None and expected != selected[2]):
        return _scope_error()
    if selected:
        request.environ["_incake_selection"] = selected
    return None


def _check_pinned_write():
    if request.method in ("HEAD", "GET", "OPTIONS"):
        return None
    selected = request.environ.get("_incake_selection")
    if selected and selected != _selection():
        return _scope_error()
    return None


def _registered_root(wid):
    """注册表账本 id → 数据根；不认识、或目录已不在则 None（回落主账本）。"""
    if _public_demo():return None
    row = _workspace_routes().directory.get(wid)
    if row is None:
        return None
    root = Path(row["root"])
    return root if _workspace_routes().directory.exists(root) else None


def resolve_root():
    """给 webapp.py 的三个只读 API 用——两边必须同一套解析，才不会
    出现「流程页在演示账、总览在主账」的劈叉。"""
    return _root()


def _json_error_body(e):
    """HTTPException → (JSON, code)，默认英文文案换成能行动的中文。

    404 且 description 还是 Werkzeug 默认值 = **这个 URL 没匹配到任何路由**
    （仓库里所有主动 abort(404) 都带中文说明）。最常见的成因是前端是新的、
    后端进程还是旧的（服务故意不开 reloader，坑 33）——直接把处置写进文案。
    """
    desc = e.description
    if e.code == 404 and desc == NotFound.description:
        desc = (f"服务端没有这个地址（{request.path}）。若刚更新过程序，"
                "多半是旧的服务进程还在运行——重启本地服务（scripts\\web.ps1）再试")
    elif e.code == 500 and desc == InternalServerError.description:
        desc = "服务内部错误：处理这次请求时程序抛了异常，详情在服务运行终端的日志里"
    elif e.code == 413 and _UPLOAD_PATH_RE.match(request.path or ""):
        # 上传路由在读流阶段就被拒（体积远超上限）：与 `uploads.save` 的
        # 超限文案同一句话，不让用户看到 Werkzeug 的英文默认值
        desc = (f"文件超过上限 {uploads.MAX_UPLOAD_BYTES // 1048576} MB，应用读不了"
                "这么大的文件。账单导出件通常只有几百 KB，请确认选的是账单本身")
    return jsonify(error=e.name, detail=desc), e.code


@bp.errorhandler(HTTPException)
def _json_errors(e):
    """/api/* 的错误一律 JSON——默认的 Werkzeug HTML 会让前端 .json() 炸。"""
    return _json_error_body(e)


@bp.before_request
def _guard():
    """副作用请求的同源校验（挡浏览器跨站 POST）。

    本应用无 cookie、无 SECRET_KEY，token 式 CSRF 既要自建存储又防不住
    真正的风险面。此口径仅适用于「本地单用户」；**走向多租户时不成立**，
    届时需要真会话鉴权 + SameSite + CSRF token，并把内存注册表换成带
    owner 的持久任务表——那是产品决策，不在实现层顺手决定。
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    origin = request.headers.get("Origin")
    if origin and origin not in _allowed_origins():
        abort(403, f"跨站请求被拒绝（来源 {origin}，本机为 {request.host}）")
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        abort(403, "跨站请求被拒绝")
    return None


@bp.before_request
def _wallet_account_boundary():
    path=request.path
    account_path=(path.startswith(('/api/setup','/api/accounts','/api/booking','/api/uploads'))
                  or (path in ('/api/policy','/api/policy/recovery')
                      and request.method not in ('GET','HEAD','OPTIONS')))
    bridge_body = request.get_json(silent=True) if request.endpoint == 'ops.queue_transfer_bridge' and request.method == 'POST' else None
    bridge_preview = isinstance(bridge_body, dict) and bridge_body.get('action') == 'preview'
    money_write=(request.method not in ('GET','HEAD','OPTIONS') and not bridge_preview
                 and request.endpoint not in _READ_PREVIEWS
                 and path.startswith(('/api/queue','/api/entries','/api/runs','/api/prices','/api/policy','/api/durables')))
    if not account_path and not money_write:
        return None
    root=_root()
    try:
        if account_path:
            manager=_workspace_routes().lock(root)
            request.environ['_ledger_wallet_root']=manager.__enter__()
            request.environ['_ledger_wallet_lock']=manager
            if conflict := _check_pinned_write():
                return conflict
        if not (path=='/api/setup/assets' and request.method=='POST'):
            _workspace_routes().assert_ready(root)
    except WalletError as e:
        return _wallet_error(e)
    return None


@bp.teardown_request
def _release_wallet_boundary(error=None):
    manager=request.environ.pop('_ledger_wallet_lock',None)
    if manager is not None:
        manager.__exit__(None,None,None)


def _month_or_400(month):
    if not MONTH_RE.fullmatch(month or ""):
        abort(400, f"月份格式应为 YYYY-MM：{month}")
    return month


def _run_id_or_400(run_id):
    if not RUN_ID_RE.fullmatch(run_id or ""):
        abort(400, "任务号格式非法")
    return run_id


# ── 月度状态 ────────────────────────────────────────────────────

def _run_view(meta):
    """Keep process commands, filesystem paths and worker output out of UI data."""
    if meta is None:
        return None
    fields = ("run_id", "month", "stage", "correction_id", "phase", "started", "finished",
              "running", "cancellable", "cancelled", "exit_code", "extract_outcome", "source_results")
    return {key: meta[key] for key in fields if key in meta}


def _correction_view(result):
    return {**result, "run": _run_view(result["run"])} if "run" in result else result


@bp.get("/months")
def list_months():
    root = _root()
    if request.args.get("view") == "navigation":
        from core.application.month_status import navigation
        bindings = _workspace_routes()
        return jsonify(navigation(root, queries=bindings.queries, pending_funding=bindings.pending_investment_funding))
    active = _workspace_routes().run_queries.active(root)
    states = {}

    def state_for(month):
        # Reuse only inside this response: navigation, list and current must
        # consume the same complete state, without repeating refund validation.
        if month not in states:
            bindings = _workspace_routes()
            states[month] = month_state.month_state(root, month, queries=bindings.queries,
                                                   pending_funding=bindings.pending_investment_funding)
        return states[month]

    from core.application.month_status import month_index
    cur, known = month_index(root, state_for=state_for, queries=_workspace_routes().queries)
    return jsonify(
        months=[state_for(m) for m in known],
        active_run=_run_view(active),
        # 「现在该做哪个月」——打开应用直接落到它，而不是先看一张列表
        # 再自己判断该点哪行。null = 全新工作区，该去建账
        current_month=cur,
        # **连状态一起给**：全部已结账时 current_month 是"次月"，那个月份
        # 目录还不存在、不在 known_months 里。前端若去列表里找它会找不到，
        # 导航徽章就哑了——而"下一个月"恰恰是最该被引导的场景。
        current=state_for(cur) if cur else None,
    )


@bp.get("/months/<month>")
def month_detail(month):
    root = _root()
    _month_or_400(month)
    bindings = _workspace_routes()
    st = month_state.month_state(root, month, queries=bindings.queries, pending_funding=bindings.pending_investment_funding)
    if st.get("first_close_hint"):
        st["hint_scope"] = bindings.queries.source_reads.workspace_key(root)
    st["runs"] = [_run_view(row) for row in bindings.run_queries.history(root, month, limit=10)]
    st["active_run"] = _run_view(bindings.run_queries.active(root))
    return jsonify(st)


@bp.get("/months/<month>/review-issues")
def month_review_issues(month):
    from decimal import Decimal
    from core.application.month_review_issues import collect
    month, root, bindings = _month_or_400(month), _root(), _workspace_routes()
    result = collect(root, month, queries=bindings.queries)
    location = f"/app/portfolio?month={month}#investment-reward-evidence"
    try:
        rewards = bindings.investment_reward_review(root, month, hinted=request.args.getlist("candidate_id")[:100])
    except corrections.CorrectionError as exc:
        if exc.code != "investment_evidence_changed":
            raise
        result["items"].append(dict(code=exc.code, object="投资活动", amount=None, currency=None, detail=exc.detail,
                                    action="核对投资活动", href=location, severity="review"))
    else:
        by_id = {row["id"]: row for row in rewards["candidates"]}
        events = {row["id"]: row for row in rewards["events"]}
        deficits = {(row["account"], row["currency"], Decimal(row["amount"])): index
                    for index, row in enumerate(result["items"]) if row["code"] == "cash_negative"}
        for issue in rewards["issues"]:
            matches = [by_id[key] for key in issue["candidate_ids"] if key in by_id]
            item = matches[0] if len(matches) == 1 else {}
            event = events.get(issue.get("event_id"), {})
            funding = issue["code"] == "investment_reward_funding"
            if funding and not matches:
                if rewards["posting_required"]:
                    action, href = None, None
                    issue = {**issue, "detail": "购股资金确认已保存，更新入账后再核对期末现金。"}
                else:
                    action, href = "核对投资现金与期末余额", f"/app/month/{month}?step=2#rv-balances"
            else:
                action, href = ("核对购股资金" if funding else "核对投资活动"), location
            row = {**issue, "object": issue.get("object") or item.get("symbol") or event.get("label") or "投资活动",
                   "amount": issue.get("amount", item.get("amount")),
                   "currency": issue.get("currency", item.get("currency")),
                   "action": action, "href": href, "severity": "blocking" if funding and not rewards["read_only"] else "review"}
            duplicate = (deficits.get((row["account"], row["currency"], Decimal(row["amount"])))
                         if funding else None)
            if duplicate is None:
                result["items"].append(row)
            else:
                row["detail"] = "账面期末余额为负。" + row["detail"]
                row["related_codes"] = ["cash_negative"]
                result["items"][duplicate] = row
    if (not _public_demo() and any((row.get('reporting_issue') or {}).get('use', {}).get('fetch')
                                  for row in result['items'])):
        from core.adapters.legacy_read_identity import root_key
        result['rate_scope'] = root_key(root)
    return jsonify(result)


@bp.post("/months/<month>/review-facts")
def month_review_facts(month):
    from core.application.month_review_issues import save
    _write_guard()
    bindings = _workspace_routes()
    try:
        return jsonify(save(_root(), _month_or_400(month), request.get_json(silent=True),
                            queries=bindings.queries, guard=bindings.publication, write_facts=bindings.save_reporting_facts))
    except ViewError as exc:
        return jsonify(detail=str(exc), field=exc.field), exc.status


# ── 任务 ────────────────────────────────────────────────────────

@bp.get("/sources/<month>")
def list_sources(month):
    return jsonify(source_status.sources(_root(), _month_or_400(month), queries=_workspace_routes().queries))


@bp.post("/sources/<month>/coverage")
def declare_source_coverage(month):
    if _public_demo():
        abort(403, "公开演示不允许确认原件覆盖。")
    return jsonify(_workspace_routes().declare_coverage(_root(), _month_or_400(month), request.get_json(silent=True)))


@bp.post("/runs")
def start_run():
    # 任务在**当前工作区**上跑：runs.py 会把 root 注入子进程的 LEDGER_ROOT，
    # 整条脚本链（close_month 及其孙进程）随之读写该工作区（坑 35 的正解——
    # 曾经这里是一刀切禁止演示账跑任务，但每个账本必须能独立结账）。
    root = _root()
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400, "请提供月份和任务。")
    month = _month_or_400(body.get("month"))
    stage = body.get("stage")
    if stage not in STAGES or stage in CORRECTION_STAGES:
        abort(400, f"阶段应为 {'/'.join(STAGES)} 之一：{stage}")
    if "scope" in body and (stage not in ("extract", "all") or body["scope"] is None):
        raise source_evidence.error("仅识别任务可选择来源。", "scope", 400)
    from core.application import extraction_versions as extract_versions
    try:
        meta = _workspace_routes().start_monthly(root, current_app.config["LEDGER_SCRIPTS_ROOT"], month, stage, body.get("scope"))
    except extract_versions.OutdatedExtraction as exc:
        abort(409, str(exc))
    except Busy as e:
        # 409：不是请求错误，是资源被占用；前端应提示「已有任务在跑」
        abort(409, str(e))
    except WalletError as e:
        raise corrections.CorrectionError(str(e), code="ledger_busy", status=409) from e
    except FileNotFoundError as e:
        abort(500, f"无法启动解释器：{e}")
    return jsonify(_run_view(meta)), 201


@bp.get("/runs")
def list_runs():
    month = request.args.get("month")
    if month:
        _month_or_400(month)
    queries = _workspace_routes().run_queries
    return jsonify(runs=[_run_view(row) for row in queries.history(_root(), month, limit=20)],
                   active_run=_run_view(queries.active(_root())))


@bp.get("/runs/<run_id>/status")
def run_status(run_id):
    """仅返回界面需要的状态与来源结果，不打开进程日志。"""
    _run_id_or_400(run_id)
    meta = _workspace_routes().run_queries.read_meta(_root(), run_id)
    if meta is None:
        abort(404, "没有这个任务")
    return jsonify({key: meta.get(key) for key in (
        "run_id", "running", "exit_code", "cancelled", "extract_outcome", "source_results")})


@bp.get("/runs/<run_id>")
def run_tail(run_id):
    """诊断用的增量日志，保留原有偏移量契约。"""
    _run_id_or_400(run_id)
    try:
        offset = int(request.args.get("offset", 0))
    except ValueError:
        abort(400, "offset 必须是整数")
    if _workspace_routes().run_queries.read_meta(_root(), run_id) is None:
        abort(404, "没有这个任务")
    return jsonify(_workspace_routes().run_queries.tail(_root(), run_id, offset))


@bp.post("/runs/<run_id>/cancel")
def cancel_run(run_id):
    _run_id_or_400(run_id)
    try:
        return jsonify(_run_view(_workspace_routes().cancel_run(_root(), run_id)))
    except KeyError:
        abort(404, "没有这个任务")
    except NotCancellable as e:
        abort(409, str(e))




@bp.post("/prices/refresh")
def post_prices_refresh():
    ""



















    if _public_demo():
        abort(403, "公网演示站不提供行情刷新（演示账本没有真实行情凭据）")

    day = date.today().isoformat()
    try:
        result, prices_as_of = _workspace_routes().refresh_quotes(_root(), day)
    except WalletError as error:
        return _wallet_error(error)
    except corrections.CorrectionError as error:
        if error.code == "prices_run_active":
            abort(409, error.detail)
        raise

    written = [{"symbol": sym, "date": d, "price": str(price), "ccy": quote}
               for d, sym, price, quote in result["to_write"]]
    return jsonify(written=written, skipped_same_day=result["skipped_same_day"],
                   warnings=result["warnings"],
                   corporate_actions=result["corporate_actions"],
                   prices_as_of=prices_as_of)


@bp.get("/prices/reviews")
def get_quote_reviews():
    return jsonify(reviews=[] if _public_demo() else _workspace_routes().outstanding_quote_reviews(_root()))


@bp.post("/prices/reviews")
def post_quote_review():
    if _public_demo():
        abort(403, "公网演示站不提供行情确认")
    body = request.get_json(silent=True)
    if (not isinstance(body, dict) or body.keys() != {"review_id", "decision"}
            or body["decision"] not in ("accept", "keep") or not isinstance(body["review_id"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", body["review_id"])):
        return jsonify(error="Bad Request", detail="请选择有效的行情复核事项"), 400
    return jsonify(_workspace_routes().review_quote(_root(), body["review_id"], body["decision"]))


@bp.post("/prices/month-end-fx/<month>")
def post_month_end_fx(month):
    """Fetch and record one officially dated month-end exchange rate."""
    _month_or_400(month)
    if _public_demo():
        abort(403, "公网演示站不提供行情刷新")
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("currency"), str) or set(body) - {"currency", "reporting"}:
        return jsonify(error="Bad Request", detail="请选择需要补齐月末汇率的币种", field="currency"), 400
    options = {}
    if "reporting" in body:
        reporting = body["reporting"]
        if (not isinstance(reporting, dict) or set(reporting) != {"ledger", "month", "date", "base"}
                or any(not isinstance(value, str) for value in reporting.values())
                or not re.fullmatch(r"[0-9a-f]{64}", reporting["ledger"])
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", reporting["date"])
                or not re.fullmatch(r"[A-Z]{3}", reporting["base"])):
            return jsonify(error="Bad Request", detail="本次汇率依据无效，请重新读取", field="reporting"), 400
        _month_or_400(reporting["month"])
        options["reporting"] = reporting
    try:
        return jsonify(_workspace_routes().month_end_fx(_root(), month, body["currency"], **options))
    except WalletError as error:
        return _wallet_error(error)











_EXPORT_BLOCKING_STAGES = ("apply", "close", "book", "all")

# 阶段名转人话。`STAGES` 是内部英文枚举（extract/apply/close/book/all），
# 直接印在错误提示里等于让用户去猜自己刚点的按钮叫什么——「book 任务正在
# 运行」这句话，界面上根本没有一个叫 book 的东西。
_STAGE_CN = {"extract": "识别单据", "apply": "入账", "close": "结账",
             "book": "入账并出报表", "all": "全流程重跑"}


def _export_guard():
    """会改写账本/报表的任务正在跑 → 409。

    apply 正在重写月文件、close 正在跑月末计量与归档：此刻导出会拿到一
    本处在中间态的账，而导出件一旦落到用户桌面上就再没有「它其实是半截
    的」这条信息了。extract 只写审核队列、不动账本，放行。
    """
    act = _workspace_routes().run_queries.active(_root())
    if act and act.get("stage") in _EXPORT_BLOCKING_STAGES:
        stage = act.get("stage")
        abort(409, f"「{_STAGE_CN.get(stage, stage)}」正在运行，"
                   "它会改写账本，请等它结束再导出报表")


@bp.post("/reports/export")
def post_reports_export():
    """按需导出 Excel：`{month | range:{from,to}, tables[], save_to?}`。

    `save_to` 给了 → 落盘并回 `{saved, path, tables, sheets, months}`；
    缺省 → 直接回 xlsx 下载流（Content-Disposition 带规范中文文件名）。
    """
    root = _root()
    _export_guard()
    body = request.get_json(silent=True) or {}
    try:
        export = _workspace_routes().prepare_export(root, body)
    except ExportError as e:
        out = {"error": ("Not Found" if e.status == 404 else "Bad Request"),
               "detail": str(e), "field": e.field}
        if e.options is not None:
            out["options"] = e.options
        return jsonify(out), e.status

    save_to = export.destination
    if save_to is not None:
        try:
            export.workbook.save(save_to)
        except OSError as e:
            # 目录存在、权限也过了，仍然写不下去（盘满、文件被 Excel 占着、
            # 路径超长…）。这些只有真写一次才知道，所以预检之外还要接住。
            return jsonify(error="Bad Request", field="save_to",
                           detail=f"文件没能写下去（磁盘已满、文件正被 Excel "
                                  f"打开、或路径过长）：{e}"), 400
        return jsonify(saved=True, path=str(save_to), **export.metadata)

    buf = io.BytesIO()
    export.workbook.save(buf)
    buf.seek(0)
    resp = send_file(
        buf, mimetype=XLSX_MIME, as_attachment=True,
        download_name=export.filename)
    # 表/月/来源随响应头一起给：下载流没有 JSON body，前端要在下载完成的
    # 提示里说清「导出的是 v7 的定稿数」就只能从头里取。
    resp.headers["X-Ledger-Export-Sheets"] = str(len(export.metadata["sheets"]))
    resp.headers["X-Ledger-Export-Months"] = ",".join(export.metadata["months"])
    return resp


# ── 审核队列 ────────────────────────────────────────────────────

@bp.get("/queue/<month>")
def get_queue(month):
    """队列全量。只读一个 YAML + 旁路 parse extracted——保持毫秒级。"""
    _month_or_400(month)
    root = _root()
    if source_evidence.index_path(root, month).is_file():
        source_admission.require_stage(root, month, "review", queries=_workspace_routes().queries)
    include_classified = request.args.get("include_classified")
    if include_classified not in (None, "0", "1"):
        abort(400, "include_classified 只能为 0 或 1")
    return jsonify(review_query.read_queue(root, month, include_classified=include_classified == "1",
                                          queries=_workspace_routes().queries))


@bp.get("/queue/<month>/refund-candidates")
def get_refund_candidates(month):
    from core.application import refund_queries as refund_links
    if not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", month):
        return jsonify(error="Bad Request", detail="月份格式应为 YYYY-MM", field="month"), 400
    entry_id = request.args.get("entry_id", "").strip()
    if not entry_id:
        return jsonify(error="Bad Request", detail="请选择本月真实退款事项", field="entry_id"), 400
    root = _root()
    if not queue_path(root, month).is_file():
        return jsonify(error="Not Found", detail="月份不存在", field="month"), 404
    try:
        with refund_links.read_scope():
            return jsonify(refund_links.candidates_payload(root, month, entry_id, files=_workspace_routes().queries.refund_files))
    except refund_links.RefundLinkError as exc:
        status = 404 if exc.code == "not_found" else 400
        return jsonify(error="Not Found" if status == 404 else "Bad Request",
                       detail=str(exc), field=exc.field, code=exc.code), status


@bp.post("/queue/<month>/durable-preview")
def post_queue_durable_preview(month):
    return _purchase_preview(month, prepaid=False)


@bp.post("/queue/<month>/prepaid-preview")
def post_queue_prepaid_preview(month):
    return _purchase_preview(month, prepaid=True)


def _purchase_preview(month, *, prepaid):
    _month_or_400(month)
    try:
        date.fromisoformat(month + "-01")
    except ValueError:
        return jsonify(error="Bad Request", detail="请选择有效的审核月份", field="month", code="invalid_month"), 400
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="Bad Request", detail="请提供有效的试算参数", field="decision", code="invalid_decision"), 400
    root = _root()
    queries = _workspace_routes().queries
    if source_evidence.index_path(root, month).is_file():
        source_admission.require_stage(root, month, "review", queries=queries)
    if prepaid and ("revision" not in body or body["revision"] != queries.correction_facts.review_revision(root, month)):
        raise corrections.CorrectionError("这笔交易已有变化，请重新读取再试算。", "revision", "queue_revision_conflict", 409)
    try:
        if any(key in request.args for key in ("locator", "correction_id", "draft_revision")):
            return jsonify(corrections.preview_voucher_purchase(
                root, month, body.get("entry_id"), body.get("decision", {}), locator=request.args.get("locator"),
                correction_id=request.args.get("correction_id"), draft_revision=request.args.get("draft_revision"),
                queries=queries, prepaid=prepaid))
        return jsonify(review_query.preview_purchase(root, month, body.get("entry_id"), body.get("decision", {}),
                                                      queries=queries, prepaid=prepaid))
    except ViewError as exc:
        return jsonify(error="Not Found" if exc.status == 404 else "Bad Request",
                       detail=str(exc), field=exc.field, code=exc.code), exc.status


def _write_guard():
    """并账进行中不许改队列——apply 正在按队列改写月文件。"""
    act = _workspace_routes().run_queries.active(_root())
    if act and act.get("stage") in ("apply", "book", "all", "close"):
        abort(409, "入账或结账任务正在进行，请等它跑完再改队列")


def _queue_write(fn):
    try:
        return jsonify(fn())
    except review_commands.RefundConflict as e:
        return jsonify(error="Conflict", code=e.code, field=e.field, detail=str(e)), 409
    except review_commands.Conflict as e:
        # 回传当前整份 doc，前端可逐条对比而不是盲目覆盖
        return jsonify(error="Conflict", reason="conflict", rev=str(e),
                       code="queue_revision_conflict", field="rev",
                       detail="确认队列已更新，请读取最新决定后重新保存",
                       doc=review_query.read_queue(_root(), request.view_args["month"], queries=_workspace_routes().queries)), 409
    except review_commands.Invalid as e:
        return jsonify(error="Bad Request", detail=str(e), field=e.field), 400


def _current_n26_source(root, month, queries):
    sources = source_status.sources(root, month, queries=queries)["sources"]
    return next((row for row in sources if row["channel_id"] == "n26" and row["status"] == "current"), None)


@bp.post("/queue/<month>/n26-transfer-link")
def post_n26_transfer_link(month):
    from core import n26_transfer_links, periods
    _month_or_400(month)
    root = _root()
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400, "请选择本笔银行明细对应的凭证。")
    with _workspace_routes().lock(root):
        _imports_write_guard()
        queries = _workspace_routes().queries
        periods.require_unissued(root, month, queries=queries)
        # A replacement can invalidate a previously selected receipt. Its guarded
        # withdrawal must remain available while a fresh extraction is pending.
        if "voucher_ref" not in body or body["voucher_ref"] is not None:
            source_admission.require_stage(root, month, "review", queries=queries)
            if not _current_n26_source(root, month, queries):
                raise corrections.CorrectionError("请先识别本期最新的 N26 账单。", "month",
                                                  "n26_transfer_link_conflict", status=409)
        return jsonify(n26_transfer_links.select(root, month, body, queries=queries))



@bp.route("/queue/<month>/transfer-bridge", methods=["GET", "POST"])
def queue_transfer_bridge(month):
    from core.application import transfer_bridges
    _month_or_400(month)
    try:
        date.fromisoformat(month + '-01')
    except ValueError:
        abort(400, '请选择有效的审核月份。')
    root, workspace = _root(), _workspace_routes()
    workspace.publication.require(root)
    kwargs = dict(files=workspace.review_files, queries=workspace.queries)
    if request.method != 'POST':
        return _queue_write(lambda: transfer_bridges.options(root, month, request.args.get('entry_id'), **kwargs))
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get('action') not in ('preview', 'save', 'register_account'):
        abort(400, '请选择预览或保存两笔转账。')
    if body['action'] == 'preview':
        return _queue_write(lambda: transfer_bridges.preview(root, month, body, **kwargs))
    _write_guard()
    if body['action'] == 'register_account':
        _imports_write_guard()
        return _queue_write(lambda: transfer_bridges.register_account(
            root, month, body, **kwargs, write_block=workspace.write_account_block,
            publication_check=lambda root: workspace.publication.require(root, write=True),
        ))
    return _queue_write(lambda: transfer_bridges.save(root, month, body, **kwargs,
                        publication_check=lambda root: workspace.publication.require(root, write=True),
                        include_classified=request.args.get('include_classified') == '1'))


@bp.patch("/queue/<month>")
def patch_queue(month):
    """逐条写决定；`decisions[<id>] = null` = **撤销**这一笔的决定。

    `body.get("decisions") or {}` 的 `or` 只兜住整个 `decisions` 缺失/为空，
    单条的 `null` 原样透传下去——那正是撤销的载荷。
    """
    _month_or_400(month)
    include_classified = request.args.get("include_classified")
    if include_classified not in (None, "0", "1"):
        abort(400, "include_classified 只能为 0 或 1")
    _write_guard()
    root = _root()
    if source_evidence.index_path(root, month).is_file():
        source_admission.require_stage(root, month, "review", queries=_workspace_routes().queries)
    body = request.get_json(silent=True) or {}
    decisions = body.get("decisions")
    return _queue_write(lambda: review_commands.patch_decisions(
        root, month, body.get("rev"),
        decisions if isinstance(decisions, dict) else {}, files=_workspace_routes().review_files,
        queries=_workspace_routes().queries, include_classified=include_classified == "1"))


@bp.put("/queue/<month>/balances")
def put_queue_balances(month):
    _month_or_400(month)
    _write_guard()
    body = request.get_json(silent=True) or {}
    return _queue_write(lambda: review_commands.put_balances(
        _root(), month, body.get("rev"), body.get("balances") or {}, files=_workspace_routes().review_files,
        queries=_workspace_routes().queries, balance_view=request.args.get("view") == "balances"))


@bp.post("/queue/<month>/rule-preview")
def post_rule_preview(month):
    ""
    _month_or_400(month)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400, "请填写关键词和收支类别")
    return _queue_write(lambda: review_commands.rule_preview(
        _root(), month, body.get("keywords", []),
        body.get("account") or "", body.get("exclude_id"), queries=_workspace_routes().queries))


# ── 规则库（学到的自动分类规则：看得见、删得掉）──────────────────
#
# 规则从前只写不读：apply 阶段往 rules.yaml 追加，界面上再也见不到。
# 学错一条的后果是从此每个月都自动记错，而唯一的补救是「自己打开 yaml
# 改」——正是这套系统立志要消灭的东西。引擎全在 `config/rules.py`。

@bp.get("/rules")
def get_rules():
    ""

    return jsonify(rules_mod.list_rules(_root()))


@bp.post("/rules")
@bp.patch("/rules/<int:index>")
@bp.delete("/rules/<int:index>")
def change_rule(index=None):
    _accounts_write_guard()
    root = _root()
    body = request.get_json(silent=True)
    try:
        if request.method == "DELETE":
            rev = request.args.get("rev") or (body.get("rev") if isinstance(body, dict) else None)
            if not rev:
                return jsonify(error="Bad Request", field="rev",
                               detail="删规则必须带 rev（从 GET /api/rules 取）"), 400
            return jsonify(rules_mod.delete_rule(root, index, rev))
        if not isinstance(body, dict) or not isinstance(body.get("rev"), str):
            abort(400, "请先刷新分类规则")
        allowed = review_query.allowed_accounts(root) - retired_accounts(root)
        return jsonify(rules_mod.edit_rule(root, index, body, allowed=allowed))
    except rules_mod.DuplicateRule as exc:
        return jsonify(error="Bad Request", reason="duplicate_rule", index=exc.index,
                       field=exc.field, detail=str(exc)), 400
    except rules_mod.Conflict as e:
        return jsonify(error="Conflict", reason="conflict", rev=e.rev,
                       detail=str(e), rules=rules_mod.list_rules(_root())), 409
    except rules_mod.RuleError as e:
        return jsonify(error="Bad Request", detail=str(e), field=e.field), 400


@bp.get("/queue/<month>/book-balances")
def get_book_balances(month):
    """账面余额对照。**慢**（走全量 loader），前端异步取、失败不阻塞。"""
    _month_or_400(month)
    try:
        return jsonify(review_commands.book_balances(_root(), month, load_ledger=_workspace_routes().queries.load,
                                                    month_reads=_workspace_routes().queries.month_reads,
                                                    policy_files=_workspace_routes().queries.report_files.policy_files,
                                                    source_reads=_workspace_routes().queries.source_reads))
    except Exception as e:      # 账本有错时不该拖垮整个抄录页
        return jsonify(error="Unavailable", detail=f"算不出账面余额：{e}"), 200














def _entry_write_guard():
    """并账进行中不许改账——apply 正在按队列重写月文件的自动块，
    而手工区与改判决定都要在它算完之后才谈得上一致。"""
    act = _workspace_routes().run_queries.active(_root())
    if act and act.get("stage") in ("apply", "all", "close"):
        abort(409, f"{act.get('stage')} 任务正在运行（它要重写本月账本），"
                   "请等它结束再记账或改账")


manual_csv_routes.register(bp, _root, _workspace_routes, _entry_write_guard)


def _entry_write(fn):
    try:
        return jsonify(fn())
    except entries_mod.Conflict as e:
        return jsonify(error="Conflict", reason="conflict",
                       detail=str(e), version=e.version, entry=e.current), 409
    except entries_mod.EntryError as e:
        body = {"error": "Bad Request", "detail": str(e), "field": e.field}
        if e.options:
            body["options"] = e.options
        return jsonify(body), 400


def _entry_version(body):
    """「我看到的版本」：JSON body 优先，DELETE 允许走查询参数。"""
    v = (body or {}).get("version")
    return request.args.get("version") if v is None else v


@bp.post("/entries")
def post_entry():
    """手动记一笔。"""
    _entry_write_guard()
    body = request.get_json(silent=True) or {}
    return _entry_write(lambda: _workspace_routes().create_entry(_root(),body))


@bp.post("/entries/prepaid-preview")
def post_manual_prepaid_preview():
    from core.application import manual_prepayment
    try:
        return jsonify(manual_prepayment.preview(_root(), request.get_json(silent=True),
                                                 queries=_workspace_routes().queries))
    except entries_mod.EntryError as exc:
        return jsonify(error="Bad Request", detail=str(exc), field=exc.field), 400


@bp.post("/entries/preview")
def preview_entry():
    from core.adapters.market_quotes import fetch_fiat_acquisition
    from core.application import manual_double
    from core.domain.manual_block import META_ID

    root, bindings = _root(), _workspace_routes()
    bindings.publication.require(root)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise corrections.CorrectionError("请填写有效的记账内容。", "kind")
    body = dict(body)
    entry_id = body.pop("entry_id", None)
    version = body.pop("version", None)
    prior = None
    if entry_id is not None:
        if not isinstance(entry_id, str) or not entries_mod.MANUAL_ID_RE.fullmatch(entry_id):
            raise corrections.CorrectionError("请选择原有手工凭证。", "entry_id")
        found = bindings.queries.entry_files.manual_index(root).get(entry_id)
        if found is None:
            raise corrections.CorrectionError("该手工凭证已有变化，请重新读取。", "entry_id", "voucher_stale", 409)
        prior = found["txn"]
        if (prior.meta or {}).get(META_ID) != entry_id or entries_mod.version_of(entries_mod.content_of(prior)) != version:
            raise corrections.CorrectionError("该手工凭证已有变化，请重新读取。", "version", "voucher_stale", 409)
    prepared = manual_double.prepare(root, body, queries=bindings.queries, prior=prior, preview=True,
                                    fetch=None if _public_demo() else fetch_fiat_acquisition)
    return jsonify(manual_double.present(root, prepared, queries=bindings.queries))


@bp.patch("/entries/<entry_id>")
def patch_entry(entry_id):
    """改一笔。必须带「我看到的版本」（`version`），不符 409 附最新内容。"""
    _entry_write_guard()
    body = request.get_json(silent=True) or {}
    patch = {k: v for k, v in body.items() if k != "version"}
    return _entry_write(lambda: _workspace_routes().update_entry(
        _root(), entry_id, patch, body.get("version"), queries=_workspace_routes().queries))


@bp.delete("/entries/<entry_id>")
def delete_entry(entry_id):
    """删一笔（只删手动记的；账单进来的那些删不了，错误信息指路）。"""
    _entry_write_guard()
    body = request.get_json(silent=True) or {}
    return _entry_write(lambda: _workspace_routes().delete_entry(
        _root(), entry_id, _entry_version(body)))



@bp.before_request
def _correction_public_guard():
    if (request.path.startswith(('/api/corrections','/api/vouchers','/api/closes'))
            and request.method not in ('GET','HEAD','OPTIONS') and _public_demo()):
        abort(403,'公开演示不允许更正历史账本或回收报表')


@bp.get('/corrections/options')
def correction_options():
    months=request.args.getlist('months') or None
    return jsonify(corrections.options(_root(),request.args.get('date'),months,
        **{key:request.args.get(key) for key in ('kind','account_id','sub_account','currency','target_locator')}, queries=_workspace_routes().queries))


@bp.get("/investment-rewards/<month>")
def get_investment_reward_review(month):
    hinted = request.args.getlist("candidate_id")[:100]
    return jsonify(_workspace_routes().investment_reward_review(_root(), month, hinted=hinted))


@bp.post("/investment-rewards/<month>/programs")
def post_reward_program(month):
    return jsonify(_workspace_routes().confirm_reward_program(_root(), month, request.get_json(silent=True)))


@bp.post("/investment-rewards/<month>/funding")
def post_reward_funding(month):
    return jsonify(_workspace_routes().confirm_investment_funding(_root(), month, request.get_json(silent=True)))


def _receipt_schema(parameter, expected):
    raw = request.args.getlist(parameter)
    if raw and raw != [expected]:
        raise corrections.CorrectionError('回执协议无效或重复，请重试。', parameter,
                                          'unsupported_receipt_schema', 400)
    return bool(raw)


def _observation_intent():
    raw = request.args.getlist('intent_id')
    if raw and (len(raw) != 1 or not raw[0].strip() or len(raw[0]) > 200):
        raise corrections.CorrectionError('请重新核实指定的提交。','intent_id','receipt_context',400)
    return raw[0] if raw else None


def _receipt_write_intent(root, body):
    if request.args.getlist('receipt_ledger') != [_workspace_routes().queries.scopes.root_key(root)]:
        raise corrections.CorrectionError('提交归属的账本已切换，请回到原账本核实。','receipt_ledger','receipt_context',409)
    intent = body.get('idempotency_key') if isinstance(body, dict) else None
    if not isinstance(intent, str) or not intent.strip() or len(intent) > 200:
        raise corrections.CorrectionError('请重新核实指定的提交。','idempotency_key','receipt_context',400)
    return intent


@bp.get('/vouchers')
def get_voucher():
    from core.contracts import write_receipt as wire
    root = _root()
    named = _receipt_schema('observation_schema', wire.OBSERVATION_SCHEMA)
    intent = _observation_intent() if named else None
    locator=request.args.get('locator')
    if request.args.get('entry_id'):
        if locator:raise corrections.CorrectionError('请选择一种凭证寻址方式。','entry_id',status=400)
        from core import voucher_edit
        locator=voucher_edit.resolve(root,request.args['entry_id'],request.args.get('month'),request.args.get('source'), queries=_workspace_routes().queries)['locator']
    value = corrections.voucher(root, locator,
        correction_id=request.args.get('correction_id'),draft_revision=request.args.get('draft_revision'), queries=_workspace_routes().queries)
    if named:
        from core import voucher_edit
        if request.args.get('correction_id') or request.args.get('draft_revision'):
            raise corrections.CorrectionError('请在当前正式凭证核实备注。','target','receipt_context',409)
        value = {**value, **voucher_edit.observe(root, value, intent, queries=_workspace_routes().queries)}
    return jsonify(value)


@bp.post('/vouchers/adjust')
def adjust_voucher():
    from core import voucher_edit
    from core.contracts import write_receipt as wire
    root = _root()
    body = request.get_json(silent=True)
    named = _receipt_schema('receipt_schema', wire.WRITE_SCHEMA)
    if named and isinstance(body, dict) and body.get('phase') == 'save':
        _receipt_write_intent(root, body)
    value,status=_workspace_routes().submit_voucher(root,body,named=named)
    return jsonify(value),status


@bp.get('/source-review/<month>')
def source_review_read(month):
    from core import source_review
    return jsonify(source_review.public(source_review.review(_root(),month,
        manual_locator=request.args.get('manual_locator'),search=request.args.get('search'),
        include_nonexact=request.args.get('include_nonexact')=='true',months=request.args.getlist('months') or None,
        correction_id=request.args.get('correction_id'),draft_revision=request.args.get('draft_revision'), queries=_workspace_routes().queries)))


@bp.get('/corrections')
def list_corrections():
    return jsonify(_workspace_routes().draft_list(_root(),request.args.get('cursor'),request.args.get('limit',30)))


@bp.post('/corrections')
def create_correction():
    value,created=_workspace_routes().draft_create(_root(),request.get_json(silent=True))
    return jsonify(value),201 if created else 200


@bp.get('/corrections/<cid>')
def get_correction(cid):
    from core.contracts import write_receipt as wire
    root = _root()
    named = _receipt_schema('observation_schema', wire.OBSERVATION_SCHEMA)
    result = _workspace_routes().draft_detail(root, cid)
    if named:
        result = {**result, **_workspace_routes().correction_receipt(root, cid, _observation_intent())}
    return jsonify(result)


@bp.put('/corrections/<cid>')
def put_correction(cid):
    return jsonify(_workspace_routes().draft_update(_root(),cid,request.get_json(silent=True)))


@bp.post('/corrections/<cid>/preview')
def preview_correction(cid):
    result = _workspace_routes().correction_preview(_root(),cid,request.get_json(silent=True))
    return jsonify(_correction_view(result)),202


@bp.get('/corrections/<cid>/preview')
def read_correction_preview(cid):
    value=_workspace_routes().draft_detail(_root(),cid)
    return jsonify(state=value['correction']['state'],preview=value['preview'],
                   run_id=(_workspace_routes().draft_load(_root(),cid).get('_preview_request') or {}).get('run_id'),
                   error=value['correction']['error'])


@bp.post('/corrections/<cid>/execute')
def execute_correction(cid):
    from core.contracts import write_receipt as wire
    root = _root()
    body = request.get_json(silent=True)
    if not _receipt_schema('receipt_schema', wire.WRITE_SCHEMA):
        value,status=_workspace_routes().correction_execute(root,cid,body)
        return jsonify(_correction_view(value)),status
    intent = _receipt_write_intent(root, body)
    with _workspace_routes().lock(root):
        try:
            value,status=_workspace_routes().correction_execute(root,cid,body)
        except corrections.CorrectionError as error:
            receipt = _workspace_routes().correction_rejection(root, cid, intent, error)
            if receipt is not None:
                error.extra['receipt'] = receipt
            raise
        proof=_workspace_routes().correction_receipt(root,cid,intent)
    return jsonify({**_correction_view(value),'receipt':proof['receipt']}),status


@bp.post('/corrections/<cid>/recover')
def recover_correction(cid):
    result = _workspace_routes().correction_recover(_root(),cid,request.get_json(silent=True))
    return jsonify(_correction_view(result)),202


@bp.post('/corrections/<cid>/cancel')
def cancel_correction(cid):
    return jsonify(_workspace_routes().correction_cancel(_root(),cid,request.get_json(silent=True)))


@bp.patch('/closes/<month>/<archive>')
def pin_archive(month,archive):
    return jsonify(_workspace_routes().pin_archive(_root(),month,archive,request.get_json(silent=True)))


@bp.post('/closes/retention/retry')
def retry_retention():
    return jsonify(_workspace_routes().retry_archive_retention(_root(),request.get_json(silent=True)))


# ── 固定资产台账 ────────────────────────────────────────────────

@bp.get("/durables")
def get_durables():
    """台账全貌：逐件当前折旧口径、进度、口径变更时间线、逐期明细。"""
    return jsonify(durables_mod.snapshot(_root(), queries=_workspace_routes().queries,
                                         read_revision=_workspace_routes().estimate_files.revision))


@bp.post("/durables/preview")
def post_durables_preview():
    """逐件估计变更的影响预览。**纯计算，不写任何文件。**"""
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(durables_mod.preview(
            _root(), str(body.get("id") or ""), body.get("estimate") or {},
            queries=_workspace_routes().queries))
    except durables_mod.DurableError as e:
        abort(400, str(e))


@bp.put("/durables/<fa_id>/estimates")
def put_durable_estimate(fa_id):
    """追加一条逐件会计估计变更（未来适用；影响随记录冻结供披露）。
    写入后**不自动跑结账**——生效要等下次结账/重出报表。"""
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(_workspace_routes().estimate_append(
            _root(),body.get("rev"),fa_id,body.get("estimate") or {}))
    except durables_mod.Conflict as e:
        return jsonify(error="Conflict", reason="conflict", rev=e.rev,
                       doc=durables_mod.snapshot(_root(), queries=_workspace_routes().queries,
                                         read_revision=_workspace_routes().estimate_files.revision)), 409
    except durables_mod.DurableError as e:
        abort(400, str(e))


# ── 账单上传 ────────────────────────────────────────────────────

def _imports_write_guard():
    """有任务在跑就不许改 imports/。

    extract 正在逐个读这些文件；close -Stage all 还会再跑一遍 extract。
    中途加一份账单，它可能进也可能不进——「这个月到底并没并这笔」
    是本系统最不能含糊的事。
    """
    act = _workspace_routes().run_queries.active(_root())
    if act:
        abort(409, f"{act.get('stage')} 任务正在运行（它要读 imports/），"
                   "请等它结束再改账单文件")


@bp.route('/months/<month>/reconciliation', methods=['GET', 'PUT'])
def month_reconciliation(month):
    from core.application import account_reconciliation
    workspace, root = _workspace_routes(), _root()
    try:
        workspace.assert_ready(root)
        if request.method == 'PUT':
            _imports_write_guard()
            return jsonify(account_reconciliation.confirm(
                root, month, request.get_json(silent=True), queries=workspace.queries))
        return jsonify(account_reconciliation.status(root, month, queries=workspace.queries))
    except WalletError as error:
        return _wallet_error(error)


@bp.put('/uploads/<month>/account-method')
def put_account_method(month):
    from core.application.statement_recovery import set_method_locked
    _imports_write_guard()
    try:
        return jsonify(set_method_locked(_root(), month, request.get_json(silent=True),
                                         queries=_workspace_routes().queries))
    except WalletError as error:
        return _wallet_error(error)


@bp.get("/uploads/<month>")
def get_uploads(month):
    ""
    _month_or_400(month)
    try:
        from core.community_statements import available_formats
        root = _root()
        state = _workspace_routes().upload_commands.state(root, month)
        from core.adapters.community_catalog import reviewed
        native = _workspace_routes().upload_commands.native_channels(root)
        for row in state['channels']:
            if row.get('account_id') in native and native[row['account_id']] == row['id']:
                row['registration_channel'] = row['id']
        approved = reviewed()
        formats = [item for item in available_formats(root, month, accounts_registry.accounts(root))
                   if item['id'] in approved] if approved else []
        from core.application.statement_recovery import month_sources
        return jsonify(**state, community_csv=dict(formats=formats),
                       managed_sources=month_sources(root, month, queries=_workspace_routes().queries))
    except WalletError as error:
        return _wallet_error(error)
    except uploads.UploadError as e:
        abort(400, str(e))


def _upload_version(fields, *, destructive):
    versions = fields.getlist('expected_version')
    if len(versions) == 1 and versions[0]:
        return versions[0]
    # Only old, non-browser clients may omit the precondition altogether.
    browser = ('Origin' in request.headers or 'Referer' in request.headers
               or any(key.lower().startswith('sec-fetch-') for key in request.headers.keys())
               or request.user_agent.string.startswith('Mozilla/'))
    if versions or (destructive and browser):
        raise uploads.UploadError('缺少有效的原件版本，请刷新页面后再操作。', 'expected_version', 409)
    return None


def _statement_form(*, preview=False):
    # Reject repeated and conflicting form/file fields instead of accepting
    # whichever occurrence the multipart parser happened to return first.
    if (not set(request.files) <= {'file', 'mapping'} or len(request.files.getlist('file')) != 1
            or len(request.files.getlist('mapping')) > 1 or 'file' in request.form
            or ('mapping' in request.form and 'mapping' in request.files)
            or any(len(request.form.getlist(k)) > 1 for k in request.form)
            or (not request.form.get('account_id') and not preview) or request.form.get('slot')):
        abort(400, '请选择一个账户和一份 CSV 账单。')
    mapping = None
    if 'mapping' in request.files:
        mapping = request.files['mapping'].read(16385)
    elif 'mapping' in request.form:
        mapping = request.form['mapping'].encode('utf-8')
    if mapping is not None and (not mapping or len(mapping)>16384 or request.form.get('channel')!='csv_local'):
        abort(400, '请检查本机格式文件。')
    return request.files['file'], dict(currency=request.form.get('currency'),
                                      identity=request.form.get('identity'), mapping=mapping)


@bp.post("/uploads/<month>/statement-preview")
def preview_statement(month):
    """Preview the selected month after validating the complete statement."""
    from core import community_statements as csv
    from core.contracts.statement_csv import StatementError
    _month_or_400(month)
    _imports_write_guard()
    review = request.form.get("preview_mode") == "review"
    f, fields = _statement_form(preview=True)
    if not str(f.filename or "").lower().endswith(".csv"):
        abort(400, "请提供一份 CSV 账单。")
    provider = request.form.get("channel")
    account_id = request.form.get("account_id") or None
    data = f.read(4 * 1024 * 1024 + 1)
    try:
        if not account_id and not fields['currency']:
            from core.adapters import community_catalog as catalog
            meta, _ = (catalog.local_definition(fields['mapping']) if provider == catalog.LOCAL
                       else catalog.verified(provider))
            if meta['currency_required']:
                return jsonify(error='Bad Request', field='currency', detail='请选择结算币种。',
                               product=meta['product'], currency_required=True,
                               identity_required=meta['identity_required']), 400
        result = csv.preview(_root(), month, provider, account_id, data, review=review,
                             queries=_workspace_routes().queries, **fields)
    except StatementError as exc:
        return jsonify(error="Bad Request", detail=str(exc), field="file"), 400
    return jsonify(result)


@bp.post("/uploads/<month>")
def post_upload(month):
    """存一份账单。**文件名由渠道决定**，不用浏览器传来的名字。"""
    _month_or_400(month)
    _imports_write_guard()
    f = request.files.get("file")
    if f is None:
        abort(400, "请求里没有文件（表单字段名应为 file）")
    overwrite = (request.form.get("overwrite") or "").lower() in ("1", "true", "yes")
    try:
        channel = request.form.get("channel") or ""
        preview_args = {}
        if any(c.startswith("csv_") for c in request.form.getlist("channel")) or "preview_token" in request.form:
            f, preview_args = _statement_form()
            if not channel.startswith("csv_"):
                abort(400, "账单来源与预览不一致。")
            tokens = request.form.getlist("preview_token")
            if len(tokens) != 1 or not tokens[0]:
                raise uploads.UploadError("请先预览此账户的 CSV 账单。", "preview_token", 409)
            preview_args["preview_token"] = tokens[0]
        return jsonify(_workspace_routes().upload_commands.save(
            _root(), month, request.form.get("channel") or "",
            f.filename, f.read(), overwrite=overwrite,
            slot=request.form.get("slot") or None,
            account_id=request.form.get('account_id') or None,
            expected_version=_upload_version(request.form, destructive=overwrite), **preview_args)), 201
    except uploads.AlreadyExists as e:
        return jsonify(error="Conflict", reason="exists", detail=str(e),
                       field=e.field), 409
    except uploads.UploadError as e:
        return jsonify(error="Conflict" if e.status==409 else "Bad Request", detail=str(e), field=e.field,
                       **({'options':e.options} if e.options is not None else {})), e.status


@bp.delete("/uploads/<month>/<name>")
def delete_upload(month, name):
    _month_or_400(month)
    _imports_write_guard()
    try:
        return jsonify(_workspace_routes().upload_commands.remove(
            _root(), month, name, expected_version=_upload_version(request.args, destructive=True)))
    except uploads.UploadError as e:
        return jsonify(error="Conflict" if e.status == 409 else "Bad Request",
                       detail=str(e), field=e.field), e.status


@bp.post("/uploads/<month>/identify")
def post_identify(month):
    """跑真 importer 复核谁认得出这些文件。**慢**（要 parse PDF），前端异步取。

    只能确认渠道、不能确认期间——七月的结单改个名照样被认作同一渠道。
    """
    _month_or_400(month)
    try:
        return jsonify(_workspace_routes().upload_commands.identify(
            _root(), month,
            scripts_root=current_app.config["LEDGER_SCRIPTS_ROOT"]))
    except uploads.UploadError as e:
        abort(400, str(e))


# ── 资产选择与凭据 ──────────────────────────────────────────────

@bp.get("/catalog")
def get_catalog():
    """平台支持哪些来源。给资产选择页用——**不含任何实例信息**。

    `role`：`source`（资产来源）| `enrichment`（辅助单据：只补商户名、不生
    分录、不是资产来源——资产选择页不列它，上传页按 `enriches` 自动出现）。
    `enriches`/`multi` 只在辅助单据上有值，其余渠道为 null/false。"""
    return jsonify(channels=supported_channels(), demo_max_instances=_workspace_routes().demo.MAX_INSTANCES)


@bp.get("/setup")
def get_setup():
    """这个账本选了哪些来源，以及凭据配没配。"""
    root = _root()
    with _workspace_routes().lock(root):
        try:
            _workspace_routes().publication.require(root,allow_initialization_state=True)
            recovery = _workspace_routes().initial_recovery(root, _current_ws(), _public_demo() or _current_ws()=='demo')
            if recovery is not None:
                return jsonify(recovery)
            _workspace_routes().assert_ready(root)
            return _setup_payload(root, for_accounts=request.args.get('view') == 'accounts')
        except WalletError as e:
            return _wallet_error(e)


def _setup_payload(root, *, for_accounts=False):
    from core.application.account_directory import visible_groups
    from core.domain.accounting_policy import base_of
    from core.application import managed_accounts
    reg = accounts_registry.accounts(root)
    current_revision=_workspace_routes().revision(root)
    initial=_workspace_routes().initial_snapshot(
        root, _current_ws(), _public_demo() or _current_ws()=='demo', for_accounts=for_accounts)
    from core import wallet_funding
    directory = _registry_out(root, reg)
    funding = _workspace_routes().funding_choices(root)
    result=jsonify(
        functional_currency=base_of(_workspace_routes().queries.report_files.policy_files.currencies(root)),
        wallet_funding=wallet_funding.directory(root, reg, funding),
        account_groups=visible_groups(directory),
        managed_accounts={**managed_accounts.settings(root, queries=_workspace_routes().queries),
                          'accounts': managed_accounts.records(root)},
        revision=current_revision,
        n26_binding=n26_binding.public_binding(n26_binding.get_binding(root)),
        funding_accounts=funding,
        assets=_assets_with_identity(root, reg),
        configured=(initial['status']=='ready' if initial['mode']=='own'
                    else setup_mod.is_configured(root)),
        initialization=initial,
        credentials=_workspace_routes().credential_status(root),
        genesis=booking.genesis_state(root,policy_files=_workspace_routes().queries.report_files.policy_files),
        # 波次 3 切片一：账户的稳定身份。与 `GET /api/booking` 的 registry
        # 是同一份清单（同一个对象只许有一种形状），已删除的不在里面。
        # 切片二起每条带 `capabilities`（前端零推理，见 `_registry_out`）。
        accounts=directory,
    )
    if _workspace_routes().revision(root)!=current_revision:
        raise WalletError('账户资料已有变化，请刷新后重新查看','revision',409)
    return result


def _initialization_error(error):
    return jsonify(error='Conflict' if error.status==409 else 'Bad Request',code=error.code,detail=error.detail,
                   **({'field':error.field} if error.field else {}),**error.extra),error.status


@bp.put('/setup/initialization')
def put_initialization():
    try:
        return jsonify(_workspace_routes().save_initialization(
            _root(), request.get_json(silent=True), _current_ws(), _public_demo() or _current_ws()=='demo',
            lock=_workspace_routes().lock,
        ))
    except InitializationError as error:return _initialization_error(error)


@bp.post('/setup/initialization')
def post_initialization():
    try:
        response,status=_workspace_routes().confirm_initialization(
            _root(), request.get_json(silent=True), _current_ws(), _public_demo() or _current_ws()=='demo',
            create_wallet=_workspace_routes().create, lock=_workspace_routes().lock,
            write_block=_workspace_routes().write_account_block,
        )
        return jsonify(response),status
    except InitializationError as error:return _initialization_error(error)


@bp.post('/setup/initialization/recover')
def recover_initialization():
    try:
        return jsonify(_workspace_routes().recover_initialization(
            _root(), request.get_json(silent=True), _current_ws(), _public_demo() or _current_ws()=='demo',
            lock=_workspace_routes().lock,
        ))
    except InitializationError as error:return _initialization_error(error)





_SETUP_ACCOUNT_REASON = {
    "date": "缺少开户日期",
    "account": "账户模板生成的科目名不合规",
    "currencies": "账户模板缺少币种",
    "cn_l1": "账户模板的报表分类不在词表内",
    "closed_date": "停用日期不合规",
}


@bp.put("/setup")
def put_setup():
    root = _root()
    with _workspace_routes().lock(root):
        try:
            _workspace_routes().assert_ready(root)
        except WalletError as e:
            return _wallet_error(e)
        return _put_setup(root)


def _put_setup(root):
    """整体替换资产选择；可选同时按模板建科目。

    **先校验、后动盘**（B-54 第六件）：资产清单与（要建科目时）新科目全部
    校验通过之后，才依次写加密库、setup.yaml、accounts.bean——不再有
    「setup 已经保存了、科目却炸了，于是回 400」的半成功。模板科目在账本
    任何位置已存在的一律跳过（幂等），响应 `accounts.created/skipped`
    分两组交代。
    """
    body = request.get_json(silent=True) or {}
    if "revision" in body and body["revision"] != _workspace_routes().revision(root):
        return jsonify(error="Conflict", detail="账户资料已更改，请刷新后核对。", field="revision"), 409
    raw = body.get("assets") or []
    try:
        prepared = setup_mod.prepare(root, raw, read_setup=_workspace_routes().read_setup,
                                     currencies=_workspace_routes().queries.report_files.policy_files.currencies)
    except setup_mod.SetupError as e:
        return jsonify(error="Bad Request", detail=str(e), field=e.field,
                       **({'options':e.options} if e.options is not None else {})), 400

    plan = None
    if body.get("create_accounts"):
        decls = setup_mod.account_decls_for(prepared[0],
                                            body.get("opened_on") or "")
        try:
            plan = booking.plan_template_accounts(root, decls)
        except booking.BookingError as e:
            bad = getattr(e, "account", None)
            why = _SETUP_ACCOUNT_REASON.get(e.field, "账户模板的记账科目不合规")
            return jsonify(
                error="Bad Request",
                detail=f"新账户需要的记账科目建不起来（{why}），本次什么都"
                       "没有保存",
                field=e.field, options=[bad] if bad else []), 400

    try:
        saved = setup_mod.save(root, raw, prepared=prepared,
                               read_setup=_workspace_routes().read_setup, write_setup=_workspace_routes().write_setup,
                               currencies=_workspace_routes().queries.report_files.policy_files.currencies,
                               add_secrets=_workspace_routes().credential_add_needs)
    except setup_mod.SetupError as e:
        return jsonify(error="Bad Request", detail=str(e), field=e.field), 400

    accounts = None
    if plan is not None:
        # 合并写入在 save_accounts 里（自动块是整体替换的，只拿渠道模板
        # 重生成会把块里其余科目全部抹掉，坑 37）。到这一步新科目已经
        # 校验过，BookingError 不应再出现；万一出现也如实说「资产已保存、
        # 科目没建」，而不是笼统一句失败。
        try:
            accounts = booking.ensure_template_accounts(root, None, plan=plan, queries=_workspace_routes().queries, write_block=_workspace_routes().write_account_block)
        except booking.BookingError as e:
            why = _SETUP_ACCOUNT_REASON.get(e.field, "账户模板的记账科目不合规")
            return jsonify(
                error="Bad Request",
                detail=f"账户已保存，但记账科目没有建成（{why}）",
                field=e.field, saved=True), 400
    # 响应只走 instance_view：密码类字段只回「加密库里配没配」的布尔，
    # 永不回值（坑 87 同一条纪律，写端点也要守）
    return jsonify(assets=_assets_with_identity(root,accounts_registry.accounts(root)),
                   accounts=accounts)


def _wallet_error(error):
    return jsonify(error='Conflict' if error.status==409 else 'Bad Request',
                   detail=str(error),field=error.field,
                   **({'options':error.options} if error.options is not None else {})), error.status


@bp.put('/setup/wallet-funding')
def put_wallet_funding():
    from core import wallet_funding
    root = _root()
    _imports_write_guard()
    routes = _workspace_routes()
    try:
        revision = routes.revision(root)
        current = wallet_funding.directory(root, accounts_registry.accounts(root), routes.funding_choices(root))
        wallet_funding.update(root, request.get_json(silent=True), current, revision)
        return jsonify(revision=routes.revision(root))
    except WalletError as error:
        return _wallet_error(error)


@bp.post('/uploads/<month>/funding-choice')
def post_funding_choice(month):
    from core import periods, wallet_funding
    _month_or_400(month)
    root = _root()
    _imports_write_guard()
    routes = _workspace_routes()
    periods.require_unissued(root, month, queries=routes.queries)
    try:
        preview = routes.upload_commands.identify(root, month, scripts_root=current_app.config["LEDGER_SCRIPTS_ROOT"])
        wallet_funding.save_choice(root, month, request.get_json(silent=True), preview.get("payment_reconciliation"))
        return jsonify(saved=True)
    except WalletError as error:
        return _wallet_error(error)
    except uploads.UploadError as error:
        abort(400, str(error))


@bp.post('/setup/managed-accounts')
@bp.put('/setup/managed-accounts/opening')
def change_managed_account():
    from core.application import managed_accounts
    _imports_write_guard()
    workspace, root = _workspace_routes(), _root()
    try:
        operation = managed_accounts.create if request.method == 'POST' else managed_accounts.set_opening
        result = operation(root, request.get_json(silent=True), queries=workspace.queries)
        return jsonify(result), 201 if request.method == 'POST' else 200
    except WalletError as error:
        return _wallet_error(error)


@bp.post('/setup/assets')
def post_setup_asset():
    try:
        result, created = _workspace_routes().create(_root(), request.get_json(silent=True) or {})
        return jsonify(result), 201 if created else 200
    except WalletError as e:
        return _wallet_error(e)


@bp.put("/credentials/<cid>")
def put_credentials(cid):
    """保存一个来源的凭据。**只写不读**——存进去就再也取不出来，只能覆盖。"""
    body = request.get_json(silent=True)
    try:
        if not isinstance(body, dict):
            raise CredentialError("请提供凭据信息。", "values")
        return jsonify(_workspace_routes().credential_save(_root(),cid,body.get("values")))
    except VerificationFailed as e:
        return jsonify(error="Unprocessable Entity", detail=str(e), code="credential_verification_failed",
                       verification=e.verification, saved=False), 422
    except CredentialConflict as e:
        return jsonify(error="Conflict", detail=str(e), field=e.field, code="credential_changed"), 409
    except CredentialError as e:
        return jsonify(error="Bad Request", detail=str(e), field=e.field), 400


@bp.post("/credentials/<cid>/verify")
def verify_credentials(cid):
    try:
        body = request.get_json(silent=True)
        if body != {}:
            raise CredentialError("请直接验证已保存的配置。", "values")
        return jsonify(_workspace_routes().credential_verify(_root(),cid))
    except CredentialConflict as e:
        return jsonify(error="Conflict", detail=str(e), field=e.field, code="credential_changed"), 409
    except CredentialError as e:
        return jsonify(error="Bad Request", detail=str(e), field=e.field), 400


@bp.delete("/credentials/<cid>")
def delete_credentials(cid):
    try:
        return jsonify(_workspace_routes().credential_clear(_root(),cid))
    except CredentialError as e:
        return jsonify(error="Bad Request", detail=str(e), field=e.field), 400


# ── 建账登记 ────────────────────────────────────────────────────

def _booking_write(fn):
    """建账写入的统一出口。

    双模式：写不进手工文件时返回 mode=snippet 而不是报错——校验、查重、
    渲染都已经做完，交付形态从「已写入」变成「可粘贴的片段」而已。
    """
    try:
        return jsonify(fn())
    except booking.OpeningConflict as e:
        return jsonify(error="Conflict", detail=str(e), field=e.field), 409
    except booking.BookingError as e:
        return jsonify(error="Bad Request", detail=str(e), field=e.field,
                       **({"row": e.row} if hasattr(e, "row") else {})), 400


def _assets_with_identity(root, reg):
    """资产选择清单，每条贴上它的**账户身份**（波次 3 切片一起双发）。

    `channel/slot/tail/label` 认人的既有字段都在，前端零改动也不坏；
    但整条不再原样回显——`setup.yaml` 同一条记录里还可能存着 pdf_password
    之类的 secret，那是 `setup.instance_view()` 专门挑过的**可外传**形态
    （坑 87：原样回显曾经把中行 PDF 密码直接送进 API 响应）。新加的
    `account_id` / `display_name` 是同一条记录的稳定身份与显示名，前端可以
    先改用它们，改完之后写端点才切（切片二）。反查不到条目的（注册表写
    不进去的只读介质）给 null，**不编一个临时 id**——临时 id 会被前端当成
    真身份存下来。
    """
    idx = accounts_registry.index_by_instance(reg)
    out = []
    for a in setup_mod.assets(root):
        # 手改坏的条目原样回显（形状不对的东西不该被本函数吞掉——那是
        # 资产选择页自己的问题，不是账户身份的问题）
        if not isinstance(a, dict):
            out.append(a)
            continue
        row = idx.get(tuple(x or None for x in setup_mod.instance_key(a)))
        out.append({**setup_mod.instance_view(a, root, secret_configured=_workspace_routes().credential_has_need),
                    "account_id": row["id"] if row else None,
                    "display_name": row["name"] if row
                    else setup_mod.instance_label(a)})
    return out


def _registry_out(root, reg):
    """账户清单的下发形态：可见的那些 + 每条一份**能力字段**（切片二）。

    `capabilities` 由后端按守卫**现算**（`accounts_registry.capabilities`
    与写端点的守卫是同一份判定，不是第二套规则）——契约 §2 要的就是
    「前端零推理」：按钮亮不亮由后端说了算，亮着的点进去必不被拒。

    **不落盘**：能力是此刻的事实（余额、停用、删除登记随时在变），存进
    注册表就会与账本说两套话（`status` 同一条纪律）。
    """
    rows = accounts_registry.with_capabilities(
        root, accounts_registry.visible(reg), policy_files=_workspace_routes().queries.report_files.policy_files)
    from core.application import account_directory, statement_sources
    binding = n26_binding.get_binding(root)
    providers = statement_sources.capabilities(root, rows)
    native = _workspace_routes().upload_commands.native_channels(root)
    for row in rows:
        if row['id'] in native:
            row['registration_channel'] = native[row['id']]
        # Keep the legacy capability in the compatibility read model.
        if (not binding and n26_binding.eligible(row) and
                any(p['id'] == 'n26' for p in providers.get(row['id'], []))):
            row['capabilities']['can_bind_n26_statement'] = True
        if row['id'] in providers:
            row['statement_sources'] = providers[row['id']]

    return account_directory.classify(root, rows, policy_files=_workspace_routes().queries.report_files.policy_files,
                                      binding=binding)


def _live_accounts(root, reg=None):
    ""





















    gone = retired_accounts(root)
    idx = accounts_registry.index_by_account(reg or [])
    live = [a for a in booking.list_accounts(root) if a["account"] not in gone]
    levels = hierarchy.derive(live, unit_cost=_unit_cost(root))
    rows = []
    for a in live:
        a["status"] = "closed" if a["closed"] else "active"
        a["deleted"] = False
        row = idx.get(a["account"])
        a["account_id"] = row["id"] if row else None
        a["display_name"] = row["name"] if row else (a["cn_l2"] or a["account"])
        a.update((levels.get(a["account"]) or hierarchy.Level()).as_dict())
        if a.get('technical_open'):a['date']=None
        rows.append(a)
    return rows


def _unit_cost(root):
    """本次请求这个工作区的**政策标的族**（`fair_value.unit_cost`）。

    按请求现读（坑 47 纪律：不许把另一个工作区的政策缓存进模块级状态），
    政策文件还没落盘（工作区初始化中途）时回落空表——层级推导届时只按
    `-FVAdj` 科目名后缀认亲，仍然给得出答案，不必因为缺政策文件就 500。
    与 `config.policy.snapshot_accounts()` 同一条容错。
    """
    return _workspace_routes().queries.report_files.policy_files.unit_cost(root)


def _deleted_with_identity(root, reg):
    """已删除清单也贴身份：备查列表要显示账户名，不能只有科目名。

    这些条目**不进** `registry` 数组（删除的语义是从列表里永远消失），
    但反查得到名字——两件事不矛盾。
    """
    idx = accounts_registry.index_by_account(reg)
    out = []
    for r in retired_account_records(root):
        row = idx.get(r["account"])
        out.append({**r,
                    "account_id": row["id"] if row else None,
                    "display_name": row["name"] if row else r["account"]})
    return out


@bp.get("/booking")
def get_booking():
    """建账现状：全部科目、基线冻结与否、两个目标文件能否自动写入。"""
    root = _root()
    # 账户注册表（波次 3 切片一）：科目行与已删除行都靠它拿到账户身份，
    # 一次生成两处用——一个请求里读两遍注册表会白跑一遍反向生成。
    from core.domain.accounting_policy import functional_currency
    reg = accounts_registry.accounts(root)
    policy_files = _workspace_routes().queries.report_files.policy_files
    policy = policy_files.optional_projection(root)
    opening = booking.opening_state(root, policy)
    return jsonify(
        account_products=booking.account_products(policy_files.currencies(root)),
        functional_currency=functional_currency(policy or {}),
        accounts=_live_accounts(root, reg),
        deleted=_deleted_with_identity(root, reg),
        registry=_registry_out(root, reg),
        genesis=booking.genesis_state(root,policy_files=_workspace_routes().queries.report_files.policy_files),
        writable=dict(accounts=booking.can_write(root, "accounts"),
                      opening=opening["opening_rows"] is not None and not opening.get("opening_blocked", False)),
        **opening,
        # 必须传 root——不传就读模块全局政策，与 genesis_state 当初那个
        # 「收了 root 却读全局」是同一族错（坑 31）
        equity_account=booking.equity_account(policy),
    )


@bp.post("/booking/accounts")
def post_booking_accounts():
    body = request.get_json(silent=True) or {}
    root = _root()
    decls = body.get("accounts") or []
    # 已删除的账户不能靠「再登记一次同名科目」偷偷复活——删除时用户看到的
    # 是「永远消失、想再用请新建」，那句话必须成立
    try:
        for d in decls:
            guard_not_deleted(root, (d or {}).get("account") or "")
    except DeleteError as e:
        return jsonify(error="Bad Request", detail=str(e), field=e.field), 400
    return _booking_write(lambda: booking.save_accounts(root, decls,from_client=True, queries=_workspace_routes().queries, write_block=_workspace_routes().write_account_block))


@bp.post("/booking/opening")
def post_booking_opening():
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict) or body.keys() - {"rows", "opening_revision"}:
        abort(400, "请核对期初余额。")
    _accounts_write_guard()
    return _booking_write(
        lambda: booking.save_opening(_root(), body.get("rows") or [], expected_revision=body.get("opening_revision") or "",
                                     write_block=_workspace_routes().write_account_block,
                                     policy_files=_workspace_routes().queries.report_files.policy_files))


@bp.post("/booking/party-liability")
def post_party_liability():
    _accounts_write_guard()
    return _booking_write(lambda:booking.create_party_liability(
        _root(),request.get_json(silent=True) or {}, queries=_workspace_routes().queries, write_block=_workspace_routes().write_account_block))


@bp.get("/accounts")
def get_accounts():
    """可选科目：已 open、未 close、**且未被删除**，按中文一级科目分组。

    已删除的照 `deleted-accounts.yaml` 再筛一道，而不是指望「删除时写下的
    那条 close」——`close_account` 在手工维护的 accounts.bean 上会降级成
    「请自己粘贴片段」（没写成盘），此时科目在 beancount 眼里仍是 open 的。
    登记文件才是「用户删过它」的真相源。

    响应还带一节 `vocab`：**用户可新建**的一级分类（`POST /api/accounts`
    的取值域）。它与写入端的闸共用 `core.report_model.CN_L1_USER_CREATABLE`
    这一个常量——两处分家的话，界面会给出一个后端当场拒绝的选项。
    """
    from core.review_inputs import counter_accounts

    root = _root()
    gone = retired_accounts(root)
    groups = []
    for g in review_query.accounts(root):
        rows = [r for r in g["rows"] if r["account"] not in gone]
        if rows:
            groups.append({**g, "rows": rows})
    counters = counter_accounts(root, policy_files=_workspace_routes().queries.report_files.policy_files)
    active = _workspace_routes().run_queries.active(root)
    return jsonify(groups=groups, vocab=booking.creatable_vocabulary(), counter_accounts=counters,
                   can_create_counter_account=not active or active.get("stage") not in ("apply", "all", "close", "book"),
                   counter_vocabulary=booking.creatable_counter_vocabulary(),
                   counter_liability_vocabulary=booking.creatable_counter_vocabulary("liability"))


@bp.get("/accounts/tree")
def get_accounts_tree():
    ""














    root = _root()
    gone = retired_accounts(root)
    rows = [r for r in booking.list_accounts(root) if r["account"] not in gone]
    levels = hierarchy.derive(rows, unit_cost=_unit_cost(root))
    idx = accounts_registry.index_by_account(accounts_registry.accounts(root))
    return jsonify(
        tree=hierarchy.tree(rows, levels=levels, registry_index=idx,
                            durables=_workspace_routes().queries.report_files.ledger_assets(root)),
        levels={acc: lv.as_dict() for acc, lv in levels.items()},
    )


@bp.post("/accounts")
def post_account_category():
    ""







    _accounts_write_guard()
    body = request.get_json(silent=True) or {}
    root = _root()
    try:
        return jsonify(booking.create_user_category(root, body, queries=_workspace_routes().queries, write_block=_workspace_routes().write_account_block))
    except DeleteError as e:
        return jsonify(error="Bad Request", detail=str(e), field=e.field), 400
    except booking.BookingError as e:
        out = {"error": "Bad Request", "detail": str(e), "field": e.field}
        if e.matches:
            out["matches"] = e.matches
        if e.field in ("cn_l1", "side"):
            # 词表外的取值一律回显可选域——前端不必再多问一次 GET
            out["vocab"] = booking.creatable_vocabulary()
            out["counter_vocabulary"] = booking.creatable_counter_vocabulary()
            out["counter_liability_vocabulary"] = booking.creatable_counter_vocabulary("liability")
        return jsonify(out), 400


@bp.route("/booking/counterparty-link", methods=("GET", "POST"))
def account_counterparty_link():
    from core.composition import counterparty_links

    root = request.environ["_ledger_wallet_root"]
    queries = _workspace_routes().queries
    try:
        if request.method == "GET":
            return jsonify(counterparty_links.options(root, queries=queries))
        payload = request.get_json(silent=True)
        if isinstance(payload, dict) and "preview_revision" in payload:
            _accounts_write_guard()
        return jsonify(counterparty_links.command(root, payload, queries=queries))
    except booking.BookingError as exc:
        return jsonify(error="Bad Request", detail=str(exc), field=exc.field), 400


def _accounts_write_guard():
    """并账/结账进行中不许动科目表：apply 正按队列重写月文件，
    此刻新增科目会让「白名单」与「正在写入的那一批分录」看到两份账本。"""
    act = _workspace_routes().run_queries.active(_root())
    if act and act.get("stage") in ("apply", "all", "close", "book"):
        abort(409, f"{act.get('stage')} 任务正在运行（它要读写账本），"
                   "请等它结束再新建类别")
















def _erase_write_guard():
    """毁史要删 imports/ 里的原始件，与上传写入同一条纪律：有任务在跑就等。"""
    act = _workspace_routes().run_queries.active(_root())
    if act:
        abort(409, f"{act.get('stage')} 任务正在运行（它要读 imports/），"
                   "请等它结束再做这个操作")



















def _account_cmd(fn):
    """id 族指令的统一出口：三种领域错误都是 400 + `{error,detail,field}`。"""
    try:
        return jsonify(fn())
    except (accounts_registry.RegistryError, DeleteError,
            _workspace_routes().account_erase.EraseError, booking.BookingError) as e:
        return jsonify(error="Bad Request", detail=str(e), field=e.field), 400


def _delete_anchor(root, account_id, op="delete"):
    """id → 这次删除/毁史落到哪个科目名上。

    有未完成日志时**先走续删入口**：半途失败的账户在能力判定里是「一律
    拒绝」（它已经不是个正常账户了），但收尾必须走得通，见
    `account_delete.resume_target`。
    """
    _, row = accounts_registry.find(root, account_id)
    resume = _workspace_routes().resume_delete(root, row["beancount_accounts"])
    if resume:
        return resume
    if op == "delete":
        accounts_registry.guard(root, row, "delete")
    return accounts_registry.anchor(root, row)



@bp.route("/accounts/id/<account_id>/statement-source", methods=["GET", "POST"])
def account_statement_source(account_id):
    from core.application import statement_sources
    root, workspace = _root(), _workspace_routes()
    workspace.publication.require(root)
    try:
        if request.method != 'POST':
            row = statement_sources.account_row(root, account_id)
            return jsonify(providers=statement_sources.capabilities(root, [row]).get(row['id'], []))
        with workspace.lock(root):
            workspace.publication.require(root, write=True, settle_stale=False)
            _imports_write_guard()
            return jsonify(statement_sources.attach_locked(root, account_id, request.get_json(silent=True),
                                                           queries=workspace.queries))
    except WalletError as exc:
        return _wallet_error(exc)


@bp.post("/accounts/<account_id>/n26-statement")
@bp.post("/accounts/id/<account_id>/n26-statement")
def post_n26_statement_binding(account_id):
    _accounts_write_guard()
    root = _root()
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400, "请选择 N26 账单操作。")
    try:
        rows = _registry_out(root, accounts_registry.accounts(root))
        row = next((item for item in rows if item["id"] == account_id), None)
        if not row or not n26_binding.eligible(row):
            raise WalletError("请选择可用的欧元银行账户。", "account_id")
        if set(body) == {"start_month"}:
            return jsonify(n26_binding=n26_binding.attach(root, row, body["start_month"]))
        if set(body) == {"month", "confirm_iban_digest"}:
            month = _month_or_400(body["month"] if isinstance(body["month"], str) else "")
            queries = _workspace_routes().queries
            source = _current_n26_source(root, month, queries)
            if source is None or source["account_id"] != account_id:
                raise WalletError("请先识别本期最新的 N26 账单。", "month", 409)
            queue = review_query.read_queue(root, month, queries=queries)
            statement = (queue.get("balances") or {}).get("n26_statement")
            result = n26_binding.confirm(root, account_id, month, body["confirm_iban_digest"], statement)
            return jsonify(n26_binding=result)
        raise WalletError("请选择绑定来源或确认本期账单。", "account_id")
    except WalletError as exc:
        return _wallet_error(exc)


@bp.patch("/accounts/id/<account_id>")
def patch_account(account_id):
    ""






    body = request.get_json(silent=True) or {}
    root = _root()
    return _account_cmd(
        lambda: accounts_registry.rename(root, account_id, body.get("name")))


@bp.post("/accounts/id/<account_id>/close")
def post_close_account_by_id(account_id):
    """账户级「暂时停用」：名下**全部**科目各记一条停用日期。**幂等**。"""
    body = request.get_json(silent=True) or {}
    root = _root()
    return _account_cmd(
        lambda: accounts_registry.close(root, account_id, body.get("date"), write_block=_workspace_routes().write_account_block, is_closed=_workspace_routes().queries.month_reads.is_closed))


@bp.post("/accounts/id/<account_id>/reopen")
def post_reopen_account_by_id(account_id):
    ""





    root = _root()
    return _account_cmd(lambda: accounts_registry.reopen(root, account_id, write_block=_workspace_routes().write_account_block))


@bp.post("/accounts/id/<account_id>/delete-plan")
def post_delete_plan_by_id(account_id):
    ""











    root = _root()
    return _account_cmd(
        lambda: _workspace_routes().delete_plan(root, _delete_anchor(root, account_id)))


@bp.post("/accounts/id/<account_id>/delete")
def post_delete_account_by_id(account_id):
    """执行删除。**必须带 delete-plan 的令牌**；有未完成日志时是**续删**。

    `scope=manual`（手工科目，不属于任何账户）这一步没有「一半」可续：
    写盘失败（文件系统拒绝）时 `core/account_delete._run` 作废日志、原样
    把 `OSError` 冒出来——与 `scope=account` 组级路径不同，那边中途失败
    落进 `failed[]`、响应仍是 200，`_account_cmd` 接不住 `OSError`，会冒成
    裸 500/traceback。对齐 `erase`（`post_erase_by_id`）既有的处置，转成
    带人话的 500。
    """
    body = request.get_json(silent=True) or {}
    root = _root()
    try:
        return _account_cmd(
            lambda: _workspace_routes().delete_execute(
                root, _delete_anchor(root, account_id), body.get("token"),
                date=body.get("date"), lock=_workspace_routes().lock,
                write_block=_workspace_routes().write_account_block,
            ))
    except OSError as e:
        abort(500, f"删除中途失败（文件系统拒绝）：{e}")


@bp.post("/accounts/id/<account_id>/erase-plan")
def post_erase_plan_by_id(account_id):
    ""


    root = _root()
    return _account_cmd(
        lambda: _workspace_routes().account_erase.plan(root, _delete_anchor(root, account_id, "erase")))


@bp.post("/accounts/id/<account_id>/erase")
def post_erase_by_id(account_id):
    """执行毁史（删原始件 + 重放）。**必须带 erase-plan 的令牌。**"""
    _erase_write_guard()
    body = request.get_json(silent=True) or {}
    root = _root()
    try:
        return _account_cmd(
            lambda: _workspace_routes().account_erase.execute(root, _delete_anchor(root, account_id, "erase"),
                                  body.get("token"), close_date=body.get("date"), write_block=_workspace_routes().write_account_block))
    except OSError as e:
        abort(500, f"彻底删除中途失败（文件系统拒绝）：{e}")


# ── 工作区（多账本的最小实现，会话隔离）─────────────────────────
#
# 主账本 = 注册表解析（没有注册表时 = 仓库根，与迁移前同行为）；
# 演示账本 = 该会话的 demo-<sid>/（退回遗留 demo/）；其余 = 注册表账本 id。
# 切换只改 ws cookie：本蓝图全部端点经 _root() 按请求解析，
# webapp.py 三个只读 API 经 resolve_root() 同一套解析，天然同步。
# **白名单制**：只认 main/demo 与注册表里的 id，绝不接受请求里传来的路径
# ——路径只由 core/workspaces.py 的建账/迁移代码写进注册表（坑 29）。


def _public_demo():
    """`LEDGER_PUBLIC_DEMO=1` 时，公网演示站关闭多账本入口（待办 9）。

    按**请求时**判定，不在 import/register 时固化——坑 23 同族：模块级
    变量会把配置焊死在长驻进程的第一次读取上，测试与容器部署都要求能
    随时反映当前环境。同源校验（`_guard`）已经证明了「本应用无鉴权」
    这个前提；`/api/ledgers` 建账/列账不鉴权、注册表又是进程全局
    （不像 demo 按会话隔离），公网上任何访客都能建账本并互相切入——
    上线前必须二选一：本开关（禁用端点）或放到真鉴权之后。演示账本
    （demo cookie）本身按会话隔离，不受此开关影响。
    """
    return os.environ.get("LEDGER_PUBLIC_DEMO", "") == "1"


def _current_ws():
    """cookie 说在哪个工作区（解析不出来的一律 main）。"""
    selected = request.environ.get("_incake_selection") or _selection()
    return selected[0] if selected else "main"


statement_format_routes.register(bp, _root, _workspace_routes, _check_pinned_write, _imports_write_guard,
                                 _public_demo, _wallet_error)


@bp.get("/workspaces")
def get_workspaces():
    d = _session_demo_root()
    cur = _current_ws()


    main_row = None if _public_demo() else _workspace_routes().directory.get("main")
    main_name = (main_row or {}).get("name") or "主账本"
    rows = [
        {"id": "main", "name": main_name, "exists": True},
        {"id": "demo", "name": "演示账本", "exists": d is not None},
    ]
    public_demo = _public_demo()
    # 公网演示站不列注册表账本（待办 9）：那本是进程全局、不按会话隔离，
    # 列出来等于把「还有哪些账本」的清单广播给全部访客。
    if not public_demo:
        # 注册表账本追加在后面；主账本那条登记（保留 id `main`）不重复列出
        for row in _workspace_routes().directory.ledgers():
            if row["id"] in ("main", "demo"):
                continue
            directory = _workspace_routes().directory
            desktop = _desktop_selection()
            rows.append({"id": row["id"], "name": row["name"],
                         "exists": desktop.available(row["id"], directory) if desktop else directory.exists(row["root"])})
    # 前端据此判断登录门是不是该出现——本地（False）完全跳过 Login，
    # 公网演示站（True）现行为不变。按请求读，不在导入/建账时固化（坑 23）。
    for row in rows:
        role = {"main": "primary", "demo": "sample"}.get(row["id"], "ledger")
        manageable = not public_demo and role == "ledger" and row["exists"]
        row.update(role=role, can_rename=manageable, can_delete=manageable and row["id"] != cur)
    response = jsonify(current=cur, workspaces=rows, public_demo=public_demo)
    selected = request.environ.get("_incake_selection")
    response.headers[SCOPE_HEADER] = selected[2] if selected else "unavailable"
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/workspace")
def post_workspace():
    body = request.get_json(silent=True) or {}
    wid = str(body.get("id") or "")
    public_demo = _public_demo()
    if wid == "main":
        # 切回主账本**无条件放行**——绝不能把人困在别的账本里（坑 35 不变式）
        pass
    elif wid == "demo":
        if _session_demo_root() is None:
            abort(400, "演示账本还没有生成，先走一遍初始化引导")
    elif not public_demo and _registered_root(wid) is not None:
        pass
    else:
        # 公网演示站白名单收缩回 {main, demo}（待办 9）：注册表账本是
        # 进程全局，不按会话隔离，切进去等于访客互相串账。
        abort(400, f"未知工作区：{wid or '（空）'}")
    resp = jsonify(current=wid)
    desktop = _desktop_selection()
    if desktop and wid != "demo":
        try:
            token = desktop.select(wid, _workspace_routes().directory)
        except (OSError, ValueError, TimeoutError, RuntimeError):
            return jsonify(error="Conflict", detail="无法确认目标账本，请检查账本与本机存储。"), 409
        resp.set_cookie("incake_book", token, samesite="Lax", httponly=True)
    if wid == "demo":





        resp.set_cookie(WS_COOKIE, wid, samesite="Lax", httponly=True)
    else:
        resp.set_cookie(WS_COOKIE, wid, max_age=COOKIE_AGE,
                        samesite="Lax", httponly=True)
    return resp


@bp.after_request
def _demote_stale_demo_cookie(resp):
    ""







    if request.cookies.get(WS_COOKIE) == "demo" and SCOPE_HEADER not in request.headers:
        already_set = any(
            h.split("=", 1)[0].strip() == WS_COOKIE
            for h in resp.headers.getlist("Set-Cookie")
        )
        if not already_set:
            resp.set_cookie(WS_COOKIE, "demo", samesite="Lax", httponly=True)
    return resp


# ── 账本注册表 ──────────────────────────────────────────────────
#
# 建账本收名字和可选的已登记政策来源 id：目录仍由 core/workspaces.py
# 派生，请求体不接受路径。改名只收名字；删除只收 id，
# 目录去向（回收站）由 core 决定，请求说了不算。
#
# 公网演示站关闭本节两个端点（待办 9）：`/api/ledgers` 无鉴权，注册表
# 又是进程全局、不按会话隔离（与 demo 相反）——上线前必须先堵住这里。

_PUBLIC_DEMO_MSG = "公网演示站不提供多账本；如需管理多个账本，请在本地部署使用。"


@bp.get("/ledgers")
def get_ledgers():
    if _public_demo():
        abort(403, _PUBLIC_DEMO_MSG)
    directory = _workspace_routes().directory
    doc = directory.load_registry()
    return jsonify(
        main=doc.get("main"),
        current=_current_ws(),
        ledgers=[{**row, "exists": directory.exists(row["root"]),
                  "policy_source_available": directory.policy_source_available(row)}
                 for row in doc["ledgers"]],
    )


@bp.post("/ledgers")
def post_ledger():
    if _public_demo():
        abort(403, _PUBLIC_DEMO_MSG)
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    source = {"policy_source_id": body["policy_source_id"]} if "policy_source_id" in body else {}
    try:
        row = _workspace_routes().directory.create_ledger(body.get("name"), **source)
    except _workspace_routes().directory.WorkspaceError as e:
        return jsonify(error="Bad Request", detail=str(e),
                       field=getattr(e, "field", None)), 400
    except OSError as e:
        abort(500, f"建账本失败（写不了数据目录）：{e}")
    return jsonify(row), 201


@bp.patch("/ledgers/<lid>")
def patch_ledger(lid):
    ""
    if _public_demo():
        abort(403, _PUBLIC_DEMO_MSG)
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(_workspace_routes().directory.rename(lid, body.get("name")))
    except _workspace_routes().directory.WorkspaceError as e:
        return jsonify(error="Bad Request", detail=str(e),
                       field=getattr(e, "field", None)), 400


@bp.delete("/ledgers/<lid>")
def delete_ledger(lid):
    ""






    if _public_demo():
        abort(403, _PUBLIC_DEMO_MSG)
    # 保留字先判，否则 `main` 会被下一条拦成「正在使用」——文案不对症，
    # 用户会以为切走就能删掉主账本
    if lid in _workspace_routes().directory.RESERVED_IDS:
        abort(400, "主账本与演示账本不能删除")
    if lid == _current_ws():
        abort(400, "不能删除正在使用的账本，请先切换到别的账本再删")
    row = _workspace_routes().directory.get(lid)
    if row is not None and _workspace_routes().run_queries.active(Path(row["root"])):
        abort(409, "这本账里有任务正在运行，请等它结束再删")
    delete_dir = (request.args.get("delete_dir") or "").lower() in (
        "1", "true", "yes")
    try:
        receipt = _workspace_routes().directory.unregister(lid, delete_dir=delete_dir)
        if desktop := _desktop_selection():
            try:
                desktop.forget(lid)
            except (OSError, ValueError, TimeoutError):
                # The confirmed removal stands. A stale pointer cannot open a replacement.
                pass
        return jsonify(receipt)
    except _workspace_routes().directory.WorkspaceError as e:
        return jsonify(error="Bad Request", detail=str(e),
                       field=getattr(e, "field", None)), 400
    except OSError as e:
        abort(500, f"删账本失败（移不动目录）：{e}")


# ── 演示账本 ────────────────────────────────────────────────────

@bp.get("/demo/pool")
def get_demo_pool():
    """演示交易池里的大额支出候选：按阈值实时筛，不是写死的清单。"""
    chans = [c for c in (request.args.get("channels") or "").split(",") if c]
    try:
        floor = int(request.args.get("min") or 500)
    except ValueError:
        abort(400, "阈值应为整数")
    try:
        return jsonify(candidates=_workspace_routes().demo.capital_candidates(chans, floor))
    except _workspace_routes().demo.DemoError as e:
        abort(400, str(e))


def _cleanup_session_demos(main_root, *, active_run, keep=None):
    """回收会话演示账：过了 TTL 的、超出总数上限的（淘汰最旧）。

    只碰 demo-<16hex> 形态；遗留 demo/（本地作者用）不动；有任务在跑的
    跳过——删掉正在结账的工作区等于把别人桌上的账本抽走。
    """
    import time
    entries = []
    for d in Path(main_root).glob("demo-*"):
        if d.name == keep or not d.is_dir() or not SID_RE.fullmatch(d.name[5:]):
            continue
        marker = d / "config" / "onboarding.yaml"
        try:
            ts = (marker if marker.exists() else d).stat().st_mtime
        except OSError:
            continue
        entries.append((ts, d))
    entries.sort()
    now = time.time()
    doomed = [d for ts, d in entries if now - ts > DEMO_TTL_SECONDS]
    alive = [d for ts, d in entries if now - ts <= DEMO_TTL_SECONDS]
    if len(alive) >= DEMO_MAX:
        doomed += alive[:len(alive) - DEMO_MAX + 1]
    for d in doomed:
        try:
            if active_run(d):
                continue
            shutil.rmtree(d)
        except OSError:
            pass


@bp.post("/demo/provision")
def post_demo_provision():
    """按引导答卷生成**本会话的**演示工作区。可重复生成（整目录重建）。"""
    body = request.get_json(silent=True) or {}
    main_root = _app_root()      # 演示账挂部署根，不跟着注册表搬家
    if not isinstance(body, dict):
        abort(400, "请检查演示账本设置")
    reset = body.pop("reset_existing", False)
    existing = _session_demo_root()
    if existing and reset is not True:
        return jsonify(error="Conflict", code="demo_exists", detail="演示账本已存在，请先确认是否重置。"), 409
    if existing and _workspace_routes().run_queries.active(existing):
        abort(409, "演示账本有任务正在运行，请稍后重试。")
    # Build a fresh session directory. A failed reset must not destroy the old demo.
    sid = secrets.token_hex(8)
    try:
        r = _workspace_routes().demo.provision(main_root, body, dir_name=f"demo-{sid}",
                               policy_template=_workspace_routes().directory.POLICY_TEMPLATE if _public_demo() else None, queries=_workspace_routes().queries, write_block=_workspace_routes().write_account_block)
    except (_workspace_routes().demo.DemoError, booking.BookingError,
            setup_mod.SetupError) as e:
        return jsonify(error="Bad Request", detail=str(e),
                       field=getattr(e, "field", None)), 400
    _cleanup_session_demos(main_root, active_run=_workspace_routes().run_queries.active,
                           keep=f"demo-{sid}")
    resp = jsonify(r)
    resp.status_code = 201
    resp.set_cookie(SID_COOKIE, sid, max_age=COOKIE_AGE,
                    samesite="Lax", httponly=True)
    return resp


def _apply_status_read():
    """Only handlers that can answer with status or an issued snapshot."""
    if request.method not in ('GET', 'HEAD'):
        return False
    endpoint = request.endpoint
    if endpoint in ('ops.list_months', 'ops.month_detail', 'ops.list_sources', 'api_closes'):
        return True
    return (endpoint in ('api_statements', 'api_report_view', 'api_account_balances', 'api_report_drill')
            and bool(request.args.get('asof', '').strip()))


def register_routes(app, root, scripts_root, commands, *, policy_commands):
    """挂到 Flask app 上。root=产物根，scripts_root=脚本根（默认同 root）。"""
    # LEDGER_ROOT 仅作兼容残留（工作区已按会话经 _root() 解析，
    # 不再有进程级「当前工作区」）；MAIN_ROOT 是部署锚：演示工作区挂在
    # 它下面，主账本则再经账本注册表解析一次（没注册表时就是它本身）
    app.config["LEDGER_ROOT"] = root
    app.config["LEDGER_MAIN_ROOT"] = root
    app.config["LEDGER_SCRIPTS_ROOT"] = scripts_root or root
    # 必须直接赋值，**不能用 setdefault**：Flask 的 default_config 里这两个键
    # 已经存在（值为 None），setdefault 不覆盖 → 静默空操作，上限与 Host 校验
    # 都不会生效。有 tests/test_api_ops.py 守着。
    app.config["MAX_CONTENT_LENGTH"] = 1 * 1024 * 1024   # JSON 端点的上限
    # 挡 DNS rebinding。容器部署经 LEDGER_TRUSTED_HOSTS 覆盖
    # （逗号分隔；"*" = 不校验——部署平台自己的域名前置代理已把关）
    th_env = os.environ.get("LEDGER_TRUSTED_HOSTS", "").strip()
    if th_env == "*":
        app.config["TRUSTED_HOSTS"] = None
    elif th_env:
        app.config["TRUSTED_HOSTS"] = [h.strip() for h in th_env.split(",")]
    else:
        app.config["TRUSTED_HOSTS"] = ["127.0.0.1", "localhost"]
    # 上传路由需要更大的体积，但**只放宽那一条路径**——见 UploadRequest
    app.request_class = UploadRequest
    app.extensions["ledger.workspace_commands"] = commands
    app.before_request(_pin_workspace)
    app.register_blueprint(bp, policy=policy_commands, resolve_root=resolve_root)

    @app.errorhandler(corrections.CorrectionError)
    def correction_failure(exc):
        return _correction_error(exc)

    @app.errorhandler(ReadChangedError)
    def read_changed(_exc):
        return jsonify(error='Conflict', code='ledger_signature_changed',
                       detail='读取期间账本已变化，请重新读取。', field=None), 409

    app.register_error_handler(InitializationError,_initialization_error)
    from core.contracts.errors import PeriodError
    @app.errorhandler(PeriodError)
    def period_failure(exc):
        return jsonify(error='Conflict' if exc.status==409 else 'Bad Request',detail=exc.detail,code=exc.code,field=exc.field),exc.status

    @app.before_request
    def correction_boundary():
        path=request.path
        if not path.startswith('/api/'):
            return None
        payload=request.get_json(silent=True) if path=='/api/vouchers/adjust' else None
        read_request = (request.method in ('GET', 'HEAD') or request.endpoint in _READ_PREVIEWS)
        if read_request or (isinstance(payload,dict) and payload.get('phase')=='inspect'):
            from core.contracts import request_memo
            context=request_memo.scope();context.__enter__()
            request.environ['_ledger_read_context']=context
        safe=(path.startswith('/api/statement-formats') or path in ('/api/workspaces','/api/ledgers','/api/workspace','/api/catalog')
              or path=='/api/corrections' or path.startswith('/api/runs')
              or (path.startswith('/api/corrections/') and not path.endswith('/options')))
        # Providers that gather network inputs own their checked mutation scopes.
        separate_write_scope = request.endpoint in (
            'ops.put_credentials', 'ops.verify_credentials', 'ops.post_prices_refresh', 'ops.post_month_end_fx', 'ops.post_quote_review', 'api_refresh_net_worth_estimates',
            'ops.preview_entry',
        )
        if request.endpoint == 'ops.post_entry' or (request.endpoint == 'ops.patch_entry'
                and entries_mod.MANUAL_ID_RE.fullmatch(str((request.view_args or {}).get('entry_id') or ''))):
            body = request.get_json(silent=True)
            if isinstance(body, dict) and isinstance(body.get('prepaid'), dict):
                separate_write_scope = True
        if safe or separate_write_scope or (path=='/api/setup' and request.method in ('GET','HEAD')) or path=='/api/setup/initialization/recover':return None
        root=_root()
        status_read = _apply_status_read()
        frozen_policy = request.endpoint == 'api_closes' or (
            request.endpoint in ('api_statements','api_report_view','api_account_balances','api_report_drill')
            and bool(request.args.get('asof','').strip()))
        if read_request and _workspace_routes().publication.pending_apply_months(root):
            # The apply worker owns the root lock until publication settles.
            # Status and issued snapshots must remain reachable in that window.
            if status_read:
                observation = _workspace_routes().publication.reading_apply_status(root,frozen=frozen_policy)
                observation.__enter__()
                request.environ['_ledger_apply_status_observation'] = observation
                return None
            _workspace_routes().publication.require(root)
        manager=_workspace_routes().lock(root)
        try:manager.__enter__()
        except WalletError as exc:
            raise corrections.CorrectionError(str(exc),code='ledger_busy',status=409) from exc
        request.environ['_ledger_correction_read_write_lock']=manager
        if conflict := _check_pinned_write():
            return conflict
        manual_update = (request.endpoint == 'ops.patch_entry'
                         and entries_mod.MANUAL_ID_RE.fullmatch(str((request.view_args or {}).get('entry_id','')).strip()))
        if manual_update or request.endpoint in ('ops.put_policy','ops.get_policy_recovery','ops.post_policy_recovery'):
            # These entries verify all other publication gates before resuming their own intent.
            return None
        if status_read:
            _workspace_routes().publication.require_status(root,frozen=frozen_policy)
        else:
            _workspace_routes().publication.require(root, write=not read_request and request.method != 'OPTIONS')

    @app.after_request
    def finish_apply_status_observation(response):
        observation = request.environ.pop('_ledger_apply_status_observation', None)
        if observation is not None:
            try:
                observation.__exit__(None, None, None)
            except corrections.CorrectionError as exc:
                return current_app.make_response(_correction_error(exc))
            except InitializationError as exc:
                return current_app.make_response(_initialization_error(exc))
        return response

    @app.teardown_request
    def correction_boundary_release(error=None):
        observation = request.environ.pop('_ledger_apply_status_observation', None)
        if observation is not None:
            outcome = (type(error), error, error.__traceback__) if error else (None, None, None)
            observation.__exit__(*outcome)
        manager=request.environ.pop('_ledger_correction_read_write_lock',None)
        if manager is not None:manager.__exit__(None,None,None)
        context=request.environ.pop('_ledger_read_context',None)
        if context is not None:context.__exit__(None,None,None)

    @app.errorhandler(HTTPException)
    def _api_json_errors(e):
        """蓝图处理器覆盖不到的两类也要 JSON（坑 33）：
        ① URL 没匹配到任何路由（路由级 404 不经过任何蓝图）；
        ② webapp.py 里蓝图之外的 /api/summary|transactions|statements。
        非 /api/ 路径维持原响应——页面路由的 404 就该是 HTML。
        """
        if not (request.path or "").startswith("/api/"):
            return e
        return _json_error_body(e)

    return app
