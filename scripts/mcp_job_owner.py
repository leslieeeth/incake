"""Own one Ledger correction worker through finalization, independent of MCP transport."""
import json
import os
from pathlib import Path
import re
import sys
import threading


def own(request):
    code = Path(request["code"])
    manifest = Path(request["installation"]) if request.get("installation") else None
    if manifest and (not request.get("installation_id") or code != manifest.parent / "app"
                     or Path(__file__).resolve().parent != code / "scripts"):
        raise ValueError("MCP 安装绑定不完整，请重新连接。")
    sys.path[:0] = [str(code / "scripts"), str(code)]
    from mcp_backend import BookBinding, LedgerToolError, LocalLedger

    binding = BookBinding(Path(request["home"]), request["ledger"], Path(request["root"]),
                          manifest, request.get("version"), request.get("installation_id"),
                          sdk=Path(request["sdk"]) if request.get("sdk") else None,
                          grant=request.get("grant"), access=request.get("access", "read"))
    path = request["path"]
    if not re.fullmatch(r"/api/corrections/cor-[a-f0-9]{32}/(preview|execute)", path):
        raise ValueError("更正任务类型无效。")
    if binding.grant is not None and binding.access != "monthly":
        raise LedgerToolError("此连接没有月度操作权限。", "permission_changed", 409)
    os.environ.update(LEDGER_DATA_HOME=str(binding.data_home), LEDGER_ROOT=str(binding.expected_root))
    ledger = LocalLedger(binding, code)
    if ledger.identity != tuple(request["identity"]):
        raise LedgerToolError("原账本目录已改变，请重新绑定。", "binding_changed", 409)
    return ledger._request("POST", path, request["query"], request["body"])


def main():
    # This process starts fresh for one admission. All new threads belong to
    # that admission, including the watcher that finalizes the physical lease.
    existing = set(threading.enumerate())
    try:
        try:
            result = {"value": own(json.load(sys.stdin))}
        except Exception as exc:
            result = {"error": getattr(exc, "detail", "Ledger 未能受理本次任务，请回读原草稿。"),
                      "code": getattr(exc, "code", "job_start_failed"), "status": getattr(exc, "status", 409)}
        try:
            print(json.dumps(result, ensure_ascii=False), flush=True)
        except BrokenPipeError:
            pass  # Client disappeared; the owned job must still reach its durable outcome.
    finally:
        for thread in set(threading.enumerate()) - existing:
            thread.join()


if __name__ == "__main__":
    main()
