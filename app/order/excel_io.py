"""管理后台订单的 Excel 写入与地址归一化落表。"""

from __future__ import annotations

import datetime as _dt
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any, Callable

from app.core.models import MealInfo, OrderInfo
from app.order.delivery import normalize_delivery_point, normalize_donghu_delivery_point
from app.order.parsing import get_address_base_sheet_name, meal_type_label, order_sheet_name


WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

#: 周表第 1 行是三区块标题（中餐/晚餐/总餐），第 2 行才是表头，数据从第 3 行开始。
_WEEKDAY_HEADER_ROWS = 2

#: 周表数据区覆盖的列数（A~S：中餐 A~F／晚餐 G~L／总餐 N~S）。
_WEEKDAY_LAST_COL = 19


def _weekday_sheet_name(today: _dt.date | None = None) -> str:
    """本次要写入的周表名：表里记的是**次日**的周几（周日跑写「周一」）。"""
    return WEEKDAYS[((today or _dt.date.today()).weekday() + 1) % 7]


def clear_weekday_sheet(workbook: Any, *, today: _dt.date | None = None,
                        log: Callable[[str], Any] | None = None) -> list[str]:
    """清空本次要写的周表第 3 行起的数据，返回被清空的表名列表。

    周表（周一~周日）按「次日周几」汇总当天全部订单：中餐 A~F、晚餐 G~L、
    总餐 N~S。写入是**从第 3 行起追加**的，所以不清就会一周周往上堆
    （2026-11 用户反馈：周表数据一直堆积）。每次运行只清**本次真正要写的那一张**
    周表，第 1 行三区块标题、第 2 行表头保持不动；其它周表不碰（它们各自被写到
    的那一轮再清）。

    与 ``clear_campus_sub_sheets`` 一致：删除整行（而非仅置空单元格），否则
    ``max_row`` 不收缩、下次写入仍从旧尾部续写。数据区若有合并单元格则退化为
    逐格置空并提示（删行会破坏合并关系）。
    """
    if log is None:
        log = lambda _message: None  # noqa: E731
    day = _weekday_sheet_name(today)
    sheet = workbook[day] if day in workbook.sheetnames else None
    if sheet is None or sheet.max_row <= _WEEKDAY_HEADER_ROWS:
        return []
    data_rows = sum(
        1 for row in range(_WEEKDAY_HEADER_ROWS + 1, sheet.max_row + 1)
        if any(sheet.cell(row, col).value not in (None, "")
               for col in range(1, sheet.max_column + 1))
    )
    if not data_rows:
        return []
    if any(rng.min_row >= _WEEKDAY_HEADER_ROWS + 1 for rng in sheet.merged_cells.ranges):
        # 罕见：用户在周表数据区手加了合并，删行会破坏合并关系，退化为逐格置空。
        for row in range(_WEEKDAY_HEADER_ROWS + 1, sheet.max_row + 1):
            for col in range(1, max(sheet.max_column, _WEEKDAY_LAST_COL) + 1):
                cell = sheet.cell(row, col)
                if cell.value in (None, ""):
                    continue
                try:
                    cell.value = None
                except AttributeError:
                    continue  # 合并区从格只读，跳过以不断开合并关系。
        log(f"{day}：已清空旧数据（{data_rows} 行，含合并区仅置空）")
        return [day]
    sheet.delete_rows(_WEEKDAY_HEADER_ROWS + 1, sheet.max_row - _WEEKDAY_HEADER_ROWS)
    log(f"{day}：已清空旧数据（{data_rows} 行）")
    return [day]

HISTORICAL_SHEET_HEADERS = (
    "取单号", "姓名", "地址", "电话", *WEEKDAYS, "餐别", "经济/豪华", "总餐次",
)

PENDING_ADDRESS_HEADERS = (
    "取单号", "姓名", "地址", "电话", "餐别", "餐种", "餐次",
    "校区", "置信度", "原因", "候选点",
)

def _historical_sheet_name(target_date: _dt.date) -> str:
    return f"{target_date.year}年{target_date.month}月{target_date.day}日 {WEEKDAYS[target_date.weekday()]}"

def _write_historical_order(wb: Any, order: OrderInfo, meal: MealInfo, meal_type: str,
                            target_date: _dt.date) -> None:
    """Append an old order to its dedicated date sheet instead of today's plan."""
    sheet_name = _historical_sheet_name(target_date)
    sheet = wb[sheet_name] if sheet_name in wb.sheetnames else wb.create_sheet(sheet_name)
    if sheet.max_row == 1 and all(sheet.cell(1, index).value in (None, "")
                              for index in range(1, len(HISTORICAL_SHEET_HEADERS) + 1)):
        for index, title in enumerate(HISTORICAL_SHEET_HEADERS, 1):
            sheet.cell(1, index).value = title
    row = max(2, sheet.max_row + 1)
    while sheet.cell(row, 1).value not in (None, ""):
        row += 1
    weekday = WEEKDAYS[target_date.weekday()]
    values = [
        order.order_no, order.name, order.address, order.phone,
        *[1 if day == weekday else "" for day in WEEKDAYS],
        meal_type, meal.grade or "", meal.total_meals or "",
    ]
    for index, value in enumerate(values, 1):
        sheet.cell(row, index).value = value

def _write_order(wb: Any, order: OrderInfo, meal: MealInfo, meal_type: str,
                 target_date: _dt.date | None = None, today: _dt.date | None = None) -> None:
    """Write today's plan normally, or archive a selected historical date."""
    target_date = target_date or _dt.date.today()
    today = today or _dt.date.today()
    if target_date < today:
        _write_historical_order(wb, order, meal, meal_type, target_date)
        return
    base = order.address_base_sheet
    if not base:
        return
    weekday = _weekday_sheet_name(today)
    weekday_sheet = wb[weekday] if weekday in wb.sheetnames else wb.create_sheet(weekday)
    target_name = order_sheet_name(base, meal_type)
    target = wb[target_name] if target_name in wb.sheetnames else wb.create_sheet(target_name)
    columns = ("A", "B", "C", "D", "E", "F") if meal_type == "午餐" else ("G", "H", "I", "J", "K", "L")
    # 中餐/晚餐两栏各自从第 3 行起连续填充：只找本栏首列（A 或 G）的空行，
    # 不再以整表 max_row 定位——否则两栏互相把对方顶到下一行，形成对角错位。
    row = 3
    while weekday_sheet[f"{columns[0]}{row}"].value not in (None, ""):
        row += 1
    values = (order.order_no, order.name, order.address, order.phone, meal.grade or "", meal.total_meals or "")
    for col, value in zip(columns, values):
        weekday_sheet[f"{col}{row}"] = value
    # 总餐区（N~S）逐条汇总当天每一餐：与两栏一样从第 3 行起连续向下。
    total_columns = ("N", "O", "P", "Q", "R", "S")
    total_row = 3
    while weekday_sheet[f"{total_columns[0]}{total_row}"].value not in (None, ""):
        total_row += 1
    for col, value in zip(total_columns, values):
        weekday_sheet[f"{col}{total_row}"] = value
    row2 = max(3, target.max_row + 1)
    while target[f"A{row2}"].value not in (None, ""):
        row2 += 1
    # 「类型」列沿用表名后缀（中餐/晚餐），与工作簿里手工维护的行保持一致；
    # 例如写入「衣锦中餐」表时类型填「中餐」，而不是接口分类「午餐」。
    # 杭电两张表例外：类型列写「午餐/晚餐」（与协作者云端表已有行一致）。
    type_label = meal_type_label(base, meal_type)
    vals = [order.order_no, order.name, order.address, order.phone] + [1 if d == weekday else "" for d in WEEKDAYS] + [type_label, meal.grade or "", meal.total_meals or ""]
    for idx, value in enumerate(vals, 1):
        target.cell(row2, idx).value = value

def _write_unrouted_order(wb: Any, order: OrderInfo, meal: MealInfo, meal_type: str) -> None:
    """Write an order whose campus is unknown to a dedicated review sheet."""
    sheet = wb["待确认地址"] if "待确认地址" in wb.sheetnames else wb.create_sheet("待确认地址")
    if sheet.max_row == 1 and all(sheet.cell(1, i).value in (None, "")
                                  for i in range(1, len(PENDING_ADDRESS_HEADERS) + 1)):
        for i, title in enumerate(PENDING_ADDRESS_HEADERS, 1):
            sheet.cell(1, i).value = title
    row = max(2, sheet.max_row + 1)
    while sheet.cell(row, 1).value not in (None, ""):
        row += 1
    dp = order.metadata.get("delivery_point") or {}
    values = [
        order.order_no, order.name, order.delivery_address or order.address, order.phone,
        meal_type, meal.grade or "", meal.total_meals or "", dp.get("campus", "未知"),
        dp.get("confidence", "unknown"), dp.get("reason", ""),
        "、".join((dp.get("candidates") or {}).keys()),
    ]
    for i, value in enumerate(values, 1):
        sheet.cell(row, i).value = value

def _prepare_order_address(order: OrderInfo, aliases: dict[str, str]) -> dict[str, Any]:
    """Apply canonical address rules while retaining the platform address."""
    raw = order.delivery_address or order.address or ""
    if order.address_base_sheet == "东湖":
        # 东湖：商品规格（小字）先分存柜/寝室楼下，再到地址里找点位。
        note = str((order.metadata or {}).get("product_note") or "")
        result = normalize_donghu_delivery_point(raw, note, aliases=aliases)
    else:
        result = normalize_delivery_point(raw, aliases=aliases)
    campus = result.get("campus")
    base = order.address_base_sheet
    hangdian = base == "杭电" or campus == "杭电信工"
    if hangdian and campus in {"东湖农林", "医学院", "衣锦联建"}:
        # 规格选的是杭电信工、收货地址却明显在别的校区：多半是客户选错了
        # 选项（杭电两条选项都是 ¥0），交人工确认而不是照着任一边写。
        result = {
            **result, "campus": "杭电信工", "point": "", "confidence": "unknown",
            "reason": f"规格指向杭电信工，但收货地址像{campus}，请人工确认",
            "candidates": {},
        }
        order.delivery_address = raw
        order.address_base_sheet = "杭电"
        order.metadata["delivery_point"] = result
        order.address = raw
        return result
    if campus == "东湖农林":
        base = "东湖"
    elif campus == "医学院":
        base = "医学院"
    elif campus == "衣锦联建":
        base = "衣锦"
    elif hangdian:
        base = "杭电"
    order.delivery_address = raw
    order.address_base_sheet = base
    if campus == "衣锦联建":
        point = order.address or "校门口"
        result = {
            **result, "point": point, "confidence": "high",
            "reason": "衣锦沿用商品备注规则", "candidates": {point: 1},
        }
    elif base == "杭电":
        # 取餐点已在 _order_from_api_data 里按规格（小字，其次地址）判定；认不出来就
        # 降级为待确认：界面弹窗让人工填，没填的以原始地址追加到表尾（与其它
        # 校区 medium 置信度的回退一致），不会丢单。
        point = order.address or ""
        if point:
            result = {
                **result, "campus": "杭电信工", "point": point, "confidence": "high",
                "reason": "杭电按商品规格/地址判定", "candidates": {point: 1},
            }
        else:
            result = {
                **result, "campus": "杭电信工", "point": "", "confidence": "unknown",
                "reason": "杭电订单未识别出取餐点（规格与地址都没有北门/东门/西区）",
                "candidates": {},
            }
    order.metadata["delivery_point"] = result
    if campus in {"东湖农林", "医学院"}:
        order.address = result.get("point") or raw
    elif campus == "衣锦联建":
        order.address = order.address or "校门口"
    elif base == "杭电":
        order.address = result.get("point") or raw
    else:
        order.address = raw
    return result

def _pending_report_items(orders: list[OrderInfo]) -> list[dict[str, Any]]:
    """Deduplicate pending addresses while retaining every affected order."""
    grouped: dict[str, dict[str, Any]] = {}
    for order in orders:
        dp = order.metadata.get("delivery_point") or {}
        raw = order.delivery_address or order.address or ""
        item = grouped.setdefault(raw, {
            "order_numbers": [], "campus": dp.get("campus", "未知"),
            "raw_address": raw, "confidence": dp.get("confidence", "unknown"),
            "reason": dp.get("reason", ""), "candidates": dp.get("candidates") or {},
            "suggested_point": dp.get("point") or "",
        })
        if order.order_no not in item["order_numbers"]:
            item["order_numbers"].append(order.order_no)
    return list(grouped.values())

_MANUAL_CAMPUS_TO_BASE = {
    "东湖农林": "东湖", "医学院": "医学院", "衣锦联建": "衣锦", "杭电信工": "杭电",
}

def _manual_address_base_sheet(order: OrderInfo, value: str) -> str:
    """手动填写的地址优先按自身校区/点位判断，其次沿用订单原校区。"""
    detected = get_address_base_sheet_name(value)
    if detected:
        return detected
    if order.address_base_sheet:
        return order.address_base_sheet
    dp = order.metadata.get("delivery_point") or {}
    base = _MANUAL_CAMPUS_TO_BASE.get(str(dp.get("campus") or ""), "")
    if base:
        return base
    # 用户直接输入排单短名时，按点位自身推断校区。
    compact = re.sub(r"\s+", "", value)
    if re.fullmatch(r"[A-Da-d]\d{1,2}", compact):
        return "东湖"
    if re.fullmatch(r"医\d+号", compact):
        return "医学院"
    return ""

def _load_order_workbook(excel_path: Path, loader: Callable[..., Any] | None = None) -> Any:
    if loader is None:
        from openpyxl import load_workbook
        loader = load_workbook
    return loader(excel_path, keep_vba=excel_path.suffix.lower() == ".xlsm")

class OrderSaveError(RuntimeError):
    """订单 Excel 安全保存失败：原文件未被修改，禁止继续当成功处理。"""


def _atomic_save_workbook(workbook: Any, excel_path: Path) -> None:
    """原子保存：先写同目录临时文件，校验非空且可读，再 ``os.replace``。

    任何写盘/校验/替换失败都不会替换原文件。临时文件创建、空输出、损坏输出、
    目录不可写、replace 失败都会包装成 ``OrderSaveError``（目标被占用除外，
    保留 ``PermissionError`` 供用户选择重试/取消）。
    """
    target = Path(excel_path)
    temp_path: Path | None = None
    try:
        try:
            handle, temp_name = tempfile.mkstemp(
                prefix=f".{target.stem}.",
                suffix=target.suffix or ".xlsx",
                dir=str(target.parent),
            )
        except PermissionError as exc:
            raise OrderSaveError(
                f"目录不可写，无法创建临时保存文件：{target.parent}（{exc}）。"
                "原文件未被修改；请关闭 Excel/WPS 占用或检查目录权限后重试") from exc
        except OSError as exc:
            raise OrderSaveError(
                f"创建临时保存文件失败：{target.parent}（{exc}）。"
                "原文件未被修改；请检查目录权限/磁盘空间后重试") from exc
        os.close(handle)
        temp_path = Path(temp_name)

        try:
            workbook.save(str(temp_path))
        except PermissionError:
            # 目标/临时文件可能被占用：保留 PermissionError 给上层重试/取消。
            raise
        except Exception as exc:
            raise OrderSaveError(
                f"写临时 Excel 失败：{exc}；原文件未被修改，请检查磁盘空间/权限后重试") from exc

        try:
            size = temp_path.stat().st_size
        except OSError as exc:
            raise OrderSaveError(
                f"无法确认临时 Excel 输出：{exc}；原文件未被修改") from exc
        if size <= 0:
            raise OrderSaveError(
                f"Excel 保存输出为空文件，已拒绝替换原文件：{target}；"
                "原文件未被修改，请检查 Excel/WPS 是否返回了空写入")

        try:
            probe = _load_order_workbook(temp_path)
            probe.close()
        except Exception as exc:
            raise OrderSaveError(
                f"临时 Excel 无法读取/已损坏，已拒绝替换原文件：{target}（{exc}）；"
                "原文件未被修改") from exc

        try:
            # os.replace 会保留临时文件权限；尽量沿用原文件权限，避免保存后
            # 文件从 0644 变成 mkstemp 的 0600。
            os.chmod(temp_path, stat.S_IMODE(target.stat().st_mode))
        except OSError:
            pass

        try:
            os.replace(temp_path, target)
        except PermissionError:
            raise
        except OSError as exc:
            raise OrderSaveError(
                f"替换原 Excel 失败：{exc}；原文件未被修改（临时文件已清理），"
                "请检查目录权限后重试") from exc
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _save_workbook_with_retry(workbook: Any, excel_path: Path,
                              decision_callback: Callable[[str], str] | None = None) -> None:
    """原子保存工作簿；目标被占用时可重试/取消，取消不修改原文件。"""
    while True:
        try:
            _atomic_save_workbook(workbook, Path(excel_path))
            return
        except PermissionError as exc:
            if decision_callback is None:
                raise
            decision = decision_callback(str(exc)).strip().lower()
            if decision not in {"retry", "重试", "再次保存"}:
                raise PermissionError(
                    f"已取消保存 Excel 文件：{excel_path}；原文件未被修改，"
                    "请关闭占用后重新运行") from exc
