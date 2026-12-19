"""``app.core.config`` 规整函数 + ``sss_import.normalise_phone`` 的行为回归锁。

这些是**纯函数**，却是「配置正确性」和「谁能收到订单」的守门人：

* ``normalize_wps_*`` 决定程序到底读写哪几张云端表 —— 规整错了就会写到错误的
  表格；``normalize_wps_tables`` 末尾会**丢掉没有 file_id 的条目**，这决定了
  哪些子表参与同步。
* ``normalize_wps_address_order`` 里**显式空列表是有效值**（= 该表按地址升序），
  文档明确记着踩过「空即忽略」的坑。
* ``normalise_phone`` 决定手机号能否通过校验，进而决定某个客户会不会被下单。

改动前 ``tests/`` 里没有任何一处直接调用过这些函数（只有 ``AppConfig`` 被用过），
因此本文件全是新增断言，**不改动任何产品代码**。
"""
from __future__ import annotations

import pytest

from app.core.config import (DEFAULT_ADDRESS_ORDER, MAX_SPLIT_RATIO,
                        MIN_SPLIT_RATIO, WPS_LOCAL_SHEETS, clamp_split_ratio,
                        default_wps_address_order, default_wps_tables,
                        normalize_wps_address_order, normalize_wps_tables)
from app.ordering.cloud_import import address_group, normalise_phone, should_skip_address

FALLBACK_RATIO = 0.38


# ----------------------------------------------------------------------
# 默认值必须是「副本」：共享可变对象会让一处修改污染全局
# ----------------------------------------------------------------------
def test_default_tables_return_independent_copies():
    first = default_wps_tables()
    second = default_wps_tables()
    first["东湖中餐"]["file_id"] = "篡改"
    first["新表"] = {"file_id": "X"}

    assert second["东湖中餐"]["file_id"] != "篡改"
    assert "新表" not in second
    # 也不能污染模块级常量本身
    assert default_wps_tables()["东湖中餐"]["file_id"] != "篡改"


def test_default_address_order_returns_independent_lists():
    first = default_wps_address_order()
    second = default_wps_address_order()
    first["东湖中餐"].append("注入的地址")
    first["医学院中餐"].append("注入的地址")

    assert "注入的地址" not in second["东湖中餐"]
    assert second["医学院中餐"] == []
    assert "注入的地址" not in DEFAULT_ADDRESS_ORDER["东湖中餐"]


def test_hangdian_lunch_has_a_cloud_table_and_a_default_address_order():
    """杭电信工：午餐登记了协作者云端表；晚餐还没开放，只留地址顺序。"""
    tables = default_wps_tables()
    assert tables["杭电午餐"]["name"] == "杭电午餐9月.xlsx"
    assert tables["杭电午餐"]["file_id"] == "bDV7kDE3nxMmpbLBEXvL1xeYd5SMMSTRn"
    assert "杭电晚餐" not in tables
    assert tables["东湖中餐"]["name"] == "东湖午餐9月.xlsx"
    assert tables["衣锦中餐"]["name"] == "校门口午餐9月.xlsx"

    order = default_wps_address_order()
    assert order["杭电午餐"] == ["北门", "东门", "西区"]
    assert order["杭电晚餐"] == ["北门", "东门", "西区"]


# ----------------------------------------------------------------------
# normalize_wps_tables：决定「同步哪几张表」与「映射名称 + file_id」
# ----------------------------------------------------------------------
def test_normalize_wps_tables_falls_back_to_base_for_non_dict():
    result = normalize_wps_tables(None)
    assert result == default_wps_tables()
    assert normalize_wps_tables("不是字典") == default_wps_tables()
    assert normalize_wps_tables([1, 2, 3]) == default_wps_tables()


def test_normalize_wps_tables_accepts_plain_string_entry_and_drops_old_name():
    result = normalize_wps_tables({"东湖中餐": "  NEW_ID  "})
    assert result["东湖中餐"]["file_id"] == "NEW_ID"
    # 换了 file_id 旧名称不再可信 → 清空，界面提示重新选择。
    assert result["东湖中餐"]["name"] == ""


def test_normalize_wps_tables_accepts_dict_entry_with_name_and_drive_id():
    result = normalize_wps_tables({
        "东湖中餐": {"name": " 东湖午餐12月.xlsx ", "file_id": " F1 ", "drive_id": "D1"},
    })
    assert result["东湖中餐"] == {
        "name": "东湖午餐12月.xlsx", "file_id": "F1", "drive_id": "D1",
    }


def test_normalize_wps_tables_explicit_blank_clears_mapping():
    base = {"东湖中餐": {"name": "旧.xlsx", "file_id": "BASE_ID", "drive_id": "D"}}
    for blank in ("", "   ", None, {}, {"file_id": ""}, {"name": "", "file_id": ""}):
        result = normalize_wps_tables({"东湖中餐": blank}, base=base)
        assert "东湖中餐" not in result, blank
    # 未提及的子表仍保留 base
    assert normalize_wps_tables({}, base=base) == base


def test_normalize_wps_tables_same_file_id_keeps_or_updates_name():
    base = {"东湖中餐": {"name": "旧名.xlsx", "file_id": "F1"}}
    assert normalize_wps_tables({"东湖中餐": {"file_id": "F1"}}, base=base) == base
    renamed = normalize_wps_tables(
        {"东湖中餐": {"file_id": "F1", "name": "新名.xlsx"}}, base=base)
    assert renamed["东湖中餐"]["name"] == "新名.xlsx"


def test_normalize_wps_tables_drops_unknown_sheets_and_empty_entries():
    result = normalize_wps_tables(
        {"幽灵表": {"file_id": "X", "name": "X.xlsx"},
         "东湖中餐": {"file_id": "F1", "name": "东湖.xlsx"}},
        base={})
    assert result == {"东湖中餐": {"file_id": "F1", "name": "东湖.xlsx"}}
    assert set(result) <= set(WPS_LOCAL_SHEETS)


def test_normalize_wps_tables_strips_and_skips_unusable_keys():
    result = normalize_wps_tables(
        {"  东湖中餐  ": {"file_id": " F1 ", "name": " 东湖.xlsx "},
         "": "F2", "   ": "F3", 42: "F4"},
        base={"东湖中餐": {"file_id": "OLD", "name": "旧.xlsx"}})
    assert result == {"东湖中餐": {"file_id": "F1", "name": "东湖.xlsx"}}


def test_empty_mapping_stays_empty_for_explicit_dict():
    assert normalize_wps_tables({}) == {}
    assert normalize_wps_tables({}, base={}) == {}
    # 地址顺序仍保留旧的 falsy 兜底：显式空 base 退回出厂默认。
    assert normalize_wps_address_order({}, base={}) == default_wps_address_order()


def test_normalize_wps_tables_ignores_unknown_conf_types():
    base = {"东湖中餐": {"file_id": "F1", "name": "xlsx"}}
    result = normalize_wps_tables({"东湖中餐": 123, "别的": object()}, base=base)
    assert result == {"东湖中餐": {"file_id": "F1", "name": "xlsx"}}


# ----------------------------------------------------------------------
# normalize_wps_address_order：显式空列表是有效值（文档记录的坑）
# ----------------------------------------------------------------------
def test_normalize_wps_address_order_keeps_explicit_empty_list():
    """**空列表 = 该表按地址升序**，绝不能被「空即忽略」吞掉。

    注意这里**必须挑默认值非空的子表**（衣锦中餐默认 ``["外卖柜","校门口"]``）：
    若用默认本来就是 ``[]`` 的医学院，那么「空列表被忽略」的 bug 也能蒙混过关
    —— 这正是变异测试暴露出来的盲点。
    """
    result = normalize_wps_address_order({"衣锦中餐": []})
    assert result["衣锦中餐"] == [], "显式空列表必须覆盖掉默认的 [外卖柜, 校门口]"
    # 未提及的子表仍保留默认
    assert result["东湖中餐"] == list(DEFAULT_ADDRESS_ORDER["东湖中餐"])

    # 显式传入的 base 同样要被空列表覆盖
    cleared = normalize_wps_address_order({"东湖中餐": []},
                                          base={"东湖中餐": ["小", "大西"]})
    assert cleared["东湖中餐"] == []

    # 多行空串同样算「显式清空」
    assert normalize_wps_address_order({"衣锦中餐": "\n  \n"})["衣锦中餐"] == []


def test_normalize_wps_address_order_accepts_multiline_string():
    result = normalize_wps_address_order({"衣锦中餐": "外卖柜\n校门口\n\n  小  \n"})
    assert result["衣锦中餐"] == ["外卖柜", "校门口", "小"]


def test_normalize_wps_address_order_accepts_list_and_tuple():
    assert normalize_wps_address_order({"衣锦中餐": ["a", "b"]})["衣锦中餐"] == ["a", "b"]
    assert normalize_wps_address_order({"衣锦中餐": ("a", "b")})["衣锦中餐"] == ["a", "b"]


def test_normalize_wps_address_order_keeps_base_for_unusable_values():
    result = normalize_wps_address_order({"东湖中餐": 42, "衣锦中餐": None})
    assert result["东湖中餐"] == list(DEFAULT_ADDRESS_ORDER["东湖中餐"])
    assert result["衣锦中餐"] == list(DEFAULT_ADDRESS_ORDER["衣锦中餐"])


def test_normalize_wps_address_order_strips_items_and_skips_bad_keys():
    result = normalize_wps_address_order(
        {"  衣锦中餐  ": ["  外卖柜 ", "", "   ", None], "": ["x"], 7: ["y"]})
    assert result["衣锦中餐"] == ["外卖柜"]


def test_normalize_wps_address_order_falls_back_for_non_dict():
    assert normalize_wps_address_order("nope") == default_wps_address_order()
    assert normalize_wps_address_order(None) == default_wps_address_order()


def test_normalize_wps_address_order_lists_are_independent():
    result = normalize_wps_address_order({})
    result["东湖中餐"].append("注入")
    assert "注入" not in default_wps_address_order()["东湖中餐"]



def test_normalize_wps_tables_legacy_file_id_only_fills_default_name():
    defaults = default_wps_tables()
    legacy = normalize_wps_tables({
        "东湖中餐": {"file_id": defaults["东湖中餐"]["file_id"]},
        "衣锦中餐": {"file_id": "CUSTOM-ID"},
    })
    assert legacy["东湖中餐"]["name"] == defaults["东湖中餐"]["name"]
    assert legacy["衣锦中餐"] == {"file_id": "CUSTOM-ID", "name": ""}


def test_explicit_empty_mapping_survives_config_save_load(tmp_path):
    from app.core.config import AppConfig

    path = tmp_path / "config.json"
    cfg = AppConfig()
    cfg.wps_tables = {}
    cfg.save(path)
    assert AppConfig.load(path).wps_tables == {}
    # 未传 wps_tables 的新配置仍拿到出厂默认表（带名称）。
    assert AppConfig().wps_tables["东湖中餐"]["name"] == "东湖午餐9月.xlsx"


# ----------------------------------------------------------------------
# clamp_split_ratio：界面分隔比例必须落在可用区间
# ----------------------------------------------------------------------
@pytest.mark.parametrize("value,expected", [
    (0.0, MIN_SPLIT_RATIO),
    (0.1, MIN_SPLIT_RATIO),
    (-1, MIN_SPLIT_RATIO),
    (MIN_SPLIT_RATIO, MIN_SPLIT_RATIO),
    (0.38, 0.38),
    (0.5, 0.5),
    (MAX_SPLIT_RATIO, MAX_SPLIT_RATIO),
    (0.9, MAX_SPLIT_RATIO),
    (1.5, MAX_SPLIT_RATIO),
])
def test_clamp_split_ratio_clamps_into_range(value, expected):
    assert clamp_split_ratio(value) == expected


@pytest.mark.parametrize("value", [None, "abc", object(), [], {}, float("nan")])
def test_clamp_split_ratio_falls_back_for_unusable_values(value):
    assert clamp_split_ratio(value) == FALLBACK_RATIO


def test_clamp_split_ratio_accepts_numeric_strings():
    assert clamp_split_ratio("0.5") == 0.5
    assert clamp_split_ratio("9") == MAX_SPLIT_RATIO


def test_clamp_split_ratio_never_returns_out_of_range():
    for step in range(-20, 120):
        ratio = step / 100
        assert MIN_SPLIT_RATIO <= clamp_split_ratio(ratio) <= MAX_SPLIT_RATIO


# ----------------------------------------------------------------------
# normalise_phone：只做「规范化」，不做长度校验（校验在 validate_orders）
# ----------------------------------------------------------------------
def test_normalise_phone_rejects_bool_and_none():
    """bool 是 int 的子类，天真的实现会把 True 变成 '1'/'True'。"""
    assert normalise_phone(True) == ""
    assert normalise_phone(False) == ""
    assert normalise_phone(None) == ""


def test_normalise_phone_accepts_integers():
    assert normalise_phone(13800000000) == "13800000000"
    assert normalise_phone(0) == "0"


def test_normalise_phone_accepts_exact_integer_floats_only():
    """openpyxl 会把整数字段读成 float；但 138.5 不能被截断成 138。"""
    assert normalise_phone(13800000000.0) == "13800000000"
    assert normalise_phone(138.5) == ""
    assert normalise_phone(float("nan")) == ""


def test_normalise_phone_strips_all_whitespace():
    assert normalise_phone(" 138 0000 0000 ") == "13800000000"
    assert normalise_phone("138\t0000\n0000") == "13800000000"


def test_normalise_phone_normalizes_fullwidth_digits():
    """中文输入法/Excel 里常见的全角数字必须转成半角。"""
    assert normalise_phone("１３８００００００００") == "13800000000"


def test_normalise_phone_does_not_validate_length_or_digits():
    """本函数只规范化；长度/纯数字校验由 validate_orders 用 _PHONE_RE 负责。

    把这个行为写进测试，是为了防止有人误以为「返回非空即合法」。
    """
    assert normalise_phone("123") == "123"
    assert normalise_phone("abc") == "abc"


# ----------------------------------------------------------------------
# address_group / should_skip_address：决定「谁不需要闪时送」
# ----------------------------------------------------------------------
@pytest.mark.parametrize("raw,key", [
    ("B5", "b5"),
    ("b5", "b5"),
    (" b5 ", "b5"),
    ("B 5", "b5"),
    ("小西", "小"),
    (" 小 ", "小"),
    ("大西", "大西"),
    ("学三", "学三"),
])
def test_address_group_normalizes_case_space_and_alias(raw, key):
    assert address_group(raw) == key


@pytest.mark.parametrize("raw", ["", None, "   "])
def test_address_group_returns_empty_for_blank(raw):
    assert address_group(raw) == ""


@pytest.mark.parametrize("raw", ["大西", "小", "小西", " 小 ", "大西 ", "小西 "])
def test_should_skip_address_matches_skip_groups(raw):
    assert should_skip_address(raw) is True


@pytest.mark.parametrize("raw", ["b2", "C3", "学三", "外卖柜", "", None, "   "])
def test_should_skip_address_leaves_others_alone(raw):
    """空地址**不能**被当成「小」而跳过 —— 否则会静默漏单。

    说明：``should_skip_address`` 里的 ``bool(key) and`` 守卫在**当前常量下**
    其实是冗余的（``_SKIP_ADDRESS_KEYS`` 只有「大西」「小」，而空地址的 key 是
    ``""``，本来就不在集合里）。变异测试确认去掉它能得到完全相同的结果 ——
    属于「等价变异」，不是测试缺口；保留断言是为了锁住**可观察行为**。
    """
    assert should_skip_address(raw) is False
