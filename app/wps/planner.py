"""构建云端写入计划与人类可读预览（只读，不写云端）。"""

from __future__ import annotations

import datetime as _dt
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from app.wps.cli import KdocsCli
from app.wps.common import (
    CELL_MARK,
    FIRST_DATA_ROW,
    HEADER_ADDRESS,
    HEADER_KIND,
    HEADER_LEFT,
    HEADER_NAME,
    HEADER_PHONE,
    HEADER_REMARK,
    HEADER_ROW,
    HEADER_SERVED,
    HEADER_TOTAL,
    HEADER_TYPE,
    MAX_READ_CELLS,
    cli_batch_enabled,
    MAX_SORT_COL,
    SORT_FLAG_BLANK,
    SORT_FLAG_EXISTING,
    SORT_FLAG_NEW,
    WEEKDAYS,
    WPS_PLAN_WORKERS,
    _address_key,
    _as_int,
    _find_column,
    build_address_ranks,
    content_last_col,
    effective_last_col,
    canonical_address,
    column_name,
    date_headers,
    date_region,
    find_marker_column,
    find_target_column,
    parse_date_header,
    person_key,
    read_grid_chunked,
    scan_region,
    sort_key_column,
    sort_key_value,
    weekday_number,
)
from app.wps.errors import WpsCloudError
from app.wps.ledger import SyncLedger
from app.wps.models import (LEDGER_SNAPSHOT_ABSENT, Change, CloudOrder,
                           InsertBlock, SheetPlan)

def formula_cells_for_new_rows(plan: SheetPlan, rows: Sequence[int]) -> list[dict[str, Any]]:
    """为新增行生成已出餐/剩余餐公式，日期列按表头动态识别。"""
    served = plan.columns.get("served") or 0
    left = plan.columns.get("left") or 0
    total = plan.columns.get("total") or 0
    date_columns = plan.date_cols
    if not rows or not date_columns or not served or not left or not total:
        return []
    cells = []
    for row in rows:
        date_range = f"{column_name(min(date_columns))}{row}:{column_name(max(date_columns))}{row}"
        cells.extend((
            {"row": row, "col": served, "value": f"=SUM({date_range})"},
            {"row": row, "col": left,
             "value": f"={column_name(total)}{row}-{column_name(served)}{row}"},
        ))
    return cells

def _batch_date_check(orders: Sequence[CloudOrder],
                      target: _dt.date) -> tuple[str, str]:
    """核对本地表的批次日期，返回 ``(拒绝原因, 警告)``（两者最多一个非空）。

    本地排单表每一行都标着「这批要送的那天是周几」（`app/order/runner.py` 写入
    运行日+1 的周几；实测 2026-09-18 那批全是「周六」，目标日期 9.19 正是周六）。

    为什么必须核对：总餐次改成"云端 + 本次增量"之后，拿**别的日期**的本地表去
    上传会把同一批餐重复加一遍。所以出现**明确矛盾**时整张表拒绝写入：

    * 有星期标记的行**一行都不标目标周几** → 返回拒绝原因；
    * 部分行不符 → 只警告（可能是个别行来自别的批次）；
    * 一行标记都没有（人工做的表）→ 只警告，照常写入。
    """
    expected = WEEKDAYS[target.weekday()]
    marked = [order for order in orders if order.weekday_marks]
    if not marked:
        if not orders:
            return "", ""
        return "", (f"本地表里没有星期标记，无法核对批次日期"
                    f"（目标日期 {target.isoformat()} 是{expected}），已照常写入")
    mismatched = [order for order in marked if expected not in order.weekday_marks]
    if not mismatched:
        return "", ""
    seen: list[str] = []
    for order in mismatched:
        for mark in order.weekday_marks:
            if mark not in seen:
                seen.append(mark)
    shown = "、".join(seen[:3])
    if len(mismatched) == len(marked):
        reason = (f"本地排单表的星期标记是「{shown}」，与本次目标日期 "
                  f"{target.isoformat()}（{expected}）不符：这张本地表是**别的日期**的批次，"
                  f"上传会把同一批餐重复加到云端。已拒绝写入本表 —— "
                  f"请先在「订单处理」里重跑当天订单，再点上传。")
        return reason, reason
    names = "、".join(order.name for order in mismatched[:3])
    return "", (f"本地表里 {len(mismatched)} 行的星期标记不是「{expected}」"
                f"（{names}…），这些行可能来自别的批次，已按目标日期写入，请核对")


def _group_rows_per_person(orders: Sequence[CloudOrder],
                           ) -> tuple[list[list[CloudOrder]], list[str]]:
    """把本地同一子表的行按【姓名 + 电话】分组，**一人一组**（组内保持表内顺序）。

    用户 2026-09-18 明确：同一个人本地有几行，**云端就写几行**，每行各标当天 1 ——

    * 一晚下了两单（实测「雷丝淇」W25 + W5，各 1 餐）；
    * 一单两份被 ``app/order/runner.py`` 按份数写成两行（实测「柟」W33 两行）。

    两种都算"这一天吃两餐"：两行 = 两个槽位，各自的餐次记在各自那一行上，
    日期格都写 1。这样「闪时送下单」（``app/ordering/roster.py`` 按"日期格 == 1"出单、
    每单固定 1 份）会给她下两单、真的送两餐。

    槽位顺序 = 组内顺序 = 本地表的行顺序；云端同一个人的多行按**表内从上到下**对应。
    """
    groups: dict[tuple[str, str], list[CloudOrder]] = {}
    result: list[list[CloudOrder]] = []
    for order in orders:
        key = person_key(order.name, order.phone)
        if not key[0]:
            result.append([order])
            continue
        group = groups.get(key)
        if group is None:
            groups[key] = [order]
            result.append(groups[key])
        else:
            group.append(order)
    warnings: list[str] = []
    for group in result:
        if len(group) < 2:
            continue
        first = group[0]
        rows = "、".join(
            str(row) for order in group
            for row in (order.rows or ((order.row,) if order.row else ())))
        total = sum(order.meals for order in group)
        warnings.append(
            f"「{first.name}」（{first.phone}）在本地表里有 {len(group)} 行"
            f"（第 {rows} 行）：云端写 {len(group)} 行、各标当天 1，这天共 {total} 餐")
        for order in group[1:]:
            for label, mine, theirs in (("地址", first.address, order.address),
                                        ("类型", first.meal_type, order.meal_type),
                                        ("餐种", first.meal_kind, order.meal_kind)):
                if mine and theirs and mine != theirs:
                    warnings.append(
                        f"「{first.name}」多行的{label}不一致（「{mine}」/「{theirs}」），"
                        f"每一行各按自己的值写入，请核对")
                    break
    return result, warnings


def _has_order_identity(prev_orders: Sequence[str] | None) -> bool:
    """账本里有没有**可用**的槽位身份（至少一个非空订单号）。

    ``['']``（当时本地「订单」列是空的）算"没有身份"：长度上有个列表，身份上
    一个都没有 —— 只判断"有没有 orders 这个字段"会让它静默退回按行号配对。
    """
    return any(str(value or "").strip() for value in (prev_orders or []))


def _identityless_pairing_double_counts(group: Sequence[CloudOrder],
                                        prev_slots: Sequence[int]) -> bool:
    """账本没有订单身份时，按行号配对会不会把一笔旧订单**重复加餐**。

    判据是"旧行被新行顶掉"这个组合：

    * 本地行数比账本槽位多（末尾有行被当成全新槽位全额加餐），**且**
    * 账本前几个槽位里至少有一个在按行号配对时是**负增量**（本地行比槽位少，
      增量被截成 0 丢掉）。

    这时被丢掉的负增量与"多出来那一整行"往往是同一笔订单：本地行序变了
    （「订单处理」按 W 编号从大到小写行），旧行挪到后面被当成新槽位再全额加一遍。
    行数变多**本身**不报警 —— 新行追加在末尾、旧行逐一对得上时结果是准的，
    那种正常补单必须照常写入。
    """
    if len(group) <= len(prev_slots):
        return False
    for slot, order in enumerate(group[:len(prev_slots)], start=1):
        if order.meals <= 0:
            continue
        if order.meals < int(prev_slots[slot - 1] or 0):
            return True
    return False


def _anonymous_pairing_double_counts(slot_orders: Sequence[CloudOrder | None],
                                     prev_slots: Sequence[int]) -> bool:
    """账本**有**订单身份、但本地有些行没有订单号：按位置套进槽位会不会重复加餐。

    没有订单号的本地行没有身份可核对，只能按剩下的空位顺序配对，而它在**账本
    记着身份**的槽位上产生的任何增量都不可核对 —— 那一行完全可能是另一笔订单。

    判据（只看没有订单号、且落在账本槽位范围内的行）：

    * 落在账本**有身份**的槽位上还要求加餐（本地餐次 > 账本锚点），或
    * 有槽位的负增量被丢掉（本地餐次 < 账本锚点）**并且**本地行数比账本槽位多
      —— 多出来的那一行多半就是被顶掉的这一笔旧订单。

    两种情况都宁可失败关闭：这个人的云端行一个都不动，把问题亮在预览/日志里。
    按订单号核对过的行、以及账本之外末尾槽位上的新行不受影响 —— 那些是正常补单。
    """
    grew = len([order for order in slot_orders if order is not None]) > len(prev_slots)
    dropped = False
    for slot, order in enumerate(slot_orders, start=1):
        if order is None or slot > len(prev_slots):
            continue
        if str(order.order_no or "").strip():
            continue        # 这一行有订单号：配对是核对过的，走身份规则
        meals = int(order.meals or 0)
        prev = int(prev_slots[slot - 1] or 0)
        if meals > prev:
            return True
        if meals < prev:
            dropped = True
    return dropped and grew


def _slots_by_identity(group: Sequence[CloudOrder],
                       prev_orders: Sequence[str] | None) -> list[CloudOrder | None]:
    """按账本里每个槽位的订单号把本地行放回**槽位下标**；本地暂时缺行的槽位是 ``None``。

    本地行序不是稳定的：「订单处理」按 W 编号从大到小写行，正常补单也会让新单
    排到旧单前面。只按位置配对就会把新单套进旧槽位、旧单再全额加一遍（D02）。

    规则：账本第 i 个槽位的订单号能对上本地某一行 → 那一行排在位置 i（下标
    ``i-1``），返回列表长度按账本槽位数放齐。**账本有身份、本地却没有这一行的
    槽位留 ``None``**：这一笔订单只是暂时不在本地表里，云端那一行与账本锚点都
    不能动 —— 把后面的本地行整体前移去填这个洞，就是拿别的订单的锚点做减法，
    云端会永久多入账（D03）。

    剩下的本地行两类，都不许丢（丢一行就是丢一份餐）：

    * **带订单号但对不上账本**（本批新下的单）→ 放进"账本没有身份"的槽位
      （空身份槽位、账本之外的末尾槽位），放不下的追加到末尾；
    * **没有订单号**的没有身份可核对 → 沿用按行号填空位（含上面的洞）的旧行为。

    账本没有订单号（旧账本）时原样返回 ``list(group)``（没有洞）：调用方沿用
    按行号的位置配对。
    """
    orders = [str(value or "").strip() for value in (prev_orders or [])]
    if not any(orders):
        return list(group)
    remaining = list(group)
    slots: list[CloudOrder | None] = [None] * max(len(orders), len(group))
    for index, order_no in enumerate(orders, start=1):
        if not order_no:
            continue
        for position, order in enumerate(remaining):
            if str(order.order_no or "").strip() == order_no:
                slots[index - 1] = remaining.pop(position)
                break
    identified = [order for order in remaining if str(order.order_no or "").strip()]
    anonymous = [order for order in remaining if not str(order.order_no or "").strip()]
    # 新单优先填"账本没有身份"的位置；账本有身份的位置一个都不占（D03）
    vacant = [index for index, order_no in enumerate(orders, start=1) if not order_no]
    vacant += list(range(len(orders) + 1, len(slots) + 1))
    for position in vacant:
        if not identified:
            break
        slots[position - 1] = identified.pop(0)
    slots.extend(identified)
    # 没有订单号的行：按顺序填剩下的空位（含洞）
    for index in range(len(slots)):
        if not anonymous:
            break
        if slots[index] is None:
            slots[index] = anonymous.pop(0)
    slots.extend(anonymous)
    return slots


@dataclass
class _SheetPrefetch:
    """一张表的批量预取结果（build_plan 阶段一次性读好，逐表计算阶段直接用）。

    ``grid_ready`` 区分「还没预取」（False，逐表阶段自己读）与「预取过但读不了」
    （True + ``grid`` 为空 + ``infos`` 为空，逐表阶段会照原逻辑给警告/阻断）。
    """

    infos: list[dict[str, Any]] | None = None
    grid: dict[tuple[int, int], Any] | None = None
    grid_ready: bool = False
    #: 预取到的 used range（0-based 闭区间），延后读格式要用
    row_to: int = 0
    col_to: int = 0


def _grid_read_specs(file_id: str, worksheet_id: int, row_to: int, col_to: int,
                     *, with_format: bool = False) -> list[dict[str, Any]]:
    """把一次「整表读取」切成与 :func:`read_grid_chunked` 同口径的多块 spec。

    单次请求有格数上限，宽表必须分块；批量预取时把这些块平铺进同一批命令。
    """
    if row_to < 0 or col_to < 0:
        return []
    width = col_to + 1
    chunk = max(1, MAX_READ_CELLS // max(1, width))
    specs: list[dict[str, Any]] = []
    start = 0
    while start <= row_to:
        end = min(row_to, start + chunk - 1)
        specs.append({
            "file_id": file_id, "worksheet_id": int(worksheet_id),
            "row_from": start, "row_to": end, "col_from": 0, "col_to": col_to,
            "with_format": with_format,
        })
        start = end + 1
    return specs


def _prefetch_sheets(cli: KdocsCli,
                     items: Sequence[tuple[str, Sequence[CloudOrder], Mapping[str, str]]]
                     ) -> dict[str, _SheetPrefetch]:
    """阶段一：批量读全部表的子表信息 + 整表内容（只读，不写任何东西）。

    为什么值得这么拆：App 里每次云端往返都要新起一个 ``proot + kdocs-cli`` 进程
    （约 1.5~2 秒）。7 张表的「查子表信息 + 读整表」原本是 14 次往返，拆成两个
    批量后只要 2 次进程，省下的全是固定开销（2026-12 上传提速）。

    任何一张表读失败都**不牵连**其它表：读不到的表在逐表阶段照原逻辑给出
    「云端文件不可读/已拒绝写入」的警告或阻断。
    """
    file_ids: list[str] = []
    for _sheet, _orders, conf in items:
        fid = str(conf.get("file_id") or "").strip()
        if fid and fid not in file_ids:
            file_ids.append(fid)
    prefetch: dict[str, _SheetPrefetch] = {fid: _SheetPrefetch() for fid in file_ids}
    if not file_ids:
        return prefetch

    many_info = getattr(cli, "sheets_info_many", None)
    infos_by_fid: dict[str, list[dict[str, Any]] | None] = {}
    if many_info is None:
        infos_by_fid = {fid: cli.sheets_info(fid) for fid in file_ids}
    else:
        try:
            infos_by_fid = dict(many_info(file_ids))
        except WpsCloudError:
            # 批量读失败不阻断：逐条读一次（读操作幂等，失败会在逐表阶段如实报出）。
            infos_by_fid = {fid: cli.sheets_info(fid) for fid in file_ids}

    specs: list[dict[str, Any]] = []
    spec_owner: list[tuple[str, int, int]] = []      # (file_id, worksheet_id, 块数)
    for fid in file_ids:
        infos = infos_by_fid.get(fid) or []
        prefetch[fid].infos = infos
        if not infos:
            prefetch[fid].grid_ready = True          # 读不了：逐表阶段给「不可读」警告
            prefetch[fid].grid = {}
            continue
        row_to, col_to, unreadable = scan_region(infos[0])
        prefetch[fid].row_to, prefetch[fid].col_to = row_to, col_to
        if unreadable:
            # 读不全必须拒写：这里不读内容，逐表阶段按原逻辑给出阻断原因。
            prefetch[fid].grid_ready = True
            prefetch[fid].grid = {}
            continue
        worksheet_id = int(infos[0].get("sheetId") or 1)
        chunk_specs = _grid_read_specs(fid, worksheet_id, row_to, col_to)
        spec_owner.append((fid, worksheet_id, len(chunk_specs)))
        specs.extend(chunk_specs)

    if specs:
        many_grids = getattr(cli, "read_grids_many", None)
        if many_grids is not None and cli_batch_enabled(cli):
            try:
                grids = list(many_grids(specs))
            except WpsCloudError:
                grids = None
        else:
            grids = None
        if grids is None:
            # 没有批量能力（测试替身/旧运行时）：整表读取退回原来的一次性读取。
            for fid, worksheet_id, _count in spec_owner:
                row_to, col_to = prefetch[fid].row_to, prefetch[fid].col_to
                prefetch[fid].grid = read_grid_chunked(
                    cli, fid, worksheet_id, 0, row_to, 0, col_to)
                prefetch[fid].grid_ready = True
            return prefetch
        cursor = 0
        for fid, _worksheet_id, count in spec_owner:
            merged: dict[tuple[int, int], Any] = {}
            for part in grids[cursor:cursor + count]:
                merged.update(part or {})
            cursor += count
            prefetch[fid].grid = merged
            prefetch[fid].grid_ready = True
    return prefetch


def _apply_format_from_grid(plan: SheetPlan, fmt_grid: Mapping[Any, Any],
                            name_col: int, remark_col: int) -> None:
    """从带格式的网格里学出「参考行 + 逐列底色」，写入 plan。

    只有真的新增行才读格式；底色取出现次数最多的那一档（排单表底色不统一：
    实测东湖中餐 73 行白底、24 行绿底），样板取多数派里最靠近表尾的一行。
    """
    name_cells: dict[int, dict[str, str]] = {}
    for (row, col), payload in (fmt_grid or {}).items():
        if not isinstance(payload, dict):
            continue
        if col == name_col - 1 and str(payload.get("text", "")).strip():
            name_cells[row + 1] = payload
    candidates = sorted(name_cells)
    plan.format_rows = list(reversed(candidates))
    if not candidates:
        return
    from collections import Counter
    counts = Counter(str(name_cells[row].get("fill") or "") for row in candidates)
    dominant = counts.most_common(1)[0][0] if counts else ""
    preferred = [row for row in candidates
                 if str(name_cells[row].get("fill") or "") == dominant]
    if preferred:
        plan.format_rows = list(reversed(preferred))
    sample = plan.format_rows[0]
    fills: dict[int, str] = {}
    for (row, col), payload in (fmt_grid or {}).items():
        if row + 1 == sample and isinstance(payload, dict) and payload.get("fill"):
            fills[col + 1] = str(payload["fill"])
    plan.format_fills = fills


def _read_deferred_formats(cli: KdocsCli, plans: Sequence[SheetPlan]) -> None:
    """阶段三：把「延后读参考格式」的表合并成一批读回来（多表一条进程）。"""
    pending = [plan for plan in plans if plan.needs_format]
    if not pending:
        return
    specs: list[dict[str, Any]] = []
    owners: list[tuple[SheetPlan, int]] = []
    for plan in pending:
        row_to, remark_col = plan.format_span
        name_col = plan.columns.get("name") or 1
        worksheet_id = int(plan.worksheet_id or 1)
        chunk_specs = _grid_read_specs(
            plan.file_id, worksheet_id, FIRST_DATA_ROW - 1, row_to,
            with_format=True)
        # 只取「姓名列 ~ 备注列」这一段：宽表整行读的负载大得多。
        for spec in chunk_specs:
            spec["col_from"] = name_col - 1
            spec["col_to"] = remark_col - 1
        owners.append((plan, len(chunk_specs)))
        specs.extend(chunk_specs)
    many_grids = getattr(cli, "read_grids_many", None)
    grids: list[dict[tuple[int, int], Any]] | None = None
    if many_grids is not None and cli_batch_enabled(cli):
        try:
            grids = list(many_grids(specs))
        except WpsCloudError:
            grids = None
    if grids is None:
        # 退回逐表读：与未做批量时的行为一致（读失败就跳过格式，不阻断写入）。
        for plan, _count in owners:
            row_to, remark_col = plan.format_span
            name_col = plan.columns.get("name") or 1
            try:
                fmt_grid = read_grid_chunked(
                    cli, plan.file_id, int(plan.worksheet_id or 1),
                    FIRST_DATA_ROW - 1, row_to, name_col - 1, remark_col - 1,
                    with_format=True)
            except WpsCloudError:
                fmt_grid = {}
            _apply_format_from_grid(plan, fmt_grid, name_col, remark_col)
            plan.needs_format = False
        return
    cursor = 0
    for plan, count in owners:
        merged: dict[tuple[int, int], Any] = {}
        for part in grids[cursor:cursor + count]:
            merged.update(part or {})
        cursor += count
        name_col = plan.columns.get("name") or 1
        remark_col = plan.format_span[1]
        _apply_format_from_grid(plan, merged, name_col, remark_col)
        plan.needs_format = False


def _build_sheet_plan(cli: KdocsCli, *, sheet: str, orders: Sequence[CloudOrder],
                      conf: Mapping[str, str], target: _dt.date,
                      run_date: _dt.date | None,
                      order_map: Mapping[str, Sequence[str]],
                      sort_enabled: bool,
                      ledger: SyncLedger | None = None,
                      prefetch: _SheetPrefetch | None = None,
                      fill_missing_date: bool = False) -> SheetPlan:
    """为**单个**子表生成写入计划（只读云端，不写任何东西）。

    本函数是把 ``build_plan`` 的循环体**原样搬出来**的，除下列两点外没有任何改动：

    * 原先靠闭包读取的 ``sheet``/``orders``/``conf``/``target``/``run_date``/
      ``order_map``/``sort_enabled`` 改为显式入参；
    * 原先 ``plans.append(plan)`` 之后 ``continue``（末尾那处是落到循环底部），
      现在统一 ``return plan``。

    只读写自己的局部变量与入参，不碰任何共享可变状态，因此不同子表之间完全独立，
    可以安全地在工作线程里并发执行（``ledger`` 只用只读访问器，见 ``SyncLedger``）。
    """
    plan = SheetPlan(sheet=sheet, file_id=conf["file_id"],
                     drive_id=conf.get("drive_id", ""),
                     target_date=target,
                     weekday_number=weekday_number(run_date or target))
    plan.ledger_digest = None
    if ledger is not None and getattr(ledger, "path", None):
        plan.ledger_digest = (getattr(ledger, "_loaded_digest", None)
                              or LEDGER_SNAPSHOT_ABSENT)
    # 批次日期核对放在**任何云端调用之前**：被拒绝的子表一个请求都不发（省额度）。
    block_reason, batch_warning = _batch_date_check(orders, target)
    if batch_warning:
        plan.warnings.append(batch_warning)
    if block_reason:
        plan.blocked_reason = block_reason
        return plan
    if ledger is not None:
        previous = ledger.batch_summary(target.isoformat(), plan.file_id)
        if previous:
            plan.previous_batch = (f"{previous['people']} 人"
                                   f"（{previous['synced_at'] or '时间未知'}）")
    if prefetch is not None and prefetch.infos is not None:
        # 批量预取阶段已经查过子表信息：这里直接用，不再单独起一个进程。
        infos = prefetch.infos
    else:
        infos = cli.sheets_info(plan.file_id)
    if not infos:
        plan.warnings.append("云端文件不可读或不是在线表格")
        return plan
    worksheet_id = int(infos[0].get("sheetId") or 1)
    plan.worksheet_id = worksheet_id
    # 读取范围按**整张表**要读全：单次请求的 45000 格预算会静默截断宽表（只读到
    # 前 225 行之类的），拿截断快照建人员索引会把范围外的老客户当成新客户重复
    # 插行。读不全（used range 超上限）时整张表拒绝写入，绝不按残缺快照写。
    row_to, col_to, unreadable = scan_region(infos[0])
    if unreadable:
        plan.blocked_reason = (unreadable + " 为避免把已有客户重复插成新行，已拒绝写入本表；"
                               "请先清理云端表尾的残留格式/内容，再重新预览。")
        return plan
    if prefetch is not None and prefetch.grid_ready:
        # 内容已在批量预取阶段读好（同一批进程里读的）；这里纯内存使用。
        grid = prefetch.grid or {}
    else:
        grid = read_grid_chunked(cli, plan.file_id, worksheet_id, 0, row_to, 0, col_to)
    plan.append_row = max(plan.append_row, 0)

    header = {col: text for (row, col), text in grid.items() if row == HEADER_ROW - 1}

    def col_or(names: Sequence[str], fallback: int) -> int:
        # 注意：_find_column 返回 1-based 列号，A 列 = 1；
        # 不能用 `or` 兜底（1 为真但 0 才是假，容易把 A 列误判）。
        value = _find_column(header, names)
        return fallback if value is None else value

    plan.columns = {
        "name": col_or(HEADER_NAME, 1),
        "address": col_or(HEADER_ADDRESS, 2),
        "phone": col_or(HEADER_PHONE, 3),
        "type": col_or(HEADER_TYPE, 0),
        "kind": col_or(HEADER_KIND, 0),
        "total": col_or(HEADER_TOTAL, 0),
        "served": col_or(HEADER_SERVED, 0),
        "left": col_or(HEADER_LEFT, 0),
        "remark": col_or(HEADER_REMARK, 0),
    }
    # 日期列区间：电话右侧 ~ 第一个结构列左侧。
    # 区间外（备注右侧）的日期样式格子是协作者的标记：**不参与统计，也不再单独
    # 报成风险**（2026-09-26 用户确认它不是风险）。这里仍然算一次，只因为
    # 「云端表里没有当天列」时必须能提示「那些格子是协作者的标记列」。
    date_lo, date_hi = date_region(plan.columns)
    stray_dates = [(int(col) + 1, str(text)) for col, text in header.items()
                   if int(col) + 1 > date_hi and parse_date_header(text)]
    found = find_target_column(header, target, col_from=date_lo, col_to=date_hi)
    plan.date_cols = [column for column, _text in date_headers(header, date_lo, date_hi)]
    if not found:
        note = ("（注意：备注右侧那些『9.14 周一』样式的格子是协作者的标记列，"
                "不会当成日期列）" if stray_dates else "")
        has_local_meals = any(int(getattr(order, "meals", 0) or 0) > 0
                              for order in orders)
        if not fill_missing_date or not has_local_meals:
            plan.warnings.append(
                f"云端表里没有 {target.month}.{target.day} 这一列，"
                f"请确认协作者是否已加好当天的列{note}")
            return plan
        plan.target_missing = True
        plan.warnings.append(
            f"云端表里没有 {target.month}.{target.day} 这一列：本次仍补齐/新增姓名、"
            f"地址、电话、类型、餐种、总餐次等资料与公式，但不写日期 1、也不新建"
            f"日期列；如需当天送餐，请协作者先在云端补上当天日期列并标 1{note}")
        if not plan.date_cols:
            plan.warnings.append(
                "日期区间里没有其它日期列：本次不生成已出餐/剩余餐公式")
    else:
        plan.target_col, plan.target_header = found[0] + 1, found[1]
        if not plan.date_cols:
            plan.warnings.append("日期区间里一个日期列都没读到，已拒绝写入")
            return plan

    # 结构性校验：表头必须能读出姓名、电话、类型、餐种、总餐次。
    # 缺任何一项通常意味着表头被人改乱了（例如某列表头被覆盖成了日期），
    # 此时宁可拒绝写入，也不要往一张看不懂的表里写数字。
    # 已核对 2026-09 的 6 张正式表，这些表头都存在。
    header_texts = {str(v).strip() for v in header.values()}
    missing_header = [name for name, keys in (
        ("姓名", HEADER_NAME), ("电话", HEADER_PHONE),
        ("类型", HEADER_TYPE), ("餐种", HEADER_KIND),
        ("总餐次", HEADER_TOTAL))
        if not (header_texts & set(keys))]
    if missing_header:
        plan.warnings.append(
            f"云端表头异常，缺少 {'、'.join(missing_header)} 列，已拒绝写入"
            f"（请人工核对云端表结构）")
        return plan

    # 客户索引 + 追加行。
    # 一个人可能有**多行**（多买的那几餐各自一行）：按表内从上到下的顺序记下来，
    # 本地第 i 行就写在他的第 i 行上（见 _group_rows_per_person）。
    people: dict[tuple[str, str], list[int]] = {}
    last_used = FIRST_DATA_ROW - 1
    for (row, col), text in grid.items():
        if row < FIRST_DATA_ROW - 1 or col != plan.columns["name"] - 1:
            continue
        last_used = max(last_used, row + 1)
        phone = grid.get((row, plan.columns["phone"] - 1), "")
        key = person_key(text, phone)
        if key[0]:
            people.setdefault(key, []).append(row + 1)
    for rows in people.values():
        rows.sort()
    plan.append_row = last_used + 1

    # 数据行（有姓名的行）与逐行地址 —— 排序要用。
    # 只认「有姓名」的行：表尾若有合计/说明之类的非人员行，不参与排序。
    addr_col = plan.columns.get("address") or 0
    data_rows: list[int] = []                       # 1-based，升序
    address_of: dict[int, str] = {}                 # 行号 -> 地址原文
    for (row, col), text in grid.items():
        if row < FIRST_DATA_ROW - 1 or col != plan.columns["name"] - 1:
            continue
        if not str(text).strip():
            continue
        data_rows.append(row + 1)
    data_rows = sorted(set(data_rows))
    if addr_col:
        for row in data_rows:
            address_of[row] = str(grid.get((row - 1, addr_col - 1), "") or "").strip()
    # 恢复核对基线：只记“这一批云端有哪些人、在第几行”，用于证明“完全没执行”。
    phone_col = plan.columns.get("phone") or 0
    plan.baseline_name_rows = tuple(
        (row,
         str(grid.get((row - 1, plan.columns["name"] - 1), "") or "").strip(),
         person_key("", grid.get((row - 1, phone_col - 1), "") if phone_col else "")[1])
        for row in data_rows
    )

    # 通讯记号列：优先认协作者正在用的 1~7 数字格，找不到用备注+3 兜底。
    if plan.columns.get("remark"):
        plan.marker_col = find_marker_column(header, plan.columns["remark"])

    # 学格式的成本要留到确定的时机再花：只有**本次要新增行**才有东西要涂格式，
    # 没有新客户时这一趟“带格式读整表”纯属浪费一次云端往返（+宽表的格式负载），
    # 见下方 ``if new_count:`` 处的说明（2026-11-30 提速）。

    total_col = plan.columns["total"]
    type_col = plan.columns.get("type") or 0
    kind_col = plan.columns.get("kind") or 0
    served_col = plan.columns.get("served") or 0
    left_col = plan.columns.get("left") or 0
    date_key = target.isoformat()
    existing_changes: list[Change] = []
    # 需要**新建**的云端行：(本地行, 槽位, 人键, 该人是否完全不在云端)
    new_rows: list[tuple[CloudOrder, int, tuple[str, str], bool]] = []
    groups, group_warnings = _group_rows_per_person(orders)
    plan.warnings.extend(group_warnings)
    for group in groups:
        first_order = group[0]
        key = person_key(first_order.name, first_order.phone)
        if not key[0]:
            continue
        cloud_rows = people.get(key, [])
        is_new_person = not cloud_rows
        prev_slots = (ledger.synced_slots(date_key, plan.file_id, *key)
                      if ledger is not None else None)
        prev_orders = (ledger.synced_orders(date_key, plan.file_id, *key)
                       if ledger is not None else None)
        prev_positions = (ledger.synced_positions(date_key, plan.file_id, *key)
                          if ledger is not None else None)
        if (prev_slots is not None and len(prev_slots) >= 2
                and _has_order_identity(prev_orders)
                and not any(prev_positions or ())):
            # 升级窗口（只有这一半）：账本记着订单身份，却没记"槽位在云端这个人的
            # 第几行" —— 槽位配对看起来是核对过的，实际只能按数组位置硬套。补单
            # 新行插到既有行上方（关闭排序）、或地址排序把同一人跨地址组重排后，
            # 数组位置已经不等于槽位序，这一批可能把增量写到别人的行上。
            plan.warnings.append(
                f"{first_order.name}（{first_order.phone}）：账本里还没有记下每个槽位"
                f"在云端的第几行（旧版账本），本次只能按行号顺序配对；如果本地行序"
                f"或云端行序被补单/排序改过，请核对云端这个人的每一行后再传"
                f"（本批写入后会把物理位置补记进账本）")
        if is_new_person and any(name == first_order.name for name, _phone in people):
            plan.warnings.append(
                f"{first_order.name}：云端已有同名的人（电话不同），本次会新增 "
                f"{len(group)} 行，请核对是不是同一个人（重复行会让总餐次被加两次）")
        # 槽位 = 本地第 i 行 ↔ 账本第 i 槽 ↔ 云端这个人的某一物理行（具体哪一行
        # 由账本记的槽位位置给出，见 SyncLedger.synced_positions）。账本记了订单号
        # 时先按身份把本地行放回**槽位下标**（补单会让本地行序变化，D02）；
        # 本地暂时缺行的槽位是 None，主循环必须跳过它（D03）。没有订单号（旧账本）
        # 或本地「订单」列为空时只能沿用位置配对。
        slot_orders = _slots_by_identity(group, prev_orders)
        identity = _has_order_identity(prev_orders)
        if prev_slots is not None and (not identity or any(
                not str(order.order_no or "").strip() for order in group)):
            why = "账本里还没有订单号" if not identity else "本地「订单」列有空白"
            unverifiable = (_identityless_pairing_double_counts(group, prev_slots)
                            if not identity
                            else _anonymous_pairing_double_counts(slot_orders,
                                                                  prev_slots))
            if unverifiable:
                # 配对不可核对时按行号硬套会把一笔已经同步过的旧订单再加一遍：
                # 升级窗口（账本还没记订单号），以及账本记着身份、本地「订单」列
                # 却空着，都是这个形状。宁可失败关闭：这个人的云端行一个都不动，
                # 把问题亮在预览/日志里，让用户核对，也不重复入账。
                if identity:
                    anonymous_rows = "、".join(
                        str(row) for order in group
                        if not str(order.order_no or "").strip()
                        for row in (order.rows or ((order.row,) if order.row else ()))) or "?"
                    plan.warnings.append(
                        f"{first_order.name}（{first_order.phone}）：本地有 "
                        f"{len(group)} 行，账本里记着订单号，但本地「订单」列有空白"
                        f"（第 {anonymous_rows} 行），无法核对哪一行对应哪一笔订单："
                        f"本次不写这个人的云端行（按行号硬套会把旧订单再全额加一遍）。"
                        f"请把本地「订单」列补齐（重新执行「订单处理」）后再传")
                else:
                    plan.warnings.append(
                        f"{first_order.name}（{first_order.phone}）：本地有 "
                        f"{len(group)} 行，账本里只有 {len(prev_slots)} 个已同步槽位，"
                        f"且{why}，无法核对新增行对应哪一笔订单：本次不写这个人的"
                        f"云端行（按行号硬套会把旧订单再全额加一遍）。请先人工核对"
                        f"云端这个人的行与餐次，再重传")
                continue
            suspect = (not identity and prev_slots is not None
                       and len(group) < len(prev_slots))
            plan.warnings.append(
                f"{first_order.name}（{first_order.phone}）：本批槽位无法按订单身份核对"
                f"（{why}），"
                + ("本次仍按行号顺序配对；" if not identity
                   else "没有订单号的行只能按剩下的空位顺序配对；")
                + ("本地比账本槽位少，行号配对只对「缺的是最后几行」成立 —— "
                   "如果缺的是中间的行，请先核对再传；" if suspect else "")
                + "写入云端时会把订单号补记进账本，供下一批核对")
        for slot, order in enumerate(slot_orders, start=1):
            if order is None:
                # 本地暂时没有这一槽位的行（账本在这一槽记着订单身份）：云端这一行
                # 与账本锚点都原样保留。绝不能把后面的本地行前移到这个位置 —— 那会
                # 拿别的订单的锚点做减法，云端永久多入账（D03）。
                prev_order = (str((prev_orders or [])[slot - 1] or "").strip()
                              if slot - 1 < len(prev_orders or ()) else "")
                if prev_order:
                    plan.warnings.append(
                        f"{first_order.name}（{first_order.phone}）：本地暂时没有订单"
                        f"「{prev_order}」（账本第 {slot} 个槽位）的那一行，本次不动云端"
                        f"这一行、也不动账本锚点 —— 本地行回来后按订单身份核对，"
                        f"不会重复加餐")
                continue
            local_rows = tuple(order.rows) or ((order.row,) if order.row else ())
            local_note = "、".join(str(row) for row in local_rows) or "?"
            if order.meals <= 0:
                # 本地「餐次」为空/0：既不能加餐，也不能写日期格 1（那会白送一餐）。
                plan.warnings.append(
                    f"{order.name}（{order.phone}）：本地第 {local_note} 行的「餐次」是空的"
                    f"（按 0 计），已跳过这一行：不写日期格、不动总餐次")
                continue
            # 账本按**槽位**记"本批已同步的本地餐次"：本地第 i 行对应账本第 i 个槽位。
            prev = (prev_slots[slot - 1]
                    if prev_slots is not None and slot - 1 < len(prev_slots) else None)
            added = order.meals - prev if prev is not None else order.meals
            if added < 0:
                plan.warnings.append(
                    f"{order.name}（第 {slot} 行）：本地 {order.meals} 餐少于账本里本批"
                    f"已同步的 {prev} 餐（可能退单），本次不动云端总餐次，请人工核对")
                added = 0
            # 槽位→物理行：账本记了"这一槽位在云端这个人的第几行"就按它取。槽位序
            # 是身份序（历史写入序），云端物理行序会被补单插入与地址排序改掉 ——
            # 补单新行插到既有行上方、或排序把同一人跨地址组重排后，数组位置
            # ``cloud_rows[slot-1]`` 已经落在**别人的订单**那一行上：增量会写到
            # 那一行（人级合计仍对，执行仍报成功，但两行的值与订单对不上）。
            # 只有旧账本（没记过位置）与本批新槽位才退回按数组位置配对。
            position = (prev_positions[slot - 1]
                        if prev_positions is not None and slot <= len(prev_positions)
                        else 0)
            if position > 0:
                # 账本记过位置：取这一槽位自己的那一行（超出 = 这一行被删了）
                row = cloud_rows[position - 1] if position <= len(cloud_rows) else 0
            else:
                # 旧账本 / 本批新槽位：只能沿用按数组位置配对
                row = cloud_rows[slot - 1] if slot <= len(cloud_rows) else 0
            if row:
                # 云端已有这一行：总餐次 = 现值 + 本次增量（累加，不是绝对值）
                before = _as_int(grid.get((row - 1, total_col - 1))) if total_col else 0
                if plan.target_missing:
                    already = False
                    occupied = ""
                else:
                    raw_mark = str(grid.get((row - 1, plan.target_col - 1), "") or "").strip()
                    already = raw_mark == CELL_MARK
                    # 协作者写的其它值（例如 0 = 当天不送）是他的明确决定，只读不写。
                    occupied = "" if (already or not raw_mark) else raw_mark
                want = before + added
                change = Change(kind="existing", name=order.name, phone=order.phone,
                                row=row, delta=want - before, target_col=plan.target_col,
                                total_before=before, total_after=want, target_ok=already,
                                address=str(order.address or "").strip(),
                                meal_type=order.meal_type, meal_kind=order.meal_kind,
                                local_meals=order.meals, ledger_prev=prev,
                                target_occupied=occupied, local_rows=local_rows,
                                slot=slot, pre_row=row, cloud_row=row,
                                cloud_before_rows=tuple(cloud_rows),
                                order_no=str(order.order_no or "").strip(),
                                address_in_sheet=str(address_of.get(row, "") or "").strip(),
                                target_missing=plan.target_missing)
                # 半成品行自愈：上次中断可能留下缺「类型/餐种/公式」的行，本次补齐。
                change.fill_type = bool(
                    type_col and order.meal_type
                    and not str(grid.get((row - 1, type_col - 1), "")).strip())
                change.fill_kind = bool(
                    kind_col and order.meal_kind
                    and not str(grid.get((row - 1, kind_col - 1), "")).strip())
                change.fill_formula = bool(
                    served_col and left_col and plan.date_cols
                    and not str(grid.get((row - 1, served_col - 1), "")).strip()
                    and not str(grid.get((row - 1, left_col - 1), "")).strip())
                if occupied:
                    plan.warnings.append(
                        f"{order.name}：{plan.target_header or '目标日期'}那格协作者已经写了"
                        f"「{occupied}」（表示当天不送），本次不改这一格；总餐次仍按付款累加。"
                        f"若这天确实要送，请先在云端把那格改回 1")
                existing_changes.append(change)
                continue
            # 云端这个人还没有这一"行"（新客户，或本地又多下了一单）→ 新建一行
            if prev is not None:
                plan.warnings.append(
                    f"{order.name}（第 {slot} 行）：账本说这一行本批已同步 {prev} 餐，"
                    f"但云端没有这一行（可能被协作者删了），本次按本地 {order.meals} 餐重建")
            new_rows.append((order, slot, key, is_new_person))

    # ---- 新增客户：统一插到第 3 行与第 4 行之间，再按列B 顺序重排整张表 ----
    order_list = [str(item).strip() for item in (order_map.get(sheet) or [])]
    written: list[tuple[CloudOrder, str, int, tuple[str, str]]] = [
        (order, canonical_address(order.address, order_list), slot, key)
        for order, slot, key, _is_new in new_rows]

    ranks, tail_rank = build_address_ranks(
        order_list, [*address_of.values(), *(addr for _o, addr, _s, _k in written)])
    unknown = sorted({addr for addr in
                      [*address_of.values(), *(a for _o, a, _s, _k in written)]
                      if _address_key(addr) and _address_key(addr) not in ranks})
    # 清单外地址按设计排到表尾：**不再逐条报成风险**（2026-09-26 用户确认它不是
    # 风险——每一行实际落到第几行在 changes 里已经能看到）。这里保留前 5 个作为
    # 结构化数据（payload 的 sort.unknown_addresses），只供排查用。
    plan.unknown_addresses = unknown[:5]

    new_count = len(written)

    # 学格式：只有本次**真的要新增行**时才读（没有新行就没人要涂色）。
    # 这类排单表的底色不统一（实测东湖中餐 73 行白底、24 行绿底）：一次批量读
    # "姓名列"（带格式）统计多数派底色，再取多数派里最靠近表尾的一行当样板，
    # 把逐列底色缓存到 plan.format_fills。没有新行时跳过，省一次云端往返
    # （宽表的格式负载比纯文本大得多；2026-11-30 上传提速）。
    if new_count:
        name_col = plan.columns.get("name") or 1
        remark_col = plan.columns.get("remark") or name_col
        if prefetch is not None:
            # 批量预取模式：连「读参考格式」也推迟到 build_plan 后处理阶段，
            # 让多张表的格式读取合并成一条进程（2026-12 上传提速）。
            plan.needs_format = True
            plan.format_span = (row_to, remark_col)
        else:
            # 学格式：只有本次**真的要新增行**时才读（没有新行就没人要涂色）。
            # 这类排单表的底色不统一（实测东湖中餐 73 行白底、24 行绿底）：
            # 一次批量读"姓名列"（带格式）统计多数派底色，再取多数派里最靠近
            # 表尾的一行当样板，把逐列底色缓存到 plan.format_fills。
            try:
                fmt_grid = read_grid_chunked(
                    cli, plan.file_id, worksheet_id,
                    FIRST_DATA_ROW - 1, row_to, name_col - 1, remark_col - 1,
                    with_format=True)
            except WpsCloudError:
                fmt_grid = {}
            _apply_format_from_grid(plan, fmt_grid, name_col, remark_col)

    # 有老数据时插到第 4 行之前（第 3 行是第一行数据，不动它）；
    # 空表直接写第 3 行起，不留空行。
    first_insert_row = (FIRST_DATA_ROW + 1) if data_rows else FIRST_DATA_ROW
    plan.insert_blocks = []
    if new_count:
        plan.insert_blocks.append(InsertBlock(
            position=first_insert_row, count=new_count, first_row=first_insert_row,
            address="", append_only=not data_rows))

    # 排序辅助列：放在该表所有内容列右侧，排序范围才能覆盖全部列（否则会错位）。
    # 表里本来没有数据行时无需排序（没什么可排的）。
    sort_on = bool(sort_enabled and new_count and data_rows)
    helper_col = 0
    if sort_on:
        # 宽度必须以**接口报的 used range** 为准，不能只看读到的内容：内容右侧的
        # 边框/底色即使没有文字也属于“表格内容”，辅助列插在那里会把它们推走。
        reported_last = max(1, int(infos[0].get("colTo") or 0) + 1)
        real_last_col = max(effective_last_col(reported_last),
                            content_last_col(grid, col_to + 1))
        helper_col = sort_key_column(
            sheet_col_to=real_last_col,
            extra_cols=[plan.marker_col, plan.columns.get("remark") or 0])
        if helper_col > MAX_SORT_COL:
            # used range 报得离谱（整列污染）或表真的过宽：宁可不排序，也不排错位。
            plan.warnings.append(
                f"表格宽度异常（接口报最后使用列 {reported_last}，辅助列 {helper_col}），"
                "本次跳过排序：新客户会留在表格最上面")
            sort_on = False
    elif new_count and not sort_enabled:
        plan.warnings.append(
            "已按设置关闭排序：新客户留在表格最上面，不会按地址归位")
    elif new_count and not data_rows:
        plan.warnings.append("表里还没有数据行，本次只写入新客户，无需排序")

    # 预测排序结果（稳定排序：等键保持源顺序，与云端 range-sort 的承诺一致）。
    # 排序前的物理顺序 = 新行（第 4 行起）+ 已有行（原有先后）。
    # 注意：插到"第 4 行之前"时**第 3 行不动**，第 4 行及以下才整体下移。
    def pre_insert_row(row: int) -> int:
        return row if row < first_insert_row else row + new_count

    entries: list[tuple[int, int]] = []
    if sort_on:
        for idx, (_order, addr, _slot, _key) in enumerate(written):
            rank = ranks.get(_address_key(addr), tail_rank)
            entries.append((sort_key_value(rank, SORT_FLAG_NEW), first_insert_row + idx))
        # 表中间的空行（没有姓名的行，通常是分组之间的空行）：跟着**上一行**的
        # 地址组走、排在那组最后 —— 否则空行会被排序甩到整张表的末尾。
        name_rows = set(data_rows)
        scan_last = data_rows[-1] if data_rows else FIRST_DATA_ROW - 1
        first_rank = (ranks.get(_address_key(address_of.get(data_rows[0], "")), tail_rank)
                      if data_rows else tail_rank)
        carried = first_rank
        for row in range(FIRST_DATA_ROW, scan_last + 1):
            if row in name_rows:
                carried = ranks.get(_address_key(address_of.get(row, "")), tail_rank)
            flag = SORT_FLAG_EXISTING if row in name_rows else SORT_FLAG_BLANK
            entries.append((sort_key_value(carried, flag), pre_insert_row(row)))
        ordered = sorted(entries, key=lambda item: item[0])
        plan.row_keys = {pre_row: key for key, pre_row in entries}
        final_row_of: dict[int, int] = {
            pre_row: FIRST_DATA_ROW + idx for idx, (_key, pre_row) in enumerate(ordered)}
        plan.last_data_row = FIRST_DATA_ROW + len(ordered) - 1
        plan.sort_key_col = helper_col
        plan.sort_range = (f"A{FIRST_DATA_ROW}:"
                           f"{column_name(helper_col)}{plan.last_data_row}")
    else:
        # 不排序：新行留在第 4 行起，第 4 行及以下的已有行整体下移 new_count 行。
        final_row_of = {pre_insert_row(row): pre_insert_row(row) for row in data_rows}
        for idx in range(new_count):
            final_row_of[first_insert_row + idx] = first_insert_row + idx
        plan.last_data_row = FIRST_DATA_ROW + len(data_rows) + new_count - 1

    # 预测行号按 (人, 槽位) 记：一个人多行时第 i 行 = 他的第 i 个槽位。
    final_rows_by_key: dict[tuple[str, str], dict[int, int]] = {}
    for change in existing_changes:
        old_pre_row = change.pre_row or change.row
        change.pre_row = pre_insert_row(old_pre_row)
        change.row = final_row_of.get(change.pre_row, change.row)
        final_rows_by_key.setdefault(
            person_key(change.name, change.phone), {})[change.slot] = change.row

    for idx, (order, addr, slot, key) in enumerate(written):
        pre_row = first_insert_row + idx
        row = final_row_of.get(pre_row, pre_row)
        if sort_on:
            where = f"排到第 {row} 行（地址「{addr}」）"
        elif new_count:
            where = f"插到第 {row} 行（本次未排序）"
        else:
            where = f"追加到第 {row} 行"
        change = Change(kind="new", name=order.name, phone=order.phone,
                        row=row, delta=order.meals,
                        target_col=plan.target_col,
                        insert_row=pre_row,
                        total_before=0, total_after=order.meals,
                        target_ok=False,
                        address=addr, meal_type=order.meal_type,
                        meal_kind=order.meal_kind,
                        detail=where, fill_formula=True,
                        local_meals=order.meals,
                        ledger_prev=None,
                        local_rows=tuple(order.rows) or ((order.row,) if order.row else ()),
                        slot=slot, pre_row=pre_row,
                        order_no=str(order.order_no or "").strip(),
                        target_missing=plan.target_missing)
        plan.changes.append(change)
        final_rows_by_key.setdefault(key, {})[slot] = row
    plan.final_rows = {key: tuple(rows[i] for i in sorted(rows))
                       for key, rows in final_rows_by_key.items()}
    # 既有槽位在本批结束后的物理行号：槽位 i 现在对应这个人的第 i 行（既有行按
    # 行号升序），插入/排序后落到第几行可预测（同 ``final_row_of``）。写账本时
    # 只用来补"没有变更的槽位"；有变更的槽位以执行后的实际行号为准。
    for key, rows in people.items():
        plan.slot_rows[key] = {
            slot: final_row_of.get(pre_insert_row(row), row)
            for slot, row in enumerate(rows, start=1)}
    plan.changes = existing_changes + plan.changes
    if sort_on:
        plan.sort_enabled = True
    return plan

def build_plan(cli: KdocsCli, *, local_orders: Mapping[str, Sequence[CloudOrder]],
               tables: Mapping[str, Mapping[str, str]],
               target: _dt.date,
               ledger: SyncLedger | None,
               marker_enabled: bool = True,
               run_date: _dt.date | None = None,
               address_order: Mapping[str, Sequence[str]] | None = None,
               sort_enabled: bool = True,
               fill_missing_date_sheets: Iterable[str] | None = None,
               log: Callable[[str], Any] | None = None) -> list[SheetPlan]:
    """只读云端，生成写入计划（不写任何东西）。

    ``run_date``：运行日（通讯记号写的是**运行日**的周几，不是目标日期 ——
    实测目标表：周四晚跑记号 5、周五晚跑记号 6）。缺省退回目标日期。

    ``address_order``：``{子表名: [地址, ...]}``，列B 的规定顺序；空列表表示
    按地址自然升序。``sort_enabled``：新增客户时是否重排整张表。

    每个子表要 3 次云端往返，6 张子表串行最多 18 次。这里**按子表分批并发**，
    ``Executor.map`` 保证 ``plans`` 仍严格按 ``local_orders`` 的顺序产出。
    """
    order_map = address_order or {}
    fill_missing = {str(sheet) for sheet in (fill_missing_date_sheets or ())
                    if str(sheet or "").strip()}
    # 先滤掉配置里没有 file_id 的子表：这一步不产生任何云端调用，串行版本对它们
    # 也是一个请求都不发，因此挪到并发之前不改变任何可观测行为。
    items: list[tuple[str, Sequence[CloudOrder], Mapping[str, str]]] = []
    for sheet, orders in local_orders.items():
        conf = tables.get(sheet)
        if not conf or not conf.get("file_id"):
            continue
        items.append((sheet, orders, conf))

    # 阶段一/二：先把「查子表信息 + 读整表」合并成两条批量命令。
    # 只有真正支持批量执行（APK 原生层）时才走预取；老 APK / 测试替身 / Termux
    # 仍然按子表并发逐表读（原行为，往返可以重叠，绝不能退化成串行）。
    # 被批次日期核对挡下的表一个请求都不发，因此不参与预取。
    prefetch: dict[str, _SheetPrefetch] = {}
    batch_ready = cli_batch_enabled(cli)
    if len(items) > 1 and batch_ready:
        prefetchable = [item for item in items
                        if not _batch_date_check(item[1], target)[0]]
        if prefetchable:
            prefetch = _prefetch_sheets(cli, prefetchable)

    def _one(item: tuple[str, Sequence[CloudOrder], Mapping[str, str]]) -> SheetPlan:
        sheet, orders, conf = item
        file_id = str(conf.get("file_id") or "").strip()
        return _build_sheet_plan(cli, sheet=sheet, orders=orders, conf=conf,
                                 target=target, run_date=run_date,
                                 order_map=order_map, sort_enabled=sort_enabled,
                                 ledger=ledger,
                                 prefetch=prefetch.get(file_id) if prefetch else None,
                                 fill_missing_date=sheet in fill_missing)

    if len(items) <= 1:
        # 没有可重叠的往返，直接顺序执行，省掉线程池开销。
        return [_one(item) for item in items]

    # 分批提交而不是一次提交全部：``_build_sheet_plan`` 的云端异常会向上抛，
    # 一次提交全部会在出错时把已经发出去的调用全部作废（``cancel()`` 只能取消
    # 尚未开始的任务）；分批后最多只多耗 workers-1 次，贴近串行「出错即停」。
    workers = max(1, min(WPS_PLAN_WORKERS, len(items)))
    plans: list[SheetPlan] = []
    with ThreadPoolExecutor(max_workers=workers,
                            thread_name_prefix="wps-build-plan") as pool:
        for start in range(0, len(items), workers):
            batch = items[start:start + workers]
            plans.extend(pool.map(_one, batch))
    # 阶段三：把「要读参考格式」的表合并成一批读回来（逐表计算阶段不发云端请求）。
    _read_deferred_formats(cli, plans)
    return plans

def summarize_plan(plans: Iterable[SheetPlan]) -> dict[str, int]:
    """汇总计划：用于界面展示与日志。

    * ``to_update``：本次要更新的**老行**（总餐次变了，或要补类型/餐种/公式）
    * ``to_append``：本次要**新增的行**（新客户每人一行；同一天多下的单各占一行）
    * ``unchanged``：本次一个字都不用写的行
    * ``warned``：差额为负（本地比账本少，可能退单）的槽位数
    * ``skipped``：日期格被协作者写了别的值（例如 0 = 当天不送）而没动的行数
    * ``blocked``：整表被拒绝（批次日期不符）的子表数

    计数单位是**行**不是人：一天下两单的客户会有两行（两餐各一行）。

    """
    update = new = unchanged = warn = skipped = blocked = 0
    for plan in plans:
        if plan.blocked_reason:
            blocked += 1
        for change in plan.changes:
            if change.kind == "new":
                new += 1
            elif change.needs_write:
                update += 1
            else:
                unchanged += 1
            if change.target_blocked:
                skipped += 1
            if change.delta < 0:
                warn += 1
    return {"to_update": update, "to_append": new,
            "unchanged": unchanged, "warned": warn, "skipped": skipped,
            "blocked": blocked}

def _local_rows_text(change: Change) -> str:
    """预览里的本地出处，例如「本地第 19 行共 6 餐」。"""
    rows = "、".join(str(row) for row in change.local_rows) or "?"
    return f"本地第 {rows} 行共 {change.local_meals} 餐"

def _change_lines(change: Change) -> list[str]:
    """把一条变更渲染成 1~2 行预览文字（用户靠它决定"要不要真的上传"）。"""
    missing_note = ("（云端无目标日期列：只补齐资料，不写日期 1）"
                    if change.target_missing else "")
    if change.kind == "new":
        # 同一个人的第 2、3…行是"这天多加的餐"，写清第几行，用户核对方便。
        slot_note = f"第 {change.slot} 行：" if change.slot > 1 else ""
        date_part = "" if change.target_missing else f"、日期格 {CELL_MARK}"
        return [f"    + 新增 {change.name}（{change.phone}）{slot_note}"
                f"总餐次 {change.total_after}（{_local_rows_text(change)}）"
                f"{date_part} → {change.detail}{missing_note}"]
    if not change.needs_write:
        lines = [f"    ≈ {change.name}：本次不需要改动（总餐次 {change.total_after}）"
                 f"{missing_note}"]
    else:
        added = change.total_after - change.total_before
        if change.ledger_prev is None:
            why = f"本批首次同步 +{added}" if added else "总餐次已一致"
        elif added:
            why = f"本批本地 {change.ledger_prev}→{change.local_meals} 餐，+{added}"
        else:
            why = f"本批本地 {change.local_meals} 餐已同步过，+0"
        cell = ("" if (change.target_ok or change.target_blocked or change.target_missing)
                else f"，日期格 {CELL_MARK}")
        slot_note = f"第 {change.slot} 行 " if change.slot > 1 else ""
        lines = [f"    · {change.name}（{change.phone}）{slot_note}"
                 f"总餐次 {change.total_before}→{change.total_after}"
                 f"（{why}；{_local_rows_text(change)}）{cell}{missing_note}"]
    if change.target_blocked:
        lines.append(f"        ⛔ 日期格协作者已写「{change.target_occupied}」"
                     f"（当天不送），本次不改这一格；要送请先在云端改回 1")
    return lines

def format_plan(plans: Iterable[SheetPlan]) -> str:
    """把计划渲染成人类可读的多行文本（给预览用）。"""
    lines: list[str] = []
    for plan in plans:
        head = f"【{plan.sheet}】目标日期 {plan.target_date} "
        if plan.target_col:
            head += f"→ 第 {plan.target_col} 列（{plan.target_header}）"
        elif plan.target_missing:
            head += "（云端无目标日期列：仅补齐资料，不写日期 1）"
        lines.append(head)
        if plan.blocked_reason:
            lines.append("    ⛔ 本次未写入这张表（一个格子都没动）")
            lines.append(f"    {plan.blocked_reason}")
            for warning in plan.warnings:
                if warning != plan.blocked_reason:
                    lines.append(f"    ⚠ {warning}")
            continue
        if plan.previous_batch:
            lines.append(f"    本批已同步过 {plan.previous_batch}：重复上传只补差额")
        for warning in plan.warnings:
            lines.append(f"    ⚠ {warning}")
        new_count = sum(1 for c in plan.changes if c.kind == "new")
        if new_count:
            if plan.sort_enabled:
                lines.append(
                    f"    本次新增 {new_count} 行：先插到第 {FIRST_DATA_ROW + 1} 行起，"
                    f"再按地址顺序重排整张表"
                    f"（第 {FIRST_DATA_ROW}~{plan.last_data_row} 行）")
            else:
                lines.append(
                    f"    本次新增 {new_count} 行：插到第 {FIRST_DATA_ROW + 1} 行起"
                    f"（已关闭排序，新行会留在表格最上面）")
        for change in plan.changes:
            lines.extend(_change_lines(change))
        if not plan.changes:
            lines.append("    （无变更）")
    return "\n".join(lines)
