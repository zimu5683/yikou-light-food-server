"""processing 纯函数的单元测试：收货人解析、楼栋判定与地址段提取。"""
from __future__ import annotations

import datetime as dt

from openpyxl import Workbook

from app.core.models import MealInfo, OrderInfo
from app.order.parsing import (
    get_address_base_sheet_name,
    get_donghu_address_segment,
    get_first_empty_row,
    get_yijin_address_from_product_note,
    parse_meal_text,
    parse_receiver_info,
    write_order_row,
)


def test_parse_receiver_info_accepts_common_formats():
    assert parse_receiver_info("张三（13800000001）") == ("张三", "13800000001")
    assert parse_receiver_info("张三(13800000001)") == ("张三", "13800000001")
    assert parse_receiver_info("张三，13800000001") == ("张三", "13800000001")
    assert parse_receiver_info("张三:13800000001") == ("张三", "13800000001")
    assert parse_receiver_info("李四 13900000002") == ("李四", "13900000002")
    assert parse_receiver_info("王五") == ("王五", "")
    assert parse_receiver_info("") == ("", "")
    assert parse_receiver_info(None) == ("", "")


def test_address_base_sheet_maps_keywords_and_nonglin_road():
    assert get_address_base_sheet_name("联建1栋302") == "衣锦"
    assert get_address_base_sheet_name("lianjian 101") == "衣锦"
    assert get_address_base_sheet_name("衣锦校区") == "衣锦"
    assert get_address_base_sheet_name("医学院宿舍") == "医学院"
    assert get_address_base_sheet_name("东湖小区3栋") == "东湖"
    # 农林路默认归东湖，除非明确提到联建。
    assert get_address_base_sheet_name("农林路2号") == "东湖"
    assert get_address_base_sheet_name("农林路联建门口") == "衣锦"
    assert get_address_base_sheet_name("完全陌生的地址") is None


def test_donghu_segment_extracts_room_from_landmarks():
    assert get_donghu_address_segment("东湖大西12栋A101") == "A101"
    assert get_donghu_address_segment("小西3幢B202") == "b202"
    assert get_donghu_address_segment("东湖大西活动室") == "大西"
    assert get_donghu_address_segment("东湖小西") == "小"
    assert get_donghu_address_segment("小西门") == "小"
    assert get_donghu_address_segment("其他地址") == "其他地址"


def test_yijin_note_picks_cabinet_or_gate():
    assert get_yijin_address_from_product_note("备注：联建门口外卖柜自提") == "外卖柜"
    assert get_yijin_address_from_product_note("放校门口") == "校门口"
    assert get_yijin_address_from_product_note("") == "校门口"


def test_yijin_note_accepts_waimaigui_writing_variants():
    # 平台选项文案改过版：历史长文案、旧短文案、「外面柜」都要判外卖柜；
    # 没存柜（校门口单）的规格里不会出现「联建门口…柜」。
    assert get_yijin_address_from_product_note("联建门口外面柜") == "外卖柜"
    assert get_yijin_address_from_product_note(
        "联建门口外卖柜（可以不选，不选放在外卖柜旁，丢了也负责怕你们饿肚子）") == "外卖柜"
    assert get_yijin_address_from_product_note("外卖柜谢谢") == "校门口"
    assert get_yijin_address_from_product_note("") == "校门口"


# ----------------------------------------------------------------------
# 杭电信工（2026-10-07 新增校区）
# ----------------------------------------------------------------------

def _hangdian_api_data(address, description, spec="杭电信工（北门外卖架）",
                       goods="单点经济餐（午餐）"):
    """构造 /channel/order/{id} 详情接口的 data 片段（字段名照抄实测响应）。"""
    return {
        "id": 14366617,
        "address": {"address": address, "description": description,
                    "contact": "陈木", "mobile": "15058927816"},
        "goods": [{"name": goods, "num": 1,
                   "attrData": {"matal": spec, "material": [{"name": spec}]}}],
    }


def test_address_base_sheet_maps_hangdian_keywords_and_spec():
    # 后台地址库里中文全称与英文全称两种写法（2026-10-07 实测 W5/W7）。
    assert get_address_base_sheet_name(
        "浙江省杭州市临安区杭州电子科技大学信息工程学院(青山湖校区)") == "杭电"
    assert get_address_base_sheet_name(
        "浙江省杭州市临安区School of Information Engineering, "
        "Hangzhou Dianzi University Qingshan Lake Campus Zijin Court Lin'an District") == "杭电"
    # 商品规格写了「杭电信工」时直接判杭电，哪怕地址本身认不出来。
    assert get_address_base_sheet_name("青山湖街道某处", "杭电信工（东1门）") == "杭电"
    # 其它校区不受影响
    assert get_address_base_sheet_name("浙江农林大学东湖校区 A5") == "东湖"


def test_hangdian_point_from_product_note_and_address():
    from app.order.parsing import get_hangdian_address_from_product_note

    # 规格（小字）优先：客户在选项里选的点，地址写别的门也不改判
    assert get_hangdian_address_from_product_note("杭电信工（北门）", "三号楼") == "北门"
    assert get_hangdian_address_from_product_note("杭电信工（北门外卖架）", "三号楼") == "北门"
    assert get_hangdian_address_from_product_note("杭电信工（东门）", "北门三号楼") == "东门"
    assert get_hangdian_address_from_product_note("杭电信工（西区）", "北门三号楼") == "西区"
    # 旧文案「东1门/东一门」与现在的「东门」是同一个门，统一写「东门」
    assert get_hangdian_address_from_product_note("杭电信工（东1门）", "北门三号楼") == "东门"
    assert get_hangdian_address_from_product_note("杭电信工（东一门）") == "东门"
    # 规格没写门名时回退看地址原文
    assert get_hangdian_address_from_product_note("", "北门三号楼") == "北门"
    assert get_hangdian_address_from_product_note(
        "", "青山湖街道青山湖科技城杭电路1号北门") == "北门"
    assert get_hangdian_address_from_product_note("", "西区外卖架") == "西区"
    # 两个信号都没有 → 空串（上层降级为待确认）
    assert get_hangdian_address_from_product_note("杭电信工", "三号楼") == ""
    assert get_hangdian_address_from_product_note("东湖配送寝室楼下外卖柜", "三号楼") == ""
    # 地址里的「东二门」不是「东门」，不能误判（2026-11-08 W20 地址原文就是东二门）
    assert get_hangdian_address_from_product_note("杭电信工", "东二门") == ""


def test_hangdian_sheet_name_and_type_label():
    from app.order.parsing import meal_type_label, order_sheet_name

    # 杭电两张子表叫「杭电午餐/杭电晚餐」，类型列也写「午餐/晚餐」
    # （与协作者维护的云端表已有行一致）。
    assert order_sheet_name("杭电", "午餐") == "杭电午餐"
    assert order_sheet_name("杭电", "晚餐") == "杭电晚餐"
    assert meal_type_label("杭电", "午餐") == "午餐"
    assert meal_type_label("杭电", "晚餐") == "晚餐"
    # 其余校区维持原口径
    assert order_sheet_name("东湖", "午餐") == "东湖中餐"
    assert order_sheet_name("医学院", "晚餐") == "医学院晚餐"
    assert meal_type_label("衣锦", "午餐") == "中餐"
    assert meal_type_label("医学院", "晚餐") == "晚餐"


def test_hangdian_order_from_api_data_uses_spec_then_address():
    from app.order.excel_io import _prepare_order_address
    from app.order.fetching import _order_from_api_data

    # W7 的真实写法：英文地址 + 规格选北门。
    order = _order_from_api_data("W7", _hangdian_api_data(
        "浙江省杭州市临安区School of Information Engineering, Hangzhou Dianzi "
        "University Qingshan Lake Campus Zijin Court Lin'an District",
        "青山湖街道青山湖科技城杭电路1号北门"))
    result = _prepare_order_address(order, {})
    assert (order.address_base_sheet, order.address) == ("杭电", "北门")
    assert result["confidence"] == "high"

    # W5 的真实写法：中文地址 + 规格选北门。
    order = _order_from_api_data("W5", _hangdian_api_data(
        "浙江省杭州市临安区杭州电子科技大学信息工程学院(青山湖校区)", "北门三号楼"))
    _prepare_order_address(order, {})
    assert (order.address_base_sheet, order.address) == ("杭电", "北门")

    # 旧文案「东1门」= 现在的「东门」。
    order = _order_from_api_data("W6", _hangdian_api_data(
        "浙江省杭州市临安区杭州电子科技大学信息工程学院(青山湖校区)", "三号楼",
        spec="杭电信工（东1门）"))
    _prepare_order_address(order, {})
    assert (order.address_base_sheet, order.address) == ("杭电", "东门")



def _donghu_api_data(address, description,
                     spec="东湖校区配送寝室楼下外卖柜",
                     goods="单点经济餐（午餐）"):
    """构造 /channel/order/{id} 详情接口的 data 片段（字段名照抄实测响应）。"""
    return {
        "id": 14300000,
        "address": {"address": address, "description": description,
                    "contact": "陈木", "mobile": "15058927816"},
        "goods": [{"name": goods, "num": 1,
                   "attrData": {"matal": spec, "material": [{"name": spec}]}}],
    }


def test_hangdian_orders_2026_11_08_fill_three_points_from_spec():
    """2026-11-08 实测的四张杭电单：小字分别是 东门/西区/北门/西区。"""
    from app.order.excel_io import _prepare_order_address
    from app.order.fetching import _order_from_api_data

    cases = [
        ("W7", "杭电信工（东门）", "西区外卖架", "东门"),
        ("W11", "杭电信工（西区）",
         "青山湖街道杭电路1号杭州电子科技大学信息工程学院菜鸟驿站", "西区"),
        ("W16", "杭电信工（北门）", "北门", "北门"),
        ("W20", "杭电信工（西区）", "东二门", "西区"),
    ]
    for code, spec, description, expected in cases:
        order = _order_from_api_data(code, _hangdian_api_data(
            "浙江省杭州市临安区杭州电子科技大学信息工程学院(青山湖校区)",
            description, spec=spec))
        result = _prepare_order_address(order, {})
        assert (order.address_base_sheet, order.address) == ("杭电", expected), code
        assert result["confidence"] == "high", code


def test_donghu_orders_use_product_note_then_address():
    """2026-11 实测东湖单：小字先分存柜/寝室楼下，再到地址里找点位。"""
    from app.order.excel_io import _prepare_order_address
    from app.order.fetching import _order_from_api_data

    base = "浙江省杭州市临安区浙江农林大学(东湖校区)"
    cases = [
        # 存柜单：只写门名 → 门
        ("W25", f"{base}-西南1门", "小西门外卖柜",
         "东湖小西门大西门存柜费用", "小", "high"),
        # 存柜单：楼栋与门名并存 → 写寝室楼（不需要写门名）
        ("W13", f"{base}-A6号楼", "A6418小西门",
         "东湖小西门大西门存柜费用", "A6", "high"),
        # 存柜单：只写寝室楼（没写门名）→ 待确认
        ("W26", base, "A4204", "东湖小西门大西门存柜费", "", "unknown"),
        # 寝室楼下单：地址里的寝室楼/命名点
        ("W24", base, "C11", "东湖校区配送寝室楼下外卖柜", "C11", "high"),
        ("W22", base, "D2宿舍", "东湖配送寝室楼下外卖柜", "D2", "high"),
        # 寝室楼下单：地址里没有寝室楼 → 待确认（个例先不管）
        ("W5", f"{base}5楼教学", "教五外卖柜",
         "东湖校区配送寝室楼下外卖柜", "", "unknown"),
    ]
    for code, address, description, spec, expected_point, expected_conf in cases:
        order = _order_from_api_data(code, _donghu_api_data(address, description, spec))
        assert order is not None, code
        assert spec in order.metadata.get("product_note", ""), code
        result = _prepare_order_address(order, {})
        assert order.address_base_sheet == "东湖", code
        assert result["confidence"] == expected_conf, (code, result)
        if expected_conf == "high":
            assert order.address == expected_point, (code, order.address)
        else:
            # 待确认：保留原始地址，交给界面弹窗人工填写
            assert order.address == order.delivery_address, code

def test_hangdian_order_without_any_point_goes_pending():
    from app.order.excel_io import _prepare_order_address
    from app.order.fetching import _order_from_api_data

    order = _order_from_api_data("W8", _hangdian_api_data(
        "浙江省杭州市临安区杭州电子科技大学信息工程学院(青山湖校区)", "三号楼",
        spec="杭电信工"))
    result = _prepare_order_address(order, {})
    assert order.address_base_sheet == "杭电"
    assert result["confidence"] == "unknown"
    # 保留原始地址：界面会弹窗让人工填（与其它校区 medium 置信度同一套回退）。
    assert order.address == order.delivery_address


def test_hangdian_spec_conflicting_with_other_campus_goes_pending():
    from app.order.excel_io import _prepare_order_address
    from app.order.fetching import _order_from_api_data

    order = _order_from_api_data("W9", _hangdian_api_data(
        "浙江省杭州市临安区浙江农林大学(东湖校区)", "A4楼下外卖柜"))
    result = _prepare_order_address(order, {})
    assert order.address_base_sheet == "杭电"
    assert result["confidence"] == "unknown"
    assert "杭电信工" in result["reason"]
    assert order.address == order.delivery_address


def test_write_order_creates_hangdian_sheet_with_lunch_label():
    from app.order.excel_io import _write_order

    workbook = Workbook()
    meal = MealInfo(total_meals=1, grade="经济", meal_type="午餐")
    order = OrderInfo(order_no="W7", name="陈木", phone="15058927816",
                      address="北门", address_base_sheet="杭电")
    _write_order(workbook, order, meal, "午餐")
    assert "杭电午餐" in workbook.sheetnames
    sheet = workbook["杭电午餐"]
    # 第 3 行起：订单 姓名 地址 电话 周一~周日 类型 餐种 餐次
    assert [sheet.cell(3, c).value for c in (1, 2, 3, 4, 12, 13, 14)] == [
        "W7", "陈木", "北门", "15058927816", "午餐", "经济", 1]


def test_sort_and_clear_cover_hangdian_sheets():
    from app.order.parsing import clear_campus_sub_sheets, sort_campus_sub_sheets

    wb = Workbook()
    lunch = wb.active
    _build_sheet(lunch, ["西区", "东1门", "北门", "未识别写法"], "杭电午餐")
    dinner = wb.create_sheet("杭电晚餐")
    _build_sheet(dinner, ["西区", "东门", "北门"], "杭电晚餐")

    sort_campus_sub_sheets(wb)
    # 顺序：北门 → 东门（旧「东1门」并入）→ 西区 → 认不出的排表尾
    assert _col_c(lunch) == ["北门", "东1门", "西区", "未识别写法"]
    assert _col_c(dinner) == ["北门", "东门", "西区"]

    cleared = clear_campus_sub_sheets(wb)
    assert sorted(cleared) == ["杭电午餐", "杭电晚餐"]
    assert lunch.cell(3, 1).value is None
    assert dinner.cell(3, 1).value is None
    # 表头不动
    assert lunch.cell(2, 1).value == "订单"


def test_parse_meal_text_extracts_grade_and_count():
    meals = parse_meal_text("豪华轻食六餐x2（午餐）", "午餐")
    assert len(meals) == 1
    assert meals[0].total_meals == 6
    assert meals[0].grade == "豪华"
    assert meals[0].count == 2
    assert meals[0].meal_type == "午餐"

    single = parse_meal_text("经济轻食单点（晚餐）", "晚餐")
    assert single[0].total_meals == 1
    assert single[0].grade == "经济"

    plain = parse_meal_text("轻食套餐", "午餐")
    assert plain[0].meal_type == "午餐"
    assert plain[0].total_meals is None
    assert plain[0].count == 1


def test_write_order_row_appends_lunch_and_dinner_columns():
    wb = Workbook()
    ws = wb.active
    order = OrderInfo(order_no="W1", name="张三", address="大西A101", phone="13800000001")
    lunch = MealInfo(total_meals=6, grade="经济", count=1, meal_type="午餐")

    assert write_order_row(ws, order, lunch, "午餐") == 3
    assert [ws["A3"].value, ws["B3"].value, ws["C3"].value, ws["D3"].value,
            ws["E3"].value, ws["F3"].value] == ["W1", "张三", "大西A101", "13800000001", "经济", 6]

    dinner = MealInfo(total_meals=1, grade="豪华", count=1, meal_type="晚餐")
    assert write_order_row(ws, order, dinner, "晚餐") == 3
    assert [ws["G3"].value, ws["H3"].value, ws["K3"].value, ws["L3"].value] == \
        ["W1", "张三", "豪华", 1]

    assert write_order_row(ws, order, lunch, "午餐") == 4


def test_get_first_empty_row_skips_leading_placeholder_rows():
    ws = Workbook().active
    ws["A1"] = "表头"
    ws["A2"] = "占位"
    assert get_first_empty_row(ws) == 3


def test_historical_order_writes_to_a_dated_sheet():
    from app.order.runner import _write_order

    workbook = Workbook()
    order = OrderInfo(order_no="W2", name="张三", address="大西A101", phone="13800000001")
    meal = MealInfo(total_meals=6, grade="经济", count=1, meal_type="午餐")
    target_date = dt.date(2026, 9, 3)

    _write_order(workbook, order, meal, "午餐", target_date=target_date, today=dt.date(2026, 9, 4))
    sheet = workbook["2026年9月3日 周四"]

    assert [sheet.cell(1, column).value for column in range(1, 5)] == ["取单号", "姓名", "地址", "电话"]
    assert [sheet.cell(2, column).value for column in range(1, 5)] == ["W2", "张三", "大西A101", "13800000001"]
    assert sheet.cell(2, 8).value == 1  # 周四
    assert sheet.cell(2, 12).value == "午餐"


def test_weekday_sheet_fills_lunch_dinner_columns_contiguously(tmp_path):
    """回归：周表的中餐/晚餐两栏必须各自从第 3 行连续填充，不能对角错位。"""
    from openpyxl import load_workbook

    from app.order.runner import _write_order
    from app.order.templates import write_order_template

    excel = tmp_path / "排单.xlsx"
    write_order_template(excel)
    wb = load_workbook(excel)

    today = dt.date(2026, 9, 7)  # 周一 → 写入「周二」表

    def commit(order_no: str, meals: list[tuple[str, str, int]]):
        order = OrderInfo(order_no=order_no, name=f"顾客{order_no}", address="校门口",
                          phone="13800000000", address_base_sheet="衣锦")
        for meal_type, grade, total in meals:
            meal = MealInfo(total_meals=total, grade=grade, count=1, meal_type=meal_type)
            _write_order(wb, order, meal, meal_type, target_date=today, today=today)

    # 交替顺序写：午餐、晚餐、午+晚双餐订单 —— 旧实现会因整表 max_row 定位而错位。
    commit("W19", [("午餐", "豪华", 1)])
    commit("W18", [("晚餐", "经济", 1)])
    commit("W14", [("午餐", "经济", 6), ("晚餐", "豪华", 1)])

    sheet = wb["周二"]
    # 中餐栏(A)与晚餐栏(G)各自从第 3 行开始连续、顶部对齐；双餐订单两栏落在同一行。
    assert [sheet["A3"].value, sheet["A4"].value] == ["W19", "W14"]
    assert sheet["A5"].value is None
    assert [sheet["G3"].value, sheet["G4"].value] == ["W18", "W14"]
    assert sheet["G5"].value is None
    # 表头(第2行)与合并标题(第1行)保持完整。
    assert [sheet.cell(2, c).value for c in range(1, 7)] == ["订单", "姓名", "地址", "电话", "餐种", "餐次"]
    assert sorted(str(m) for m in sheet.merged_cells.ranges) == ["A1:F1", "G1:L1", "N1:S1"]
    # 总餐区逐条汇总每一餐：W19午、W18晚、W14午、W14晚。
    assert [sheet[f"N{r}"].value for r in range(3, 7)] == ["W19", "W18", "W14", "W14"]
    assert sheet["N7"].value is None
    wb.close()


def test_group_orders_by_pick_keeps_api_order_and_skips_empty_pick_no():
    from app.order.runner import _group_orders_by_pick

    rows = [
        {"order_id": "3", "pick_no": "W1", "date": dt.date(2026, 9, 3)},
        {"order_id": "2", "pick_no": "", "date": dt.date(2026, 9, 3)},
        {"order_id": "1", "pick_no": "W8", "date": dt.date(2026, 7, 6)},
    ]
    grouped = _group_orders_by_pick(rows)
    assert set(grouped) == {"W1", "W8"}
    assert grouped["W1"][0]["order_id"] == "3"


def test_group_orders_by_pick_groups_repeated_pick_numbers_across_days():
    """取单号跨天重复：同号不同日期的行都保留，顺序与新单在前一致。"""
    from app.order.runner import _group_orders_by_pick

    rows = [
        {"order_id": "30", "pick_no": "W2", "date": dt.date(2026, 9, 3)},
        {"order_id": "7", "pick_no": "W2", "date": dt.date(2026, 7, 6)},
        {"order_id": "6", "pick_no": "W1", "date": dt.date(2026, 7, 6)},
    ]
    grouped = _group_orders_by_pick(rows)
    assert [r["order_id"] for r in grouped["W2"]] == ["30", "7"]
    assert [r["order_id"] for r in grouped["W1"]] == ["6"]


def test_filter_rows_by_date_keeps_only_target_date():
    from app.order.runner import _filter_rows_by_date

    target = dt.date(2026, 9, 7)
    rows = [
        {"order_id": "1", "pick_no": "W8", "date": target},
        {"order_id": "2", "pick_no": "W7", "date": dt.date(2026, 9, 6)},
        {"order_id": "3", "pick_no": "W3", "date": target},
        {"order_id": "4", "pick_no": "W1", "date": None},
    ]
    filtered = _filter_rows_by_date(rows, target)
    assert [r["order_id"] for r in filtered] == ["1", "3"]


def test_order_numbers_for_date_returns_descending_existing_numbers():
    from app.order.runner import _order_numbers_for_date

    rows_by_pick = {
        "W8": [{"order_id": "1", "date": dt.date(2026, 9, 7)}],
        "W3": [{"order_id": "2", "date": dt.date(2026, 9, 7)}],
        "W1": [{"order_id": "3", "date": dt.date(2026, 9, 7)}],
    }
    # 留空/0 表示全部
    assert _order_numbers_for_date(rows_by_pick, None) == [8, 3, 1]
    assert _order_numbers_for_date(rows_by_pick, 0) == [8, 3, 1]
    # 指定数量时只保留当天存在且不超过该编号的
    assert _order_numbers_for_date(rows_by_pick, 3) == [3, 1]
    # 没有订单时为空
    assert _order_numbers_for_date({}, None) == []


def test_api_list_waimai_orders_falls_back_to_page_size_50_on_exception():
    from app.order.runner import _api_list_waimai_orders

    calls: list[str] = []

    def api_get(path: str) -> dict:
        calls.append(path)
        if "pageSize=100" in path or "pageSize=200" in path:
            raise RuntimeError("large pageSize unsupported")
        return {
            "data": {
                "list": [{
                    "id": "1", "pickNo": "W1", "storeId": "1",
                    "created_at": "2026-09-07 10:00:00",
                }],
                "total": 1,
            }
        }

    rows = _api_list_waimai_orders(api_get, dt.date(2026, 9, 7))
    assert rows and rows[0]["pick_no"] == "W1"
    # 默认 200 失败 -> 回退 100 失败 -> 回退 50 成功
    assert len(calls) == 3
    assert "pageSize=50" in calls[2]


def test_prefetch_order_details_keeps_only_successes_in_order():
    from app.order.runner import _prefetch_order_details

    def api_get(path: str) -> dict:
        if "1001" in path:
            return {
                "data": {
                    "address": {"contact": "张三", "mobile": "13800000000",
                                "address": "浙江农林大学东湖校区"},
                    "goods": [{"name": "轻食（午餐）", "num": 1}],
                }
            }
        return {"data": {}}

    rows_by_pick = {
        "W1": [{"order_id": "1001", "store_id": "1"}],
        "W2": [{"order_id": "1002", "store_id": "1"}],
    }
    result = _prefetch_order_details(api_get, rows_by_pick, [1, 2], max_workers=2)
    assert set(result) == {1}
    assert result[1].name == "张三"


def test_api_list_waimai_orders_concurrent_pages_fetches_all():
    import re

    from app.order.runner import _api_list_waimai_orders

    calls: list[str] = []

    def api_get(path: str) -> dict:
        calls.append(path)
        match = re.search(r"pageNo=(\d+)", path)
        page_no = int(match.group(1)) if match else 1
        batch = []
        for i in range(10):
            idx = (page_no - 1) * 10 + i
            if idx < 25:
                batch.append({
                    "id": str(idx + 1),
                    "pickNo": f"W{idx + 1}",
                    "storeId": "1",
                    "created_at": "2026-09-07 10:00:00",
                })
        return {"data": {"list": batch, "total": 25}}

    rows = _api_list_waimai_orders(api_get, dt.date(2026, 9, 7), concurrent_pages=True)
    assert len(rows) == 25
    assert rows[0]["pick_no"] == "W1"
    assert rows[-1]["pick_no"] == "W25"
    assert any("pageNo=2" in call for call in calls)
    assert any("pageNo=3" in call for call in calls)


def test_split_refund_orders_categorises_by_state():
    """退款订单分类：state=8 已退款 / state=7 申请退款中，正常单保留。"""
    from app.order.runner import _filter_rows_by_date, _group_orders_by_pick, \
        _order_numbers_for_date, split_refund_orders

    rows = [
        {"pick_no": "W8", "date": dt.date(2026, 9, 7), "state": 8},
        {"pick_no": "W7", "date": dt.date(2026, 9, 7), "state": 7},
        {"pick_no": "W6", "date": dt.date(2026, 9, 7), "state": 6},
        {"pick_no": "W5", "date": dt.date(2026, 9, 7)},
    ]
    rpb = _group_orders_by_pick(_filter_rows_by_date(rows, dt.date(2026, 9, 7)))
    numbers = _order_numbers_for_date(rpb, None)
    normal, refunded, applied = split_refund_orders(rpb, numbers)
    assert normal == [6, 5]
    assert refunded == [8]
    assert applied == [7]


def test_parse_batch_keeps_refund_state():
    """列表接口解析保留 state 字段；缺失时按非退款容忍。"""
    from app.order.runner import _api_list_waimai_orders

    def api_get(path: str) -> dict:
        return {"data": {"list": [
            {"id": "1", "pickNo": "W8", "created_at": "2026-09-07 10:00:00", "state": 8},
            {"id": "2", "pickNo": "W7", "created_at": "2026-09-07 10:00:00", "state": 7},
            {"id": "3", "pickNo": "W6", "created_at": "2026-09-07 10:00:00", "state": 6},
            {"id": "4", "pickNo": "W5", "created_at": "2026-09-07 10:00:00"},
        ], "total": 4}}

    rows = _api_list_waimai_orders(api_get, dt.date(2026, 9, 7))
    by_pick = {r["pick_no"]: r for r in rows}
    assert by_pick["W8"]["state"] == 8
    assert by_pick["W7"]["state"] == 7
    assert by_pick["W6"]["state"] == 6
    assert by_pick["W5"].get("state") is None


def test_run_job_skips_refunded_orders_and_reports_summary(tmp_path, monkeypatch):
    """端到端：退款订单不写表，日志与返回值含两类退款汇总。"""
    import threading

    from openpyxl import load_workbook

    from app.order import runner as automod
    from app.order.runner import run_job
    from app.order.templates import write_order_template

    excel = tmp_path / "排单.xlsx"
    write_order_template(excel)
    # 地址记忆写到临时目录，既不读也不写本机真实记忆文件。
    monkeypatch.setenv("YIKOU_DATA_DIR", str(tmp_path / "userdata"))

    class FakeConfig:
        excel_path = str(excel)
        target_url = "https://example.com"
        phone_number = "13900000000"
        order_date = "2026-09-07"

    def api_get(path: str) -> dict:
        if "/channel/order?" in path and "pageNo=1" in path:
            return {"data": {"list": [
                {"id": "101", "pickNo": "W8", "storeId": "1",
                 "created_at": "2026-09-07 10:00:00", "state": 8},
                {"id": "102", "pickNo": "W7", "storeId": "1",
                 "created_at": "2026-09-07 10:00:00", "state": 7},
                {"id": "103", "pickNo": "W6", "storeId": "1",
                 "created_at": "2026-09-07 10:00:00", "state": 6},
            ], "total": 3}}
        if "/channel/order/103" in path:
            return {"data": {"id": "103", "pickNo": "W6",
                    "address": {"contact": "张三", "mobile": "13800000000",
                                "address": "浙江农林大学东湖校区"},
                    "goods": [{"name": "单点经济餐（午餐） x1", "num": 1}]}}
        return {"data": {}}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def login(self):
            pass

        def get_json(self, path):
            return api_get(path)

    orig_client = automod.AdminApiClient
    automod.AdminApiClient = FakeClient
    monkeypatch.setattr(automod, "load_aliases", lambda: {})
    monkeypatch.setattr(automod, "aliases_path", lambda: tmp_path / "address_aliases.json")
    monkeypatch.setattr(
        automod, "write_pending",
        lambda items, target_date: tmp_path / "pending_addresses.json",
    )
    logs: list[str] = []
    try:
        result = run_job(FakeConfig(), None, threading.Event(), lambda m: logs.append(m),
                         password="pw", order_decision_callback=lambda c, e: "skip",
                         save_decision_callback=lambda e: "cancel")
    finally:
        automod.AdminApiClient = orig_client

    assert result["processed"] == 1  # 只有 W6
    assert result["found"] == 1
    assert result["refunded"] == [8]
    assert result["refund_applied"] == [7]
    full_log = "\n".join(logs)
    assert "退款成功（已退款，不排单）：W8" in full_log
    assert "还在申请退款（待审批，不排单）：W7" in full_log

    wb = load_workbook(excel)
    cells = [cell.value for ws in wb.worksheets for row in ws.iter_rows() for cell in row]
    wb.close()
    assert "W6" in cells
    assert "W7" not in cells
    assert "W8" not in cells


def test_run_job_writes_pending_addresses_after_certain_orders(tmp_path, monkeypatch):
    """确定点先写，已知校区异常写表尾，未知校区写待确认专表。"""
    import json
    import threading

    from openpyxl import load_workbook

    from app.order import runner as automod
    from app.order.runner import run_job
    from app.order.templates import write_order_template

    today = dt.date.today()
    date_text = today.isoformat()
    excel = tmp_path / "排单.xlsx"
    report = tmp_path / "pending_addresses.json"
    write_order_template(excel)
    # 地址记忆写到临时目录，既不读也不写本机真实记忆文件。
    monkeypatch.setenv("YIKOU_DATA_DIR", str(tmp_path / "userdata"))

    class FakeConfig:
        excel_path = str(excel)
        target_url = "https://example.com"
        phone_number = "13900000000"
        order_date = date_text

    addresses = {
        "3": "浙江农林大学东湖校区 A5 506",
        "2": "浙江农林大学东湖校区 B2号楼 b1-2外卖柜",
        "1": "完全陌生地址",
    }

    def api_get(path: str) -> dict:
        if "/channel/order?" in path and "pageNo=1" in path:
            return {"data": {"list": [
                {"id": oid, "pickNo": f"W{oid}", "storeId": "1",
                 "created_at": f"{date_text} 10:00:00", "state": 6}
                for oid in ("3", "2", "1")
            ], "total": 3}}
        for oid, address in addresses.items():
            if f"/channel/order/{oid}" in path:
                return {"data": {
                    "id": oid,
                    "address": {"contact": f"顾客{oid}", "mobile": "13800000000",
                                "address": address},
                    "goods": [{"name": "单点经济餐（午餐）", "num": 1}],
                }}
        return {"data": {}}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def login(self):
            pass

        def get_json(self, path):
            return api_get(path)

    monkeypatch.setattr(automod, "AdminApiClient", FakeClient)
    monkeypatch.setattr(automod, "load_aliases", lambda: {})
    monkeypatch.setattr(automod, "aliases_path", lambda: tmp_path / "address_aliases.json")
    monkeypatch.setattr(
        automod, "write_pending",
        lambda items, target_date: report.write_text(
            json.dumps({"target_date": str(target_date), "items": items}, ensure_ascii=False),
            encoding="utf-8",
        ) or report,
    )

    result = run_job(FakeConfig(), None, threading.Event(), password="pw")

    assert result["processed"] == 3
    assert result["found"] == 3
    assert result["address_pending"] == 2
    assert result["address_pending_orders"] == ["W2", "W1"]

    wb = load_workbook(excel)
    weekday = automod.WEEKDAYS[(today.weekday() + 1) % 7]
    day_sheet = wb[weekday]
    assert [day_sheet["A3"].value, day_sheet["C3"].value] == ["W3", "A5"]
    assert [day_sheet["A4"].value, day_sheet["C4"].value] == ["W2", addresses["2"]]
    assert [day_sheet["N3"].value, day_sheet["N4"].value] == ["W3", "W2"]
    campus = wb["东湖中餐"]
    assert [campus["A3"].value, campus["C3"].value] == ["W3", "A5"]
    assert [campus["A4"].value, campus["C4"].value] == ["W2", addresses["2"]]
    review = wb["待确认地址"]
    assert [review["A2"].value, review["C2"].value] == ["W1", addresses["1"]]
    wb.close()

    items = json.loads(report.read_text(encoding="utf-8"))["items"]
    assert [item["order_numbers"] for item in items] == [["W2"], ["W1"]]


def test_run_job_clears_weekday_sheet_before_writing(tmp_path, monkeypatch):
    """周表写前先清空：上一轮的行不能残留，其它周表保持原样（2026-11 需求）。"""
    import json
    import threading

    from openpyxl import load_workbook

    from app.order import runner as automod
    from app.order.excel_io import _weekday_sheet_name
    from app.order.runner import run_job
    from app.order.templates import write_order_template

    today = dt.date.today()
    date_text = today.isoformat()
    excel = tmp_path / "排单.xlsx"
    report = tmp_path / "pending_addresses.json"
    write_order_template(excel)
    # 地址记忆写到临时目录，既不读也不写本机真实记忆文件。
    monkeypatch.setenv("YIKOU_DATA_DIR", str(tmp_path / "userdata"))

    target_day = _weekday_sheet_name(today)
    other_day = next(day for day in automod.WEEKDAYS if day != target_day)
    wb = load_workbook(excel)
    stale = wb[target_day]
    stale.append(["OLD-A", "上一轮的人", "大西", "13800000000", "经济", 1])
    stale.append(["OLD-B", "上一轮的人2", "A5", "13900000000", "经济", 1])
    wb[other_day].append(["KEEP", "别的周表", "小", "13700000000", "经济", 1])
    wb.save(excel)
    wb.close()

    class FakeConfig:
        excel_path = str(excel)
        target_url = "https://example.com"
        phone_number = "13900000000"
        order_date = date_text

    addresses = {
        "2": "浙江农林大学东湖校区 A5 506",
        "1": "浙江农林大学东湖校区 B2号楼 b1-2外卖柜",
    }

    def api_get(path: str) -> dict:
        if "/channel/order?" in path and "pageNo=1" in path:
            return {"data": {"list": [
                {"id": oid, "pickNo": f"W{oid}", "storeId": "1",
                 "created_at": f"{date_text} 10:00:00", "state": 6}
                for oid in ("2", "1")
            ], "total": 2}}
        for oid, address in addresses.items():
            if f"/channel/order/{oid}" in path:
                return {"data": {
                    "id": oid,
                    "address": {"contact": f"顾客{oid}", "mobile": "13800000000",
                                "address": address},
                    "goods": [{"name": "单点经济餐（午餐）", "num": 1}],
                }}
        return {"data": {}}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def login(self):
            pass

        def get_json(self, path):
            return api_get(path)

    monkeypatch.setattr(automod, "AdminApiClient", FakeClient)
    monkeypatch.setattr(automod, "load_aliases", lambda: {})
    monkeypatch.setattr(automod, "aliases_path", lambda: tmp_path / "address_aliases.json")
    monkeypatch.setattr(
        automod, "write_pending",
        lambda items, target_date: report.write_text(
            json.dumps({"target_date": str(target_date), "items": items}, ensure_ascii=False),
            encoding="utf-8",
        ) or report,
    )

    result = run_job(FakeConfig(), None, threading.Event(), password="pw")
    assert result["processed"] == 2
    assert result["found"] == 2

    wb = load_workbook(excel)
    day_sheet = wb[target_day]
    written = [day_sheet.cell(row, 1).value for row in range(3, day_sheet.max_row + 1)
               if day_sheet.cell(row, 1).value not in (None, "")]
    assert sorted(written) == ["W1", "W2"]          # 只剩本轮写入的行
    assert all(value not in {"OLD-A", "OLD-B"} for value in written)
    assert day_sheet.cell(1, 1).value == "中餐"      # 标题保留
    assert day_sheet.cell(2, 1).value == "订单"      # 表头保留
    other_sheet = wb[other_day]
    kept = [other_sheet.cell(row, 1).value for row in range(1, other_sheet.max_row + 1)]
    assert "KEEP" in kept                            # 别的周表没被清
    wb.close()


def test_run_job_manual_pending_address_override_and_sort(tmp_path, monkeypatch):
    """待确认地址可在写表前手动填写；填写后视为确定点并参与地址排序。"""
    import json
    import threading

    from openpyxl import load_workbook

    from app.order import runner as automod
    from app.order.runner import run_job
    from app.order.templates import write_order_template

    today = dt.date.today()
    date_text = today.isoformat()
    excel = tmp_path / "排单.xlsx"
    report = tmp_path / "pending_addresses.json"
    write_order_template(excel)
    # 地址记忆写到临时目录，既不读也不写本机真实记忆文件。
    monkeypatch.setenv("YIKOU_DATA_DIR", str(tmp_path / "userdata"))

    class FakeConfig:
        excel_path = str(excel)
        target_url = "https://example.com"
        phone_number = "13900000000"
        order_date = date_text

    addresses = {
        "3": "浙江农林大学东湖校区 D2",
        "2": "浙江农林大学东湖校区 5号教学楼-南门",
        "1": "完全陌生地址",
    }

    def api_get(path: str) -> dict:
        if "/channel/order?" in path and "pageNo=1" in path:
            return {"data": {"list": [
                {"id": oid, "pickNo": f"W{oid}", "storeId": "1",
                 "created_at": f"{date_text} 10:00:00", "state": 6}
                for oid in ("3", "2", "1")
            ], "total": 3}}
        for oid, address in addresses.items():
            if f"/channel/order/{oid}" in path:
                return {"data": {
                    "id": oid,
                    "address": {"contact": f"顾客{oid}", "mobile": "13800000000",
                                "address": address},
                    "goods": [{"name": "单点经济餐（午餐）", "num": 1}],
                }}
        return {"data": {}}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def login(self):
            pass

        def get_json(self, path):
            return api_get(path)

    seen_items: list[dict] = []

    def callback(items):
        seen_items.extend(items)
        raw = addresses["2"]
        return {raw: "A5"}

    monkeypatch.setattr(automod, "AdminApiClient", FakeClient)
    monkeypatch.setattr(automod, "load_aliases", lambda: {})
    monkeypatch.setattr(automod, "aliases_path", lambda: tmp_path / "address_aliases.json")
    monkeypatch.setattr(
        automod, "write_pending",
        lambda items, target_date: report.write_text(
            json.dumps({"target_date": str(target_date), "items": items}, ensure_ascii=False),
            encoding="utf-8",
        ) or report,
    )

    logs: list[str] = []
    result = run_job(FakeConfig(), None, threading.Event(), lambda m: logs.append(m),
                     password="pw", pending_address_callback=callback)

    assert result["processed"] == 3
    assert result["found"] == 3
    assert result["address_pending"] == 1
    assert result["address_pending_orders"] == ["W1"]
    assert [item["order_numbers"] for item in seen_items] == [["W2"], ["W1"]] or [
        item["order_numbers"] for item in seen_items] == [["W1"], ["W2"]]

    wb = load_workbook(excel)
    campus = wb["东湖中餐"]
    rows = [(campus.cell(r, 1).value, campus.cell(r, 3).value)
            for r in range(3, campus.max_row + 1) if campus.cell(r, 1).value]
    assert rows == [("W2", "A5"), ("W3", "D2")], rows
    review = wb["待确认地址"]
    assert [review["A2"].value, review["C2"].value] == ["W1", addresses["1"]]
    wb.close()

    assert any("已按手动填写修正 1 个订单" in line for line in logs)
    assert any(f"{addresses['2']} → A5" in line for line in logs)
    items = json.loads(report.read_text(encoding="utf-8"))["items"]
    assert [item["order_numbers"] for item in items] == [["W1"]]



def test_pending_report_deduplicates_address_and_keeps_all_orders():
    from app.order.runner import _pending_report_items, _prepare_order_address

    raw = "浙江农林大学东湖校区 B1号楼 b2宿舍楼"
    orders = [
        OrderInfo(order_no="W2", address=raw, delivery_address=raw),
        OrderInfo(order_no="W1", address=raw, delivery_address=raw),
    ]
    for order in orders:
        _prepare_order_address(order, {})

    items = _pending_report_items(orders)
    assert len(items) == 1
    assert items[0]["order_numbers"] == ["W2", "W1"]
    assert items[0]["raw_address"] == raw
    assert items[0]["confidence"] == "medium"


def test_historical_pending_order_is_appended_after_certain_order():
    from app.order.runner import _prepare_order_address, _write_order

    workbook = Workbook()
    meal = MealInfo(total_meals=1, grade="经济", meal_type="午餐")
    certain = OrderInfo(
        order_no="W2", name="正常", phone="13800000000",
        address="浙江农林大学东湖校区 A5 506",
        delivery_address="浙江农林大学东湖校区 A5 506",
    )
    pending = OrderInfo(
        order_no="W1", name="待确认", phone="13800000001",
        address="浙江农林大学东湖校区 B1号楼 b2宿舍楼",
        delivery_address="浙江农林大学东湖校区 B1号楼 b2宿舍楼",
    )
    _prepare_order_address(certain, {})
    _prepare_order_address(pending, {})
    pending.address = pending.delivery_address
    target = dt.date(2026, 9, 3)

    _write_order(workbook, certain, meal, "午餐", target_date=target,
                 today=dt.date(2026, 9, 4))
    _write_order(workbook, pending, meal, "午餐", target_date=target,
                 today=dt.date(2026, 9, 4))

    sheet = workbook["2026年9月3日 周四"]
    assert [sheet["A2"].value, sheet["C2"].value] == ["W2", "A5"]
    assert [sheet["A3"].value, sheet["C3"].value] == [
        "W1", pending.delivery_address,
    ]


def _build_sheet(ws, addresses, campus_title):
    ws.title = campus_title
    ws.append(["标题", None])
    ws.append(["订单", "姓名", "地址", "电话", "周一"])
    for i, addr in enumerate(addresses, 1):
        ws.append([f"W{i}", f"姓名{i}", addr, f"13{i:09d}", 1])
    return ws


def _col_c(ws):
    return [ws.cell(row=r, column=3).value for r in range(3, ws.max_row + 1)
            if ws.cell(row=r, column=1).value not in (None, "")]


def test_sort_donghu_sub_sheet_order():
    from openpyxl import Workbook
    from app.order.parsing import sort_campus_sub_sheets

    wb = Workbook()
    ws = wb.active
    _build_sheet(ws, ["D2", "b6", "大西", "小", "小西", "A1", "浙江省杭州市临安区浙江农林大学(东湖校区) 其他", "C9"], "东湖中餐")
    sort_campus_sub_sheets(wb)
    assert _col_c(ws) == ["大西", "小", "小西", "A1", "b6", "C9", "D2", "浙江省杭州市临安区浙江农林大学(东湖校区) 其他"]


def test_sort_yijin_sub_sheet_order():
    from openpyxl import Workbook
    from app.order.parsing import sort_campus_sub_sheets

    wb = Workbook()
    ws = wb.active
    _build_sheet(ws, ["外卖柜", "校门口", "浙江省杭州市临安区浙江农林大学联建公寓 E2"], "衣锦中餐")
    sort_campus_sub_sheets(wb)
    assert _col_c(ws) == ["校门口", "外卖柜", "浙江省杭州市临安区浙江农林大学联建公寓 E2"]


def test_sort_yixue_sub_sheet_order():
    from openpyxl import Workbook
    from app.order.parsing import sort_campus_sub_sheets

    wb = Workbook()
    ws = wb.active
    _build_sheet(ws, ["医 8号", "医 3号", "医 10号", "医5号", "5号楼", "未识别点"], "医学院中餐")
    sort_campus_sub_sheets(wb)
    # 医 N号按数字升序在前（兼容旧写法 医N号），之后其他地址保持原相对顺序
    assert _col_c(ws)[:5] == ["医 3号", "医5号", "医 8号", "医 10号", "5号楼"]


def test_sort_leaves_weekday_sheet_untouched():
    from openpyxl import Workbook
    from app.order.parsing import sort_campus_sub_sheets

    wb = Workbook()
    ws = wb.active
    ws.title = "周一"
    _build_sheet(ws, ["D2", "A1"], "周一")  # 周一表不参与排序
    ws2 = wb.create_sheet("东湖晚餐")
    _build_sheet(ws2, ["D2", "A1"], "东湖晚餐")
    sort_campus_sub_sheets(wb)
    assert _col_c(ws) == ["D2", "A1"]
    assert _col_c(ws2) == ["A1", "D2"]


def test_clear_campus_sub_sheets_keeps_headers():
    from openpyxl import Workbook
    from app.order.parsing import clear_campus_sub_sheets

    wb = Workbook()
    ws = wb.active
    ws.title = "东湖中餐"
    ws.merge_cells("A1:N1")
    ws["A1"] = "东湖中餐"
    headers = ["订单", "姓名", "地址", "电话", "周一", "周二", "周三", "周四", "周五", "周六", "周日", "类型", "餐种", "餐次"]
    ws.append(headers)
    ws.append(["W1", "张三", "大西", "138", 1, None, None, None, None, None, None, "中餐", "经济", 1])
    ws.append(["W2", "李四", "A5", "139", 1, None, None, None, None, None, None, "中餐", "经济", 1])
    ws2 = wb.create_sheet("周一")
    ws2.merge_cells("A1:F1")
    ws2["A1"] = "中餐"
    ws2.append(["订单", "姓名", "地址", "电话", "餐种", "餐次"])
    ws2.append(["W1", "张三", "大西", "138", "经济", 1])

    cleared = clear_campus_sub_sheets(wb)
    assert cleared == ["东湖中餐"]
    # 第1行标题、第2行表头不变
    assert ws["A1"].value == "东湖中餐"
    assert ws.cell(2, 1).value == "订单"
    assert ws.cell(2, 3).value == "地址"
    # 第3行起全部清空
    assert ws.cell(3, 1).value is None
    assert ws.cell(3, 3).value is None
    assert ws.cell(4, 1).value is None
    # 周表不动
    assert ws2.cell(3, 1).value == "W1"


def test_clear_campus_sub_sheets_empty_sheet_not_reported():
    from openpyxl import Workbook
    from app.order.parsing import clear_campus_sub_sheets

    wb = Workbook()
    ws = wb.active
    ws.title = "医学院中餐"
    ws.merge_cells("A1:N1")
    ws["A1"] = "医学院中餐"
    ws.append(["订单", "姓名", "地址", "电话"])
    assert clear_campus_sub_sheets(wb) == []


def test_clear_weekday_sheet_clears_only_the_next_weekday():
    """周表每次写前清空：只清本次要写的那张（次日周几），标题/表头保留。"""
    from openpyxl import Workbook
    from app.order.excel_io import clear_weekday_sheet

    wb = Workbook()
    ws = wb.active
    ws.title = "周一"
    ws.merge_cells("A1:F1")
    ws["A1"] = "中餐"
    ws.append(["订单", "姓名", "地址", "电话", "餐种", "餐次"])
    ws.append(["W1", "张三", "大西", "138", "经济", 1])
    ws.append(["W2", "李四", "A5", "139", "经济", 1])
    other = wb.create_sheet("周二")
    other.append(["中餐"])
    other.append(["订单"])
    other.append(["KEEP", "留在别的周表", "小", "137", "经济", 1])

    cleared = clear_weekday_sheet(wb, today=dt.date(2026, 11, 29))  # 周日 → 写「周一」
    assert cleared == ["周一"]
    assert ws.max_row == 2                    # 旧数据行整行删除，尾部收缩
    assert ws["A1"].value == "中餐"          # 三区块标题不动
    assert ws.cell(2, 1).value == "订单"      # 表头不动
    assert ws.cell(3, 1).value is None
    assert ws.cell(4, 1).value is None
    assert other.cell(3, 1).value == "KEEP"   # 别的周表不动


def test_clear_weekday_sheet_empty_or_missing_is_noop():
    from openpyxl import Workbook
    from app.order.excel_io import clear_weekday_sheet

    wb = Workbook()
    ws = wb.active
    ws.title = "周一"
    ws.append(["中餐"])                       # 只有标题、没有数据
    assert clear_weekday_sheet(wb, today=dt.date(2026, 11, 29)) == []   # 周一 表
    assert clear_weekday_sheet(wb, today=dt.date(2026, 11, 30)) == []   # 周二 表不存在


def test_sort_handles_gap_rows_and_compacts():
    """回归：数据区中间有空行、数据在后时，排序必须扫描全表并压缩。"""
    from openpyxl import Workbook
    from app.order.parsing import sort_campus_sub_sheets

    wb = Workbook()
    ws = wb.active
    ws.title = "东湖中餐"
    ws.append(["东湖中餐"])
    ws.append(["订单", "姓名", "地址", "电话", "周一"])
    for _ in range(5):
        ws.append([None] * 5)  # 中间空行
    for i, addr in enumerate(["D2", "大西", "B2"], 1):
        ws.append([f"W{i}", f"n{i}", addr, "1", 1])

    assert sort_campus_sub_sheets(wb) == ["东湖中餐"]
    got = [(ws.cell(r, 1).value, ws.cell(r, 3).value)
           for r in range(3, ws.max_row + 1) if ws.cell(r, 1).value not in (None, "")]
    assert got == [("W2", "大西"), ("W3", "B2"), ("W1", "D2")]
    # 尾部无残留重复行
    assert ws.cell(6, 1).value is None


def test_clear_deletes_rows_and_shrinks_sheet():
    """回归：清空必须真删行，max_row 收缩，新数据从第3行起写。"""
    from openpyxl import Workbook
    from app.order.parsing import clear_campus_sub_sheets

    wb = Workbook()
    ws = wb.active
    ws.title = "东湖晚餐"
    ws.append(["东湖晚餐"])
    ws.append(["订单", "姓名", "地址", "电话", "周一"])
    for i in range(3):
        ws.append([f"W{i}", "n", "大西", "1", 1])

    assert clear_campus_sub_sheets(wb) == ["东湖晚餐"]
    assert ws.max_row == 2
    assert ws["A1"].value == "东湖晚餐"
    assert ws.cell(2, 1).value == "订单"


# ----------------------------------------------------------------------
# 改动前完全未被引用的两个纯函数
# ----------------------------------------------------------------------
def test_split_text_and_number_separates_letters_from_digits():
    """把「地址/楼号」拆成（非数字部分, 数字部分）—— 排序键要用。"""
    from app.order.parsing import split_text_and_number

    assert split_text_and_number("b2") == ("b", "2")
    assert split_text_and_number("A10号楼") == ("A号楼", "10")   # 数字全部抽走
    assert split_text_and_number("医 3号") == ("医 号", "3")
    assert split_text_and_number("123") == ("", "123")
    assert split_text_and_number("纯文字") == ("纯文字", "")


def test_split_text_and_number_handles_empty_input():
    from app.order.parsing import split_text_and_number

    assert split_text_and_number(None) == ("", "")
    assert split_text_and_number("") == ("", "")
    assert split_text_and_number("   ") == ("", "")


def test_get_weekday_fill_value_marks_tomorrow():
    """协作者的通讯记号写的是**运行日的次日**周几（周日跑 → 周一）。"""
    import datetime as dt

    from app.order.parsing import get_weekday_fill_value

    names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    for offset in range(7):
        day = dt.datetime(2026, 9, 14) + dt.timedelta(days=offset)   # 9.14 是周一
        marks = get_weekday_fill_value(day)
        assert set(marks) == set(names), "七个键必须都在（未命中的写空串）"
        marked = [name for name, value in marks.items() if value == 1]
        assert marked == [names[(day.weekday() + 1) % 7]]


def test_get_weekday_fill_value_uses_exactly_one_marker():
    import datetime as dt

    from app.order.parsing import get_weekday_fill_value

    marks = get_weekday_fill_value(dt.datetime(2026, 9, 20, 23, 59))  # 周日深夜
    assert marks["周一"] == 1
    assert [v for k, v in marks.items() if k != "周一"] == [""] * 6


# ----------------------------------------------------------------------
# 地址记忆（2026-12）：同一人 + 相同存柜方式 + 相同原始地址第二次不再弹窗
# ----------------------------------------------------------------------
def _memory_config(excel, date_text):
    """run_job 用的最小配置对象（只需要订单日期与排单表路径）。"""

    class FakeConfig:
        excel_path = str(excel)
        target_url = "https://example.com"
        phone_number = "13900000000"
        order_date = date_text

    return FakeConfig()


def _memory_api_get(orders, date_text):
    """orders: {订单号: (姓名, 手机号, 地址)}；返回列表+详情接口的假实现。"""

    def api_get(path: str) -> dict:
        if "/channel/order?" in path and "pageNo=1" in path:
            return {"data": {"list": [
                {"id": oid, "pickNo": f"W{oid}", "storeId": "1",
                 "created_at": f"{date_text} 10:00:00", "state": 6}
                for oid in orders
            ], "total": len(orders)}}
        for oid, (name, phone, address) in orders.items():
            if f"/channel/order/{oid}" in path:
                return {"data": {
                    "id": oid,
                    "address": {"contact": name, "mobile": phone, "address": address},
                    "goods": [{"name": "单点经济餐（午餐）", "num": 1}],
                }}
        return {"data": {}}

    return api_get


def _install_run_job_fakes(monkeypatch, tmp_path, api_get):
    """把 run_job 的外部依赖换成纯本地假实现：接口客户端、别名表、报告与数据目录。"""
    from app.order import runner as automod

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def login(self):
            pass

        def get_json(self, path):
            return api_get(path)

    monkeypatch.setattr(automod, "AdminApiClient", FakeClient)
    monkeypatch.setattr(automod, "load_aliases", lambda: {})
    monkeypatch.setattr(automod, "aliases_path", lambda: tmp_path / "address_aliases.json")
    monkeypatch.setattr(
        automod, "write_pending",
        lambda items, target_date: tmp_path / "pending_addresses.json",
    )
    # 地址记忆写到临时目录，测试既不读也不写本机真实记忆文件。
    monkeypatch.setenv("YIKOU_DATA_DIR", str(tmp_path / "userdata"))


def _seed_memory(name, phone, raw_address, point, campus=""):
    """按订单解析结果的形状直接写一条记忆（模拟上一次手动填写已成功）。"""
    from app.order.address_memory import remember

    order = OrderInfo(order_no="W0", name=name, phone=phone,
                      delivery_address=raw_address, metadata={"product_note": ""})
    remember(order=order, point=point, campus=campus)


def test_run_job_all_memory_hits_skip_pending_dialog(tmp_path, monkeypatch):
    """全部地址都能按记忆自动填写：一次都不弹窗，直接按记忆点位写表。"""
    import threading

    from openpyxl import load_workbook

    from app.order.runner import run_job
    from app.order.templates import write_order_template

    date_text = dt.date.today().isoformat()
    excel = tmp_path / "排单.xlsx"
    write_order_template(excel)
    raw = "浙江农林大学东湖校区 5号教学楼-南门"
    orders = {"2": ("顾客2", "13800000000", raw)}
    _install_run_job_fakes(monkeypatch, tmp_path, _memory_api_get(orders, date_text))
    _seed_memory("顾客2", "13800000000", raw, "A5", "东湖")

    dialog_calls: list[list[dict]] = []

    def callback(items):
        dialog_calls.append(items)
        return {}

    logs: list[str] = []
    result = run_job(_memory_config(excel, date_text), None, threading.Event(),
                     logs.append, password="pw", pending_address_callback=callback)

    assert dialog_calls == []          # 全部命中：弹窗回调一次都不触发
    assert result["processed"] == 1
    assert result["found"] == 1
    assert result["address_pending"] == 0
    full_log = "\n".join(logs)
    assert f"W2 命中地址记忆：{raw} → A5" in full_log
    assert "地址记忆命中 1 单（自动填写；可在「订单处理更多工具 → 地址记忆」删除）" in full_log

    wb = load_workbook(excel)
    campus = wb["东湖中餐"]
    assert [campus["A3"].value, campus["C3"].value] == ["W2", "A5"]
    wb.close()


def test_run_job_partial_memory_hit_only_asks_remaining(tmp_path, monkeypatch):
    """只有真正没记忆的订单才交给弹窗回调；命中的那单直接按记忆写表。"""
    import threading

    from openpyxl import load_workbook

    from app.order.runner import run_job
    from app.order.templates import write_order_template

    date_text = dt.date.today().isoformat()
    excel = tmp_path / "排单.xlsx"
    write_order_template(excel)
    hit_raw = "浙江农林大学东湖校区 5号教学楼-南门"
    miss_raw = "浙江农林大学东湖校区 B2号楼 b1-2外卖柜"
    orders = {
        "2": ("顾客2", "13800000000", hit_raw),
        "1": ("顾客1", "13800000001", miss_raw),
    }
    _install_run_job_fakes(monkeypatch, tmp_path, _memory_api_get(orders, date_text))
    _seed_memory("顾客2", "13800000000", hit_raw, "A5", "东湖")

    seen_items: list[list[dict]] = []

    def callback(items):
        seen_items.append(items)
        return {}

    logs: list[str] = []
    result = run_job(_memory_config(excel, date_text), None, threading.Event(),
                     logs.append, password="pw", pending_address_callback=callback)

    assert result["processed"] == 2
    assert result["found"] == 2
    assert result["address_pending"] == 1
    assert result["address_pending_orders"] == ["W1"]
    # 弹窗只收到没记忆的 W1，命中记忆的 W2 不出现。
    assert [item["order_numbers"] for item in seen_items[0]] == [["W1"]]
    full_log = "\n".join(logs)
    assert f"W2 命中地址记忆：{hit_raw} → A5" in full_log
    assert "W1 命中地址记忆" not in full_log

    wb = load_workbook(excel)
    campus = wb["东湖中餐"]
    rows = [(campus.cell(row, 1).value, campus.cell(row, 3).value)
            for row in range(3, campus.max_row + 1) if campus.cell(row, 1).value]
    assert rows == [("W2", "A5"), ("W1", miss_raw)]
    wb.close()


def test_run_job_manual_fill_is_remembered_for_next_run(tmp_path, monkeypatch):
    """弹窗里手动填写成功后写入记忆；同样的单跑第二次不再弹窗。"""
    import threading

    from app.order.address_memory import records_for_api
    from app.order.runner import run_job
    from app.order.templates import write_order_template

    date_text = dt.date.today().isoformat()
    excel = tmp_path / "排单.xlsx"
    write_order_template(excel)
    raw = "浙江农林大学东湖校区 5号教学楼-南门"
    orders = {"1": ("顾客1", "13800000000", raw)}
    _install_run_job_fakes(monkeypatch, tmp_path, _memory_api_get(orders, date_text))

    first_seen: list[dict] = []

    def first_callback(items):
        first_seen.extend(items)
        return {raw: "A5"}

    first_logs: list[str] = []
    first = run_job(_memory_config(excel, date_text), None, threading.Event(),
                    first_logs.append, password="pw",
                    pending_address_callback=first_callback)
    assert [item["order_numbers"] for item in first_seen] == [["W1"]]
    assert first["address_pending"] == 0
    assert first["found"] == 1
    # 手填成功立即入记忆：校区用写表时的 base，点位就是填写的最终地址。
    records = records_for_api()
    assert len(records) == 1
    assert (records[0]["person"], records[0]["person_label"]) == ("13800000000", "138****0000")
    assert (records[0]["point"], records[0]["campus"], records[0]["hits"]) == ("A5", "东湖", 1)

    # 第二次处理同样的订单：直接命中记忆，不再弹窗。
    second_calls: list[list[dict]] = []

    def second_callback(items):
        second_calls.append(items)
        return {}

    second_logs: list[str] = []
    second = run_job(_memory_config(excel, date_text), None, threading.Event(),
                     second_logs.append, password="pw",
                     pending_address_callback=second_callback)
    assert second_calls == []
    assert second["address_pending"] == 0
    assert second["found"] == 1
    assert any(f"W1 命中地址记忆：{raw} → A5" in line for line in second_logs)


def test_run_job_invalid_memory_value_falls_back_to_dialog(tmp_path, monkeypatch):
    """记忆里的点位判不出校区时视为无效记忆，仍把订单交回弹窗人工填写。"""
    import threading

    from openpyxl import load_workbook

    from app.order.runner import run_job
    from app.order.templates import write_order_template

    date_text = dt.date.today().isoformat()
    excel = tmp_path / "排单.xlsx"
    write_order_template(excel)
    raw = "完全陌生地址"
    orders = {"1": ("顾客1", "13700000000", raw)}
    _install_run_job_fakes(monkeypatch, tmp_path, _memory_api_get(orders, date_text))
    # 陌生人订单没有校区信息，记忆里只存了点位、算不出子表 → 无效记忆。
    _seed_memory("顾客1", "13700000000", raw, "学三", "")

    seen_items: list[list[dict]] = []

    def callback(items):
        seen_items.append(items)
        return {}

    logs: list[str] = []
    result = run_job(_memory_config(excel, date_text), None, threading.Event(),
                     logs.append, password="pw", pending_address_callback=callback)

    assert result["address_pending"] == 1
    assert result["address_pending_orders"] == ["W1"]
    assert [item["order_numbers"] for item in seen_items[0]] == [["W1"]]
    assert any("记忆无效，请重新填写" in line for line in logs)

    wb = load_workbook(excel)
    review = wb["待确认地址"]
    assert [review["A2"].value, review["C2"].value] == ["W1", raw]
    wb.close()
