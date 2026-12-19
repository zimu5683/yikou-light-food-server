"""缺少目标日期列时仍补齐资料（不写日期 1）的回归测试。"""
from __future__ import annotations

import datetime as dt
import json

from app.wps.errors import WpsCloudError
from app.wps.executor import apply_plan, _build_journal_record
from app.wps.ledger import SyncLedger
from app.wps.models import CloudOrder
from app.wps.planner import build_plan, format_plan, summarize_plan
from app.wps.recovery import classify_journal_sheet


TARGET = dt.date(2026, 9, 11)  # 周五
WEEKDAY_MARK = ("周五",)

# 表头故意没有 9.11 目标日期列；日期区间（电话右一 ~ 类型左一）里只有 9.10。
HEADER = {
    0: "名字", 1: "地址", 2: "电话", 3: "9.10 周四",
    4: "类型", 5: "餐种", 6: "总餐次", 7: "已出餐", 8: "剩余餐", 9: "备注",
    11: "9.10 周四",
}


def make_grid(rows):
    grid = {(1, col): text for col, text in HEADER.items()}
    for idx, row in enumerate(rows, start=2):
        for col, text in row.items():
            if text not in (None, ""):
                grid[(idx, col)] = str(text)
    return grid


class FakeCli:
    path = "/fake/kdocs-cli"

    def __init__(self, grid, *, fail_write=False):
        self.grid = dict(grid)
        self.fail_write = fail_write
        self.writes = []
        self.inserts = []
        self.deletes = []
        self.formats = []
        self.sorts = []

    def sheets_info(self, file_id):
        return [{"sheetId": 1, "sheetName": "Sheet1", "rowTo": 200, "colTo": 50}]

    def read_grid(self, file_id, worksheet_id, row_from, row_to, col_from, col_to,
                  *, with_format=False):
        hits = {key: value for key, value in self.grid.items()
                if row_from <= key[0] <= row_to and col_from <= key[1] <= col_to}
        if with_format:
            return {key: {"text": str(value), "fill": ""} for key, value in hits.items()}
        return hits

    def write_cells(self, file_id, worksheet_id, cells):
        if self.fail_write:
            raise WpsCloudError("模拟写入失败")
        cells = [dict(cell) for cell in cells]
        self.writes.append(cells)
        for cell in cells:
            self.grid[(int(cell["row"]) - 1, int(cell["col"]) - 1)] = str(cell["value"])

    def read_formulas(self, file_id, worksheet_id, row_from, row_to, col_from, col_to):
        return {key: str(value) for key, value in self.grid.items()
                if row_from <= key[0] <= row_to and col_from <= key[1] <= col_to
                and str(value).startswith("=")}

    def insert_rows(self, file_id, worksheet_id, *, row, count):
        self.inserts.append((row, count))
        lo = row - 1
        shifted = {}
        for (r, c), value in self.grid.items():
            shifted[(r if r < lo else r + count, c)] = value
        self.grid = shifted

    def delete_rows(self, file_id, worksheet_id, *, row, count):
        self.deletes.append((row, count))
        lo, hi = row - 1, row - 1 + count - 1
        shifted = {}
        for (r, c), value in self.grid.items():
            if r < lo:
                shifted[(r, c)] = value
            elif r > hi:
                shifted[(r - count, c)] = value
        self.grid = shifted

    def write_format_ops(self, file_id, worksheet_id, ops):
        self.formats.append([dict(op) for op in ops])

    def read_cell_format(self, file_id, worksheet_id, row, col):
        return None

    def sort_range(self, file_id, worksheet_id, *, range_ref, key, order="asc",
                   header=False, **kwargs):
        import re
        match = re.match(r"^([A-Z]+)(\d+):([A-Z]+)(\d+)$", str(range_ref))
        assert match, range_ref

        def col_index(letters):
            value = 0
            for ch in letters:
                value = value * 26 + (ord(ch) - 64)
            return value - 1

        c0, c1 = col_index(match.group(1)), col_index(match.group(3))
        first = int(match.group(2)) - 1 - (1 if header else 0)
        last = int(match.group(4)) - 1
        key_col = col_index(key)
        rows = sorted(
            range(first, last + 1),
            key=lambda row: (1, "") if not str(
                self.grid.get((row, key_col), "") or "").strip()
            else (0, str(self.grid.get((row, key_col), ""))),
        )
        block = {(r, c): v for (r, c), v in self.grid.items()
                 if first <= r <= last and c0 <= c <= c1}
        for r in range(first, last + 1):
            for c in range(c0, c1 + 1):
                self.grid.pop((r, c), None)
        for offset, src in enumerate(rows):
            for c in range(c0, c1 + 1):
                if (src, c) in block:
                    self.grid[(first + offset, c)] = block[(src, c)]

    def delete_columns(self, file_id, worksheet_id, *, column, rows):
        col = column - 1
        shifted = {}
        for (r, c), value in self.grid.items():
            if c == col:
                continue
            shifted[(r, c - 1 if c > col else c)] = value
        self.grid = shifted

    def authenticated(self):
        return True


def _orders():
    return [
        CloudOrder("东湖中餐", "张", "小", "111", "中餐", "经济", 6,
                   row=3, order_no="W1", rows=(3,), weekday_marks=WEEKDAY_MARK),
        CloudOrder("东湖中餐", "新人", "小", "222", "中餐", "经济", 3,
                   row=4, order_no="W2", rows=(4,), weekday_marks=WEEKDAY_MARK),
    ]


def _plan(cli, orders, ledger=None, *, fill=True, sort=False):
    return build_plan(
        cli,
        local_orders={"东湖中餐": orders},
        tables={"东湖中餐": {"file_id": "F1"}},
        target=TARGET,
        ledger=ledger,
        marker_enabled=False,
        run_date=TARGET,
        address_order={"东湖中餐": []},
        sort_enabled=sort,
        fill_missing_date_sheets={"东湖中餐"} if fill else None,
    )[0]


def test_missing_target_column_is_filled_when_enabled():
    cli = FakeCli(make_grid([
        {0: "张", 2: "111", 4: "中餐", 5: "经济", 6: "5",
         7: "=SUM(D3:D3)", 8: "=G3-H3"},
    ]))
    plan = _plan(cli, _orders())

    assert plan.target_missing is True
    assert plan.target_col == 0
    assert plan.date_cols == [4], "其余日期列仍用于公式"
    assert any("没有 9.11" in warning and "不写日期 1" in warning
               for warning in plan.warnings)
    text = format_plan([plan])
    assert "无目标日期列" in text and "不写日期 1" in text

    existing = next(c for c in plan.changes if c.kind == "existing")
    new = next(c for c in plan.changes if c.kind == "new")
    assert existing.target_missing and new.target_missing
    assert existing.total_before == 5 and existing.total_after == 11
    assert existing.needs_write is True
    assert new.total_after == 3 and new.needs_write is True
    assert existing.target_col == 0 and new.target_col == 0
    assert summarize_plan([plan])["to_update"] == 1
    assert summarize_plan([plan])["to_append"] == 1


def test_missing_target_column_keeps_old_refusal_when_not_selected():
    cli = FakeCli(make_grid([
        {0: "张", 2: "111", 4: "中餐", 5: "经济", 6: "5"},
    ]))
    plan = _plan(cli, _orders(), fill=False)
    assert plan.target_missing is False
    assert plan.changes == []
    assert any("请确认协作者是否已加好当天的列" in warning
               for warning in plan.warnings)


def test_missing_target_column_with_empty_local_sheet_does_not_enable_fill():
    cli = FakeCli(make_grid([
        {0: "张", 2: "111", 4: "中餐", 5: "经济", 6: "5"},
    ]))
    plan = _plan(cli, [], fill=True)
    assert plan.target_missing is False
    assert plan.changes == []
    assert any("请确认协作者是否已加好当天的列" in warning
               for warning in plan.warnings)


def test_missing_target_fill_works_with_sort_and_marker(tmp_path):
    from app.wps.common import weekday_number

    cli = FakeCli(make_grid([
        {0: "张", 1: "大西", 2: "111", 4: "中餐", 5: "经济", 6: "5",
         7: "=SUM(D3:D3)", 8: "=G3-H3"},
    ]))
    orders = [
        CloudOrder("东湖中餐", "张", "大西", "111", "中餐", "经济", 6,
                   row=3, order_no="W1", rows=(3,), weekday_marks=WEEKDAY_MARK),
        CloudOrder("东湖中餐", "新人", "A1", "222", "中餐", "经济", 3,
                   row=4, order_no="W2", rows=(4,), weekday_marks=WEEKDAY_MARK),
    ]
    ledger = SyncLedger(tmp_path / "state.json")
    plan = _plan(cli, orders, ledger=ledger, sort=True)
    result = apply_plan(cli, [plan], ledger=ledger, marker_enabled=True)
    assert result["failed"] == 0, result
    # 新客户地址「A1」自然排在「大西」前面：排序后新人第 3 行、张第 4 行
    assert cli.grid[(2, 0)] == "新人"
    assert cli.grid[(3, 0)] == "张"
    assert cli.grid[(2, 6)] == "3" and cli.grid[(3, 6)] == "11"
    # 日期区间 D 列仍保持空白（没有写 1）
    assert (2, 3) not in cli.grid and (3, 3) not in cli.grid
    # 其它字段照常写：通讯记号仍按原规则写在表头
    assert cli.grid[(1, 12)] == str(weekday_number(TARGET))


def test_apply_fills_all_fields_without_writing_date_mark(tmp_path):
    cli = FakeCli(make_grid([
        {0: "张", 2: "111", 4: "中餐", 5: "经济", 6: "5",
         7: "=SUM(D3:D3)", 8: "=G3-H3"},
    ]))
    ledger = SyncLedger(tmp_path / "state.json")
    plan = _plan(cli, _orders(), ledger=ledger)
    result = apply_plan(cli, [plan], ledger=ledger, marker_enabled=False)
    assert result["failed"] == 0, result
    assert result["sheets"][0]["status"] == "ok"

    # 老客户：总餐次累加，其它信息保持完整
    assert cli.grid[(2, 6)] == "11"
    # 新客户插到第 4 行：姓名/地址/电话/类型/餐种/总餐次/公式齐全
    assert cli.grid[(3, 0)] == "新人"
    assert cli.grid[(3, 1)] == "小"
    assert cli.grid[(3, 2)] == "'222"
    assert cli.grid[(3, 4)] == "中餐"
    assert cli.grid[(3, 5)] == "经济"
    assert cli.grid[(3, 6)] == "3"
    assert cli.grid[(3, 7)] == "=SUM(D4:D4)"
    assert cli.grid[(3, 8)] == "=G4-H4"
    # 日期区间里没有任何 1（表头本就没有目标日期列；其它日期格也未写）
    assert (3, 3) not in cli.grid
    assert cli.grid.get((1, 3)) == "9.10 周四"
    # 账本记录已上传成功（仍按正常锚点记）
    assert ledger.synced_local("2026-09-11", "F1", "张", "111") == 6
    assert ledger.synced_local("2026-09-11", "F1", "新人", "222") == 3

    # 同一批重复上传：云端不再加餐，也不写日期 1
    before = dict(cli.grid)
    second = apply_plan(cli, [_plan(cli, _orders(), ledger=ledger)],
                        ledger=ledger, marker_enabled=False)
    assert cli.grid == before
    assert second["failed"] == 0


def test_precheck_refuses_if_target_column_appears_after_preview(tmp_path):
    cli = FakeCli(make_grid([
        {0: "张", 2: "111", 4: "中餐", 5: "经济", 6: "5",
         7: "=SUM(D3:D3)", 8: "=G3-H3"},
    ]))
    plan = _plan(cli, _orders()[:1])
    # 计划之后协作者补上了 9.11 列（替换其它日期表头）
    cli.grid[(1, 3)] = "9.11 周五"
    result = apply_plan(cli, [plan], ledger=None, marker_enabled=False)
    assert result["failed"] >= 1 or result["status"] != "ok"
    assert not cli.writes, "出现目标日期列后必须重新预览，不能写入"
    assert "9.11" in json.dumps(result, ensure_ascii=False)


def test_journal_classification_accepts_missing_target_record(tmp_path):
    cli = FakeCli(make_grid([
        {0: "张", 2: "111", 4: "中餐", 5: "经济", 6: "5",
         7: "=SUM(D3:D3)", 8: "=G3-H3"},
    ]))
    plan = _plan(cli, _orders())
    record = _build_journal_record(plan, 1, False, None)
    record["status"] = "verified"
    assert record["target_missing"] is True
    assert record["target_col"] == 0
    apply_plan(cli, [plan], ledger=None, marker_enabled=False)
    classified = classify_journal_sheet(cli, record, with_details=True)
    assert classified["state"] == "verified", classified
    details = classified["details"]
    assert details["target_missing"] is True
    assert details["target_col"] == 0


def test_missing_target_without_other_date_columns_warns_and_skips_formula():
    cli = FakeCli({
        (1, 0): "名字", (1, 1): "地址", (1, 2): "电话",
        (1, 3): "类型", (1, 4): "餐种", (1, 5): "总餐次",
        (1, 6): "已出餐", (1, 7): "剩余餐", (1, 8): "备注",
    })
    plan = _plan(cli, _orders()[:1])
    assert plan.target_missing is True
    assert plan.date_cols == []
    assert any("不生成已出餐/剩余餐公式" in warning for warning in plan.warnings)
    cli2 = FakeCli(dict(cli.grid))
    result = apply_plan(cli2, [plan], ledger=None, marker_enabled=False)
    assert result["failed"] == 0


def test_rebuild_marks_missing_target_existing_rows_as_synced():
    from app.wps.rebuild import (MARK_SYNCED, REASON_TARGET_ABSENT,
                                 build_rebuild, format_rebuild)

    cli = FakeCli(make_grid([
        {0: "张", 2: "111", 4: "中餐", 5: "经济", 6: "5"},
    ]))
    plan = _plan(cli, _orders()[:1])
    proposal = build_rebuild([plan])
    row = proposal.sheets[0].rows[0]
    assert row.decision == MARK_SYNCED and row.reason == REASON_TARGET_ABSENT
    assert proposal.sheets[0].entries["张\u0000111"]["slots"] == [6]
    assert "云端没有目标日期列" in format_rebuild(proposal)


# ----------------------------------------------------------------------
# 配置：默认全部 8 张（含杭电午餐/晚餐），支持显式关闭/只选部分
# ----------------------------------------------------------------------
def test_missing_date_fill_tables_config_normalization():
    from app.core.config import (
        default_wps_missing_date_fill_tables,
        normalize_wps_missing_date_fill_tables,
    )
    from app.core.config import AppConfig

    defaults = default_wps_missing_date_fill_tables()
    assert defaults == [
        "东湖中餐", "衣锦中餐", "医学院中餐", "杭电午餐",
        "东湖晚餐", "衣锦晚餐", "医学院晚餐", "杭电晚餐",
    ]
    defaults.append("污染")
    assert "污染" not in default_wps_missing_date_fill_tables()
    assert normalize_wps_missing_date_fill_tables(None) == [
        "东湖中餐", "衣锦中餐", "医学院中餐", "杭电午餐",
        "东湖晚餐", "衣锦晚餐", "医学院晚餐", "杭电晚餐",
    ]
    assert normalize_wps_missing_date_fill_tables([]) == []
    assert normalize_wps_missing_date_fill_tables(
        [" 东湖中餐 ", "未知", "东湖中餐", "杭电午餐"]
    ) == ["东湖中餐", "杭电午餐"]
    # 旧配置没有这个键时，构造出来的默认是全部 8 张
    cfg = AppConfig()
    assert cfg.wps_missing_date_fill_tables == defaults[:-1]


# ----------------------------------------------------------------------
# Bridge 预览/上传前后说明 + 配置开关
# ----------------------------------------------------------------------
def test_bridge_preview_and_upload_explain_missing_date_fill(tmp_path, monkeypatch):
    from app.api import bridge as bridge_module
    from app.api.bridge import Bridge
    from app.wps.common import WEEKDAYS
    from app.wps.sync import target_date_for

    target = target_date_for(start_hour=20, end_hour=10)
    weekday = WEEKDAYS[target.weekday()]
    excel = tmp_path / "排单.xlsx"
    excel.write_bytes(b"xlsx")

    other = target - dt.timedelta(days=1)
    other_label = f"{other.month}.{other.day} 周X"
    grid = make_grid([
        {0: "张", 2: "111", 4: "中餐", 5: "经济", 6: "5",
         7: "=SUM(D3:D3)", 8: "=G3-H3"},
    ])
    grid[(1, 3)] = other_label
    grid[(1, 11)] = other_label
    cli = FakeCli(grid)
    orders = [
        CloudOrder("东湖中餐", "张", "小", "111", "中餐", "经济", 6,
                   row=3, order_no="W1", rows=(3,), weekday_marks=(weekday,)),
        CloudOrder("东湖中餐", "新人", "小", "222", "中餐", "经济", 3,
                   row=4, order_no="W2", rows=(4,), weekday_marks=(weekday,)),
    ]
    ledger_path = tmp_path / "wps_sync_state.json"
    bridge = Bridge(config_path=str(tmp_path / "config.json"))
    cfg = bridge._config
    cfg.excel_path = excel
    cfg.wps_enabled = True
    cfg.wps_marker_enabled = False
    cfg.wps_sort_enabled = False
    cfg.wps_tables = {"东湖中餐": {"name": "东湖午餐9月.xlsx", "file_id": "F1"}}

    monkeypatch.setattr(bridge_module, "effective_tables",
                        lambda _cfg: {"东湖中餐": {"file_id": "F1"}})
    monkeypatch.setattr(bridge_module, "SyncLedger",
                        lambda *a, **k: SyncLedger(ledger_path))
    monkeypatch.setattr(bridge_module, "read_local_orders",
                        lambda path, log=None: {"东湖中餐": orders})
    monkeypatch.setattr(bridge, "_wps_cli", lambda: cli)

    preview = bridge.wps_preview()
    assert preview["ok"] is True, preview
    assert preview["missing_date_fill"]["sheets"] == ["东湖中餐"]
    assert "不写日期 1" in preview["missing_date_fill"]["message"]
    assert preview["tables"][0]["target_missing"] is True
    assert preview["tables"][0]["changes"][0]["target_missing"] is True
    assert any("不写日期 1" in warning for warning in preview["warnings"])
    # 上传前的顶部总警告不要：这里是正常的结构化字段 + 逐表警告，不是全局横幅。

    uploaded = bridge.wps_upload(preview["preview_id"])
    assert uploaded["ok"] is True, uploaded
    assert uploaded["missing_date_fill"]["sheets"] == ["东湖中餐"]
    assert "不写日期 1" in uploaded["missing_date_fill"]["message"]
    assert cli.grid[(2, 6)] == "11"
    assert cli.grid[(3, 6)] == "3"
    assert (3, 3) not in cli.grid
    assert SyncLedger(ledger_path).synced_local(
        target.isoformat(), "F1", "张", "111") == 6

    # 配置里取消勾选该表：不再补齐，恢复旧行为（只警告、不写入）
    cfg.wps_missing_date_fill_tables = []
    preview2 = bridge.wps_preview()
    assert preview2["ok"] is True
    assert preview2["missing_date_fill"] is None
    assert preview2["tables"][0]["target_missing"] is False
    assert preview2["tables"][0]["changes"] == []


def test_bridge_status_and_save_include_missing_date_fill_setting(
        tmp_path, monkeypatch):
    from app.api import bridge as bridge_module
    from app.api.bridge import Bridge

    bridge = Bridge(config_path=str(tmp_path / "config.json"))
    monkeypatch.setattr(bridge_module, "SyncLedger",
                        lambda *a, **k: SyncLedger(tmp_path / "state.json"))
    monkeypatch.setattr(bridge, "_wps_cli",
                        lambda: (_ for _ in ()).throw(WpsCloudError("no cli")))
    status = bridge.wps_status()
    assert status["missing_date_fill_tables"] == [
        "东湖中餐", "衣锦中餐", "医学院中餐", "杭电午餐",
        "东湖晚餐", "衣锦晚餐", "医学院晚餐", "杭电晚餐",
    ]
    assert bridge.save_wps_config({
        "missing_date_fill_tables": ["东湖中餐", "杭电午餐"],
    }) == {"ok": True}
    assert bridge._config.wps_missing_date_fill_tables == ["东湖中餐", "杭电午餐"]
    # 不传该键时保持原值（白名单语义）
    assert bridge.save_wps_config({"marker_enabled": False}) == {"ok": True}
    assert bridge._config.wps_missing_date_fill_tables == ["东湖中餐", "杭电午餐"]

