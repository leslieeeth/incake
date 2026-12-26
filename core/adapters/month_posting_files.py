"""Bound month file, review audit, matching rules and durable register for posting."""
import os

import yaml
from core import blocks

from core.contracts import operation_paths
from core.adapters import durable_records, review_queue_file
from core.adapters.month_apply_journal import require_writer
from core.blocks import ManualFileError, write_marked_block
from core.contracts.errors import CloseError
from core.application.ports.apply_writer import MonthFileState

MARK_IN = blocks.AUTO_MARK_IN
MARK_OUT = blocks.AUTO_MARK_OUT


class FileMonthPostingFiles:
    def __init__(self, root, month, *, rules, debug):
        self.root = root
        self.month = month
        self.rules = rules
        self.debug = debug

    def read_queue(self, *, required=False):
        if not required:
            return review_queue_file.load_queue(self.root, self.month)
        path = operation_paths.queue_path(self.root, self.month)
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    def month_path(self):
        return month_file(self.root, self.month)

    def write_corporate_actions(self, text, *, writer):
        return write_corporate_actions(self.root, self.month, text, writer=writer)

    def write_month_block(self, lines, stamp="", *, writer):
        _write_month_block(self.root, self.month, lines, stamp, writer=writer, debug=self.debug)

    def read_previous_posting(self):
        path = self.month_path()
        if not path.exists():
            return None
        content, metadata = path.read_bytes(), path.stat()
        return MonthFileState(content, metadata.st_atime_ns, metadata.st_mtime_ns)

    def preserve_unchanged_mtime(self, before, *, writer):
        require_writer(self.root, self.month, writer)
        path = self.month_path()
        if before is None or path.read_bytes() != before.content:
            return
        # A byte-identical reapply must not stale downstream reports.
        if writer is None:
            os.utime(path, ns=(before.atime_ns, before.mtime_ns))
        else:
            writer.set_mtime(path, before.mtime_ns)

    def read_durables(self):
        return durable_records.load(self.root)

    def publish(self, *, retained_durables, replace_durables, retired_durables,
                new_durables, new_rules, transfer_ids, writer, say, debug, now):
        root, month = self.root, self.month
        require_writer(root, month, writer)
        durable_path = root / "config" / "durables.yaml"

        # 旧费用决定可能已学过规则。转为划转后只撤回同月、同来源学得的
        # 规则，手写规则与其他交易学得的规则保留。
        for index, rule in reversed(list(enumerate(self.rules.load_rules(
                path=self.rules.rules_path(root), include_generic=True, include_disabled=True)))):
            if (rule.get("learned_from") in transfer_ids
                    and rule.get("effective_from") == month):
                self.rules.delete_rule(root, index, writer=writer)
        receipts = []
        if new_rules:
            # 文本追加的实现搬进 `config/rules.append_rule`（B1 断点②）：
            # 改判路径（`core/queue_api.set_override` 的 `add_rule`）要学的是
            # 同一件事，两处各写一遍必然分叉——去重口径、`rules:` 空文档升级、
            # 保住手写注释这三件，都是踩过才知道的。
            stamp = now().replace(microsecond=0).isoformat()
            n = 0
            for r in new_rules:
                # Never revive a skipped request after the conflicting rule is removed.
                added = self.rules.append_rule(root, {**r, "recorded_on": stamp,
                                                      "comment": month}, writer=writer)
                receipts.append(("learned_rules" if added else "skipped_rules", r))
                if added:
                    n += 1
            if n:
                say(f"学会分类规则 {n} 条")
                debug(f"规则追加 {n} 条 → {self.rules.rules_path(root)}")



        if durable_path.exists():
            text = durable_path.read_text(encoding="utf-8")
            if replace_durables:
                header = []
                for line in text.splitlines():
                    if not line.startswith("#"):
                        break
                    header.append(line)
                body = yaml.safe_dump(retained_durables, allow_unicode=True, sort_keys=False)
                content = ("\n".join(header) + "\n" if header else "") + body
                if writer is None:
                    tmp = durable_path.with_suffix(".yaml.tmp")
                    tmp.write_text(content, encoding="utf-8", newline="\n")
                    os.replace(tmp, durable_path)
                else:
                    writer.replace(durable_path, content.encode("utf-8"))
        if new_durables:


            added = durable_records.register(root, new_durables, writer=writer)
            if added:
                say(f"耐用品台账登记 {added} 件")
                debug(f"耐用品台账登记 {added} 件 → "
                      f"{root / 'config' / 'durables.yaml'}")
        stored=review_queue_file.load_queue(root,month)
        dirty=False
        if retired_durables:
            remaining=[r for r in stored.get("retired_durables") or [] if r not in retired_durables]
            if remaining:stored["retired_durables"]=remaining
            else:stored.pop("retired_durables",None)
            dirty=True
        for field, rule in receipts:
            record = {"source_id": rule.get("learned_from"), "account": rule["account"],
                      "keywords": rule["keywords"]}
            if record not in (stored.get(field) or []):
                stored.setdefault(field, []).append(record)
                dirty = True
        if dirty:
            # Write only the stored audit document, never its read-time projection.
            review_queue_file.write_queue(operation_paths.queue_path(root, month), stored, writer=writer)


def month_file(root, month):
    return operation_paths.month_file(root, month)


def _write_month_block(root, month, txns_text_lines, stamp="", *, writer, debug):
    """在月文件内幂等维护 auto-import 标记块；无标记的既有手工文件拒绝写入。

    `stamp`：并账戳（`month_state.format_block_stamp`），接在开标记行尾——
    月度状态机据它判「入账之后识别结果/确认/改判有没有改动」（F-78 ③）。
    """
    require_writer(root, month, writer)
    mf = month_file(root, month)
    mark_in, mark_out = (MARK_IN.format(month=month) + stamp,
                         MARK_OUT.format(month=month))
    try:
        write_marked_block(
            mf, mark_in, mark_out, txns_text_lines,
            header=f"; {month} 序时账（自动块由 close_month.py 维护）",
            what="自动入账", writer=writer,
        )
    except ManualFileError as e:
        raise CloseError(f"{month} 的月账本是手工维护的，不能自动入账"
                         "（需先在该文件里加入自动入账的标记行）",
                         debug=str(e)) from e
    debug(f"入账 → {mf}")

    # include 的维护是**唯一实现**（core/blocks.ensure_month_include）：
    # 手动记一笔也要建月文件、也要保证它进 include 链，两处各写一遍必分岔。
    if blocks.ensure_month_include(root, month, writer=writer):
        debug(f'main.bean 追加 include "ledger/{month[:4]}/{month[5:7]}.bean"')


CA_MARK_IN = ";; >>> corporate-actions {month}（机读公司行动，勿手改本块；重跑本脚本整块替换）"
CA_MARK_OUT = ";; <<< corporate-actions {month}"


def write_corporate_actions(root, month, text, *, writer):
    """把专段写进月文件（幂等整块替换）并保证 main.bean 里有 include。"""
    require_writer(root, month, writer)
    mf = operation_paths.month_file(root, month)
    _seed_month_file(root, month, writer)
    body = text.rstrip("\n").splitlines() if text.strip() else [
        "; 本月无机读到的公司行动"]
    status = blocks.write_appended_block(
        mf, CA_MARK_IN.format(month=month), CA_MARK_OUT.format(month=month),
        body, writer=writer, header=f"; {month} 序时账（自动块由 close_month.py 维护）")
    included = blocks.ensure_month_include(root, month, writer=writer)
    return status, included


def _seed_month_file(root, month, writer):
    ""






    mf = operation_paths.month_file(root, month)
    if mf.exists() and mf.read_text(encoding="utf-8").strip():
        return
    mf.parent.mkdir(parents=True, exist_ok=True)
    blocks._replace(mf,
        f"; {month} 序时账（自动块由 close_month.py 维护）\n\n"
        + blocks.AUTO_MARK_IN.format(month=month) + "\n\n"
        + blocks.AUTO_MARK_OUT.format(month=month) + "\n",
        writer)
