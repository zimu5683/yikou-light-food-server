"""管理后台订单处理：HTTP 抓单、详情合并、地址归一化与写排单表。

调用方传入 :class:`AppConfig`、口令与取消事件；本模块不保存凭据，也不依赖
任何浏览器/桌面运行时。平台请求全部经由
:class:`app.integrations.api_client.AdminApiClient`。
"""
from __future__ import annotations

import datetime as _dt

import time
from pathlib import Path
from typing import Any, Callable

from app.core.models import OrderInfo
from app.order.parsing import clear_campus_sub_sheets, parse_meal_rows, sort_campus_sub_sheets
from app.order.fetching import (
    ORDER_STATE_REFUND_APPLIED, ORDER_STATE_REFUND_DONE, _api_list_waimai_orders,
    _filter_rows_by_date, _group_orders_by_pick, _order_detail_by_id,
    _order_from_api_data, _order_numbers_for_date, _prefetch_order_details,
    parse_order_created_date, parse_target_date, split_refund_orders,
)
from app.order.excel_io import (
    HISTORICAL_SHEET_HEADERS, PENDING_ADDRESS_HEADERS, WEEKDAYS,
    _MANUAL_CAMPUS_TO_BASE, _historical_sheet_name, _load_order_workbook,
    _manual_address_base_sheet, _pending_report_items, _prepare_order_address,
    _save_workbook_with_retry, _write_historical_order, _write_order, _write_unrouted_order,
    clear_weekday_sheet,
)
from app.order.formatting import (
    _format_address_change, _format_order_meals, _format_order_summary,
)

from app.integrations.api_client import AdminApiClient
from app.order.address_memory import load_memory, match_record, remember
from app.order.common import _emit
from app.order.aliases import aliases_path, load_aliases, write_pending
from app.order.delivery import DEFAULT_ALIASES


# 订单列表接口 state 取值（2026-09-11 抓包确认）：state=8 为已退款（同意后退款
# 成功），state=7 为「用户申请退款」即退款待审批（商家还没同意，对应界面上的
# 「退款详情/申请退款」）。这两种订单都不应写入排班表格。












































def _apply_address_choice(order: OrderInfo, point: str, base: str, *, reason: str) -> None:
    """把手动填写（或地址记忆）的点位落到订单上：与写表要用的字段一次改齐。

    待确认订单原本 ``address`` 是原始地址；这里改成最终点位并把校区子表、置信度
    与候选点位一起写成 high，后续写表/排序就按确定点处理。
    """
    order.address = point
    order.address_base_sheet = base
    dp = order.metadata.setdefault("delivery_point", {})
    dp.update({
        "point": point,
        "confidence": "high",
        "reason": reason,
        "candidates": {point: 1},
    })


def run_job(config: Any, order_count: int | None, stop_event: Any, progress_callback: Callable[[str], Any] | None = None, password: str | None = None,
            order_decision_callback: Callable[[str, str], str] | None = None,
            save_decision_callback: Callable[[str], str] | None = None,
            pending_address_callback: Callable[[list[dict[str, Any]]], dict[str, str]] | None = None,
            target_date: object = None) -> dict[str, Any]:
    """Process the newest W orders and append their meals to the workbook.

    ``order_count`` 为空或 0 时表示自动处理目标日期当天的全部订单。
    ``pending_address_callback`` 在写入 Excel 前收到去重后的待确认地址，
    返回 ``{原始地址: 用户填写的最终地址}``；返回空串/缺失的写法保留待确认流程。

    失败语义：清旧表失败、取消、全部详情抓取失败时都不保存工作簿，原文件
    保持不动；返回值用 ``status``/``next_action``/``summary`` 统一表达结果。
    """
    configured_excel = getattr(config, "excel_path", None)
    if not configured_excel:
        raise FileNotFoundError("尚未选择 Excel 文件")
    excel_path = Path(configured_excel)
    if not excel_path.is_file():
        raise FileNotFoundError(f"Excel 文件不存在: {excel_path}")
    if excel_path.suffix.lower() not in {".xlsx", ".xlsm"}:
        raise ValueError("仅支持 .xlsx 和 .xlsm Excel 文件")
    selected_date = parse_target_date(
        target_date if target_date is not None else getattr(config, "order_date", "")
    )
    today = _dt.date.today()
    historical_mode = selected_date < today
    if password is None:
        password = getattr(config, "password", "")
    # Validate aliases before touching the workbook.
    user_aliases = load_aliases()
    _emit(progress_callback,
          f"地址别名：{aliases_path()}（用户 {len(user_aliases)} 条，内置 {len(DEFAULT_ALIASES)} 条）")
    # Preserve embedded VBA when the user explicitly selects an .xlsm file.
    wb = _load_order_workbook(excel_path)
    processed = 0
    found = 0
    # 退款订单汇总（外层容器供结尾统一打印）：申请退款中 / 已退款 两类 W 编号。
    refunded_numbers: list[int] = []
    applied_numbers: list[int] = []
    pending_orders: list[OrderInfo] = []
    # 本次计划处理的正常单、失败单与未写入单，用于统一结果摘要。
    planned_numbers: list[int] = []
    failed_codes: list[str] = []
    unwritten_codes: list[str] = []
    abort_reason = ""
    # 本轮命中地址记忆、自动填写了地址的订单数（结尾统一汇总）。
    memory_hits = 0

    def process_orders(api_get: Callable[[str], dict[str, Any]]) -> None:
        nonlocal processed, found, refunded_numbers, applied_numbers, pending_orders, abort_reason
        nonlocal memory_hits
        planned_numbers.clear()
        failed_codes.clear()
        unwritten_codes.clear()
        memory_hits = 0
        if stop_event.is_set():
            abort_reason = "stopped"
            _emit(progress_callback,
                  "任务在拉取订单前已取消：本轮不清空、不写入、不保存，原 Excel 保持不变")
            return
        list_start = time.perf_counter()
        rows = _api_list_waimai_orders(api_get, selected_date, progress_callback,
                                        concurrent_pages=True)
        _emit(progress_callback,
              f"拉取订单列表耗时 {(time.perf_counter() - list_start):.1f} 秒")
        if stop_event.is_set():
            abort_reason = "stopped"
            _emit(progress_callback,
                  "任务在拉取订单后已取消：本轮不清空、不写入、不保存，原 Excel 保持不变")
            return

        # 先按目标日期筛选，再遍历当天实际存在的订单，避免先遍历全部 W 编号。
        rows_by_pick = _group_orders_by_pick(_filter_rows_by_date(rows, selected_date))
        numbers = _order_numbers_for_date(rows_by_pick, order_count)
        if not numbers:
            _emit(progress_callback,
                  f"目标日期 {selected_date.isoformat()} 没有找到订单，未写入 Excel")
            return
        # 退款订单（state=7 申请退款中 / state=8 已退款）不写入表格：从实际处理
        # 列表剔除，但保留编号用于结尾日志汇总「退款成功 / 申请退款中」两类。
        normal_numbers, refunded_numbers, applied_numbers = split_refund_orders(
            rows_by_pick, numbers)
        planned_numbers.extend(normal_numbers)
        refund_label = []
        if refunded_numbers:
            refund_label.append(f"已退款 {len(refunded_numbers)} 单："
                                + "、".join(f"W{n}" for n in refunded_numbers))
        if applied_numbers:
            refund_label.append(f"申请退款中 {len(applied_numbers)} 单："
                                + "、".join(f"W{n}" for n in applied_numbers))
        if order_count:
            _emit(progress_callback,
                  f"已按目标日期筛选，共 {len(numbers)} 个订单待处理："
                  + "、".join(f"W{n}" for n in numbers))
        else:
            _emit(progress_callback,
                  f"留空模式：自动识别目标日期订单，共 {len(numbers)} 个："
                  + "、".join(f"W{n}" for n in numbers))
        if refund_label:
            _emit(progress_callback, "；".join(refund_label) + "，已跳过不写入表格")
        if not normal_numbers:
            # 目标日期的订单全部处于退款状态（申请中或已退款），无需拉详情与写表。
            _emit(progress_callback, "目标日期订单全部为退款状态，未写入 Excel")
            return

        # 纯接口模式下并发预取订单详情；失败项仍走下方串行重试/决策流程。
        # 退款订单不预取也不写表，只对正常订单发起。
        prefetched: dict[int, OrderInfo] | None = None
        # 纯 HTTP 接口：多页并发拉取，缩短大订单列表的读取时间。
        if len(normal_numbers) > 1:
            detail_start = time.perf_counter()
            prefetched = _prefetch_order_details(api_get, rows_by_pick, normal_numbers, max_workers=5)
            _emit(progress_callback,
                  f"并发预取订单详情完成：成功 {len(prefetched)}/{len(normal_numbers)}，"
                  f"耗时 {(time.perf_counter() - detail_start):.1f} 秒")

        def commit_order(order: OrderInfo, *, pending: bool) -> None:
            nonlocal found
            written = 0
            for typ, meals in (("午餐", order.lunch), ("晚餐", order.dinner)):
                for meal in meals:
                    for _ in range(max(1, meal.count)):
                        if pending and not order.address_base_sheet:
                            _write_unrouted_order(wb, order, meal, typ)
                        else:
                            _write_order(wb, order, meal, typ, target_date=selected_date, today=today)
                        written += 1
            meal_text = _format_order_meals(order)
            _emit(progress_callback, _format_order_summary(order, meal_text))
            if written:
                found += 1
            else:
                if order.order_no not in unwritten_codes:
                    unwritten_codes.append(order.order_no)
                _emit(progress_callback, f"{order.order_no} 未识别到午餐或晚餐，未写入表格")
            _emit(progress_callback, "-------")

        write_start = time.perf_counter()
        collected: list[OrderInfo] = []
        for number in normal_numbers:
            if stop_event.is_set():
                break
            code = f"W{number}"

            # 已并发预取成功：直接复用，跳过详情请求。
            if prefetched is not None and number in prefetched:
                processed += 1
                collected.append(prefetched[number])
                continue

            order: OrderInfo | None = None
            candidates = list(rows_by_pick.get(code, []))
            while candidates and not stop_event.is_set():
                entry = candidates.pop(0)
                try:
                    order = _order_detail_by_id(api_get, code, entry["order_id"], entry["store_id"])
                    if order is None:
                        raise LookupError(
                            f"订单 {code}（接口编号 {entry['order_id']}）未读到姓名/电话/地址/餐品")
                except Exception as exc:
                    _emit(progress_callback, f"{code} 处理失败：{exc}")
                    decision = "skip"
                    if order_decision_callback:
                        decision = order_decision_callback(code, str(exc)).lower()
                    if decision == "retry":
                        _emit(progress_callback, f"重试 {code}")
                        candidates.insert(0, entry)
                        continue
                    if decision == "stop":
                        _emit(progress_callback, f"{code} 已选择停止，本轮结束")
                        stop_event.set()
                        break
                    _emit(progress_callback, f"{code} 未找到，跳过")
                    order = None
                    break
                break
            if stop_event.is_set():
                break
            processed += 1
            if order is None:
                if code not in failed_codes:
                    failed_codes.append(code)
                _emit(progress_callback, "-------")
                continue
            collected.append(order)

        if stop_event.is_set():
            abort_reason = "stopped"
            _emit(progress_callback,
                  "任务已取消：本轮不清空旧表、不写入、不保存，原 Excel 保持不变")
            return

        certain_orders: list[OrderInfo] = []
        pending_orders = []
        for order in collected:
            result = _prepare_order_address(order, user_aliases)
            is_pending = result.get("confidence") != "high" or not order.address_base_sheet
            if is_pending:
                order.address = order.delivery_address
                pending_orders.append(order)
            else:
                certain_orders.append(order)

        # 地址记忆：同一人 + 相同存柜方式 + 相同原始地址第二次出现时，直接套用
        # 上次手动填写的结果，不再弹「地址待确认」。记忆值算不出校区说明这条
        # 记忆已经失效（如规则调整或数据被改过），按未命中处理，仍走人工填写。
        if pending_orders:
            memory_records = load_memory()
            memory_misses: list[OrderInfo] = []
            for order in pending_orders:
                record = match_record(memory_records, order)
                if record is None:
                    memory_misses.append(order)
                    continue
                base = _manual_address_base_sheet(order, record.point)
                if not base:
                    memory_misses.append(order)
                    _emit(progress_callback,
                          f"{order.order_no} 地址记忆「{record.point}」算不出校区，"
                          "记忆无效，请重新填写")
                    continue
                raw = (order.delivery_address or order.address or "").strip()
                _apply_address_choice(order, record.point, base, reason="地址记忆命中")
                certain_orders.append(order)
                memory_hits += 1
                _emit(progress_callback,
                      f"{order.order_no} 命中地址记忆：{raw} → {record.point}")
            pending_orders = memory_misses

        # 写表前先让用户在对话框中手动填写待确认地址；确认后视为 high，
        # 直接按最终地址写入对应校区表，后续地址排序会自动归位。
        if pending_orders and pending_address_callback is not None and not stop_event.is_set():
            pending_items = _pending_report_items(pending_orders)
            _emit(progress_callback,
                  f"检测到 {len(pending_items)} 种地址无法自动识别，等待手动填写…")
            try:
                overrides = pending_address_callback(pending_items)
            except Exception as exc:
                overrides = {}
                _emit(progress_callback, f"手动填写地址已取消或失败：{exc}")
            if not isinstance(overrides, dict):
                overrides = {}
            unresolved: list[OrderInfo] = []
            resolved_count = 0
            for order in pending_orders:
                raw = (order.delivery_address or order.address or "").strip()
                value = str(overrides.get(raw, "") or "").strip()
                if not value:
                    unresolved.append(order)
                    continue
                base = _manual_address_base_sheet(order, value)
                if not base:
                    unresolved.append(order)
                    _emit(progress_callback,
                          f"{order.order_no} 手动填写「{value}」无法判断校区，仍保留在待确认地址")
                    continue
                _apply_address_choice(order, value, base, reason="用户手动填写")
                certain_orders.append(order)
                resolved_count += 1
                # 手动填写成功即写入地址记忆，下次同样的写法不再弹窗。
                try:
                    remember(order=order, point=value, campus=base)
                except (OSError, ValueError) as exc:
                    _emit(progress_callback,
                          f"{order.order_no} 地址记忆保存失败（不影响写表）：{exc}")
            pending_orders = unresolved
            if resolved_count:
                _emit(progress_callback, f"已按手动填写修正 {resolved_count} 个订单的地址")

        if not certain_orders and not pending_orders:
            abort_reason = "fetch_failed"
            _emit(progress_callback,
                  "所有订单详情均未成功读取：本轮不清空旧表、不保存，原 Excel 保持不变")
            return

        total_to_write = len(certain_orders) + len(pending_orders)
        if historical_mode:
            # 历史补单只追加到对应日期表，绝不能清空当前各校区表。
            _emit(progress_callback,
                  f"历史补单模式（{selected_date.isoformat()}）：保留当前校区表，"
                  "仅追加到历史日期表")
        else:
            # 每次写入前先清空各校区子表第 2 行后的旧数据，避免新旧混排。
            # 周表也一样：只清**本次要写的那一张**周表（次日周几）第 2 行后的旧数据，
            # 否则每天早上看的那张周表会一周周往上堆（2026-11 用户反馈）。
            # 清空失败必须整体中止，绝不继续追加后保存污染结果。
            try:
                cleared = clear_campus_sub_sheets(wb)
                cleared_days = clear_weekday_sheet(wb, today=today)
            except Exception as exc:
                abort_reason = "clear_failed"
                _emit(progress_callback,
                      f"清空旧数据失败：{exc}；本轮不写入、不保存，原文件保持不变")
                return
            if cleared:
                _emit(progress_callback, f"已清空 {len(cleared)} 张校区子表旧数据")
            if cleared_days:
                _emit(progress_callback,
                      f"已清空周表旧数据：{'、'.join(cleared_days)}")

        # 清空成功或历史模式后，逐单写入；写入途中若取消，同样放弃保存。
        for order in certain_orders:
            if stop_event.is_set():
                abort_reason = "stopped"
                _emit(progress_callback,
                      "写入途中取消：本轮不保存，原 Excel 保持不变")
                return
            commit_order(order, pending=False)
        for order in pending_orders:
            if stop_event.is_set():
                abort_reason = "stopped"
                _emit(progress_callback,
                      "写入途中取消：本轮不保存，原 Excel 保持不变")
                return
            dp = order.metadata.get("delivery_point") or {}
            _emit(progress_callback,
                  f"{order.order_no} 地址待确认（{dp.get('reason') or '无法确定点位'}），"
                  "已以原始地址追加到表尾")
            commit_order(order, pending=True)

        if stop_event.is_set():
            abort_reason = "stopped"
            _emit(progress_callback,
                  "写入完成后接收到取消信号：本轮不保存，原 Excel 保持不变")
            return
        _emit(progress_callback,
              f"写入 Excel 耗时 {(time.perf_counter() - write_start):.1f} 秒"
              f"（计划写入 {total_to_write} 个订单）")

    try:
        _emit(progress_callback, "正在通过接口登录管理后台…")
        client = AdminApiClient(
            str(getattr(config, "target_url", getattr(config, "url", ""))),
            str(getattr(config, "phone_number", getattr(config, "phone", "")) or ""),
            password or "",
        )
        client.login()
        _emit(progress_callback, "登录成功，开始处理订单")

        process_orders(client.get_json)

        if not abort_reason:
            report_items = _pending_report_items(pending_orders)
            # 即使本次没有待确认地址也要写空报告，避免上一次运行留下的旧清单误导。
            report_path = write_pending(report_items, target_date=selected_date)
            _emit(progress_callback,
                  f"待确认地址报告：{report_path}（{len(report_items)} 种写法）")
            if historical_mode:
                _emit(progress_callback, "历史补单模式：跳过当天校区表地址整理")
            else:
                try:
                    if sort_campus_sub_sheets(wb):
                        _emit(progress_callback, "已按地址整理")
                except Exception as exc:  # 排序失败不应阻断主流程，原样保存并提示。
                    _emit(progress_callback, f"地址排序失败（已跳过，按原顺序保存）：{exc}")
            _save_workbook_with_retry(wb, excel_path, save_decision_callback)
    finally:
        wb.close()

    target_count = len(planned_numbers)
    issues = len(failed_codes) + len(unwritten_codes)
    if abort_reason == "stopped" or stop_event.is_set():
        status = "stopped"
        next_action = ("已取消，本轮未保存；原 Excel 未被修改。"
                       "重新运行前先核对站内订单与原表备份，不要手工追加。")
    elif abort_reason == "clear_failed":
        status = "failed"
        next_action = ("清空旧表失败，本轮未保存；原文件未被修改。"
                       "请关闭 Excel/WPS 占用或检查文件权限后重新运行。")
    elif abort_reason == "fetch_failed":
        status = "failed"
        next_action = ("全部订单详情未读取成功，本轮未保存；原文件未被修改。"
                       "请检查接口/网络后重跑，必要时先只读对账。")
    elif not planned_numbers:
        status = "no_orders"
        next_action = ""
    elif found == 0:
        status = "failed"
        next_action = ("未写入任何订单；请检查失败单号与订单餐品/地址后重跑，"
                       "原文件未被修改。")
    elif issues:
        status = "partial"
        next_action = (f"已写入 {found}/{target_count} 个订单；"
                       "失败或未识别餐品的单号见 failed_orders，"
                       "核对后再处理，勿在原表上手工追加。")
    else:
        status = "confirmed"
        next_action = ""
    if status == "confirmed" and pending_orders:
        next_action = "订单已写入；待确认地址已按原始地址追加并生成报告，请人工核对后整理。"
    if status == "no_orders" and (refunded_numbers or applied_numbers):
        next_action = "目标日期订单均为退款状态，无需写表；如仍要处理请联系平台确认。"

    _emit(progress_callback, f"处理完成：找到 {found}/{processed} 个订单")
    # 结尾统一汇总退款订单：哪些已退款、哪些仍在申请退款中（均为本次目标日期内）。
    if refunded_numbers or applied_numbers:
        _emit(progress_callback, "----------")
        if refunded_numbers:
            _emit(progress_callback, "退款成功（已退款，不排单）："
                  + "、".join(f"W{n}" for n in refunded_numbers))
        if applied_numbers:
            _emit(progress_callback, "还在申请退款（待审批，不排单）："
                  + "、".join(f"W{n}" for n in applied_numbers))
    pending_numbers = [order.order_no for order in pending_orders]
    if pending_numbers:
        _emit(progress_callback, "待确认地址（已用原始地址写到表尾）：" + "、".join(pending_numbers))
    if memory_hits:
        _emit(progress_callback,
              f"地址记忆命中 {memory_hits} 单（自动填写；可在「订单处理更多工具 → 地址记忆」删除）")
    if failed_codes or unwritten_codes:
        labels = "、".join(failed_codes + [code for code in unwritten_codes if code not in failed_codes])
        _emit(progress_callback, f"未完成订单：{labels}；请核对后处理，勿手工追加旧表")
    if next_action:
        _emit(progress_callback, f"下一步：{next_action}")

    unconfirmed = max(0, target_count - found)
    failed_count = issues
    if status == "failed" and failed_count == 0 and target_count:
        # 清表失败等“零个订单进入明细失败、但整轮操作失败”的情况，
        # 也让 summary.failed 至少反映本轮失败，而不是显示 0。
        failed_count = 1
    summary = {
        "status": status,
        "confirmed": found,
        "unconfirmed": unconfirmed,
        "stopped": status == "stopped",
        "failed": failed_count if status in {"failed", "partial"} else 0,
        "next_action": next_action,
    }
    result = {
        "status": status,
        "processed": processed,
        "found": found,
        "refunded": refunded_numbers,
        "refund_applied": applied_numbers,
        "address_pending": len(pending_numbers),
        "address_pending_orders": pending_numbers,
        "planned": target_count,
        "failed_orders": failed_codes,
        "unwritten_orders": unwritten_codes,
        "unconfirmed": unconfirmed,
        "next_action": next_action,
        "summary": summary,
    }
    if abort_reason:
        result["abort_reason"] = abort_reason
    return result


__all__ = [
    "AdminApiClient",
    "DEFAULT_ALIASES",
    "HISTORICAL_SHEET_HEADERS",
    "ORDER_STATE_REFUND_APPLIED",
    "ORDER_STATE_REFUND_DONE",
    "OrderInfo",
    "PENDING_ADDRESS_HEADERS",
    "WEEKDAYS",
    "_MANUAL_CAMPUS_TO_BASE",
    "_api_list_waimai_orders",
    "_emit",
    "_filter_rows_by_date",
    "_format_address_change",
    "_format_order_meals",
    "_format_order_summary",
    "_group_orders_by_pick",
    "_historical_sheet_name",
    "_load_order_workbook",
    "_manual_address_base_sheet",
    "_order_detail_by_id",
    "_order_from_api_data",
    "_order_numbers_for_date",
    "_pending_report_items",
    "_prefetch_order_details",
    "_prepare_order_address",
    "_save_workbook_with_retry",
    "_write_historical_order",
    "_write_order",
    "_write_unrouted_order",
    "aliases_path",
    "clear_campus_sub_sheets",
    "load_aliases",
    "parse_meal_rows",
    "parse_order_created_date",
    "parse_target_date",
    "run_job",
    "sort_campus_sub_sheets",
    "split_refund_orders",
    "write_pending",
]
