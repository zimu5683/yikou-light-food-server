"""地址记忆模块的单元测试：键规范化、命中、脏数据、损坏文件、上限与并发。

每个用例都通过 ``YIKOU_DATA_DIR`` 把用户数据目录指到 tmp_path，既不读也不写
本机真实记忆文件。
"""
from __future__ import annotations

import itertools
import json
import threading
from datetime import datetime, timedelta

import pytest

from app.core.models import OrderInfo
from app.order import address_memory
from app.order.address_memory import (
    MAX_RECORDS,
    AddressMemoryRecord,
    clear_records,
    delete_record,
    load_memory,
    match_record,
    memory_path,
    mode_key,
    normalize_raw_address,
    person_key,
    records_for_api,
    remember,
    save_memory,
)


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    """每个用例独占一个用户数据目录，避免读到或写坏本机真实记忆。"""
    monkeypatch.setenv("YIKOU_DATA_DIR", str(tmp_path / "userdata"))


def _order(order_no: str = "W1", name: str = "张三", phone: str = "13800000000",
           address: str = "浙江农林大学东湖校区 5号教学楼-南门",
           note: str = "东湖校区配送寝室楼下外卖柜") -> OrderInfo:
    """构造一条与真实订单解析结果同形状的 OrderInfo（只需要记忆相关的字段）。"""
    return OrderInfo(order_no, name, phone, delivery_address=address,
                     metadata={"product_note": note})


def _patch_clock(monkeypatch) -> None:
    """把模块时钟换成每秒 +1 的假时钟，便于断言 updated_at 刷新与淘汰顺序。"""
    base = datetime(2026, 1, 1)
    counter = itertools.count()
    monkeypatch.setattr(
        address_memory, "_now_iso",
        lambda: (base + timedelta(seconds=next(counter))).isoformat(timespec="seconds"))


# ----------------------------------------------------------------------
# 路径、规范化与键
# ----------------------------------------------------------------------
def test_memory_path_lives_in_user_data_dir():
    assert memory_path().name == "address_memory.json"
    # 与地址别名、待确认报告同目录（测试夹具把该目录指成 userdata）。
    assert memory_path().parent.name == "userdata"


def test_normalize_raw_address_uses_nfkc_and_collapses_whitespace():
    # 全角空格/全角字母数字 → NFKC 半角；首尾空白去掉；内部空白（含换行）折叠。
    assert normalize_raw_address("　浙江省 杭州市\n\t临安区　Ａ５ 506 ") == \
        "浙江省 杭州市 临安区 A5 506"
    assert normalize_raw_address(None) == ""
    assert normalize_raw_address("   ") == ""


def test_person_key_prefers_eleven_digit_phone_and_masks_label():
    # 11 位手机号优先：person 用完整号码，展示用中间四位脱敏。
    assert person_key("张三", "13800000000") == ("13800000000", "138****0000")
    # 带分隔符/全角数字的号码先清洗再判断。
    assert person_key("张三", "138-0000-0000") == ("13800000000", "138****0000")
    assert person_key("张三", "１３８００００００００") == ("13800000000", "138****0000")
    # 没有合法手机号时退到姓名；两者都没有时返回空串（不参与匹配）。
    assert person_key("张三", "12345") == ("name:张三", "张三")
    assert person_key("张三", "") == ("name:张三", "张三")
    assert person_key("", "") == ("", "")


def test_mode_key_reuses_donghu_delivery_mode():
    assert mode_key("东湖小西门大西门存柜费用") == "存柜"
    assert mode_key("东湖校区配送寝室楼下外卖柜") == "楼下"
    # 衣锦/杭电的规格里没有存柜方式，按空键处理。
    assert mode_key("联建门口外卖柜自提") == ""
    assert mode_key(None) == ""


# ----------------------------------------------------------------------
# 读写与匹配
# ----------------------------------------------------------------------
def test_load_memory_returns_empty_when_file_missing():
    assert load_memory() == []
    # 只读操作不主动建文件。
    assert not memory_path().exists()


def test_remember_then_match_requires_same_person_mode_and_address():
    remember(order=_order(), point="学三", campus="东湖")
    records = load_memory()
    assert len(records) == 1
    record = records[0]
    assert (record.person, record.person_label) == ("13800000000", "138****0000")
    assert (record.mode, record.raw_address) == ("楼下", "浙江农林大学东湖校区 5号教学楼-南门")
    assert (record.point, record.campus, record.hits) == ("学三", "东湖", 1)

    # 同一人 + 相同存柜方式 + 相同原始地址 → 命中。
    assert match_record(records, _order()) is not None
    # 换存柜方式 / 换原始地址 / 换人 → 都不命中。
    assert match_record(records, _order(note="东湖小西门大西门存柜费用")) is None
    assert match_record(records, _order(address="浙江农林大学东湖校区 A5")) is None
    assert match_record(records, _order(phone="13900000000")) is None
    # 姓名与手机号都为空时无法认人，按未命中处理。
    assert match_record(records, _order(name="", phone="")) is None


def test_remember_normalizes_raw_address_before_matching():
    remember(order=_order(address="浙江农林大学东湖校区　Ａ５ 506 "), point="A5", campus="东湖")
    record = load_memory()[0]
    assert record.raw_address == "浙江农林大学东湖校区 A5 506"
    # 平台偶尔改空白/全半角，规范化后应仍然命中。
    assert match_record(load_memory(), _order(address="浙江农林大学东湖校区 A5　506")) is not None


def test_remember_upserts_hits_and_refreshes_updated_at(monkeypatch):
    _patch_clock(monkeypatch)
    remember(order=_order(), point="学三", campus="东湖")
    first_updated_at = load_memory()[0].updated_at
    remember(order=_order(), point="A5", campus="东湖")
    records = load_memory()
    assert len(records) == 1
    record = records[0]
    assert (record.hits, record.point) == (2, "A5")
    assert record.updated_at > first_updated_at


def test_remember_rejects_order_without_identity():
    with pytest.raises(ValueError):
        remember(order=_order(name="", phone=""), point="A5", campus="东湖")
    assert load_memory() == []


# ----------------------------------------------------------------------
# 脏数据与损坏文件
# ----------------------------------------------------------------------
def test_load_memory_skips_dirty_records_but_keeps_valid_ones():
    payload = {
        "version": 1,
        "updated_at": "2026-12-01T00:00:00",
        "records": [
            {"person": "13800000000", "person_label": "138****0000", "mode": "存柜",
             "raw_address": "浙江省　杭州市", "point": "学三", "campus": "东湖",
             "updated_at": "2026-12-01T00:00:00", "hits": "3"},
            {"person": "", "raw_address": "缺身份", "point": "A5"},          # 缺身份
            {"person": "13900000000", "raw_address": "缺点位", "point": ""},  # 差点位
            "不是对象",
            {"person": "13700000000", "raw_address": "坏 hits", "point": "D2",
             "hits": "abc"},
        ],
    }
    memory_path().parent.mkdir(parents=True, exist_ok=True)
    memory_path().write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    records = load_memory()
    assert [record.point for record in records] == ["学三", "D2"]
    # 读入时重新规范化，脏 hits 归零而不是整份记忆作废。
    assert records[0].raw_address == "浙江省 杭州市"
    assert records[0].hits == 3
    assert records[1].hits == 0
    # 还有能用的记录，不触发损坏备份。
    assert not memory_path().with_name("address_memory.json.bak").exists()


@pytest.mark.parametrize("payload", ["{broken", "[]", json.dumps({"records": {}})])
def test_load_memory_backs_up_corrupt_file(payload):
    memory_path().parent.mkdir(parents=True, exist_ok=True)
    memory_path().write_text(payload, encoding="utf-8")

    assert load_memory() == []
    # 损坏文件改名 .bak 留档，原路径腾空，下次读写不再反复报错。
    backup = memory_path().with_name("address_memory.json.bak")
    assert backup.read_text(encoding="utf-8") == payload
    assert not memory_path().exists()


def test_save_memory_raises_oserror_and_cleans_temp_file():
    # 让目标路径变成目录：os.replace 会失败，按契约抛 OSError 而不是静默丢数据。
    memory_path().mkdir(parents=True, exist_ok=True)
    record = AddressMemoryRecord(
        person="13800000000", person_label="138****0000", mode="存柜",
        raw_address="地址", point="学三", campus="东湖",
        updated_at="2026-12-01T00:00:00", hits=1)
    with pytest.raises(OSError):
        save_memory([record])
    assert not list(memory_path().parent.glob(".*.tmp"))


# ----------------------------------------------------------------------
# 上限、删除与清空
# ----------------------------------------------------------------------
def test_remember_caps_records_and_evicts_oldest(monkeypatch):
    assert MAX_RECORDS == 500  # 契约固定上限
    monkeypatch.setattr(address_memory, "MAX_RECORDS", 3)
    _patch_clock(monkeypatch)
    for index in range(4):
        remember(order=_order(address=f"地址{index}"), point=f"A{index}", campus="东湖")

    # 超出上限后按 updated_at 从旧到新淘汰：最早的「地址0」被删。
    assert [record.raw_address for record in load_memory()] == \
        ["地址1", "地址2", "地址3"]


def test_records_for_api_exposes_labels_and_newest_first(monkeypatch):
    _patch_clock(monkeypatch)
    remember(order=_order(address="存柜地址", note="东湖小西门大西门存柜费用"),
             point="大西", campus="东湖")
    remember(order=_order(address="楼下地址"), point="学三", campus="东湖")
    remember(order=_order(name="李四", phone="", address="其他", note=""),
             point="D2", campus="东湖")

    items = records_for_api()
    assert len(items) == 3
    # 最近更新的排在最前，方便界面直接展示。
    assert items[0]["raw_address"] == "其他"
    assert set(items[0]) == {
        "person", "person_label", "mode", "mode_label",
        "raw_address", "point", "campus", "updated_at", "hits",
    }
    by_raw = {item["raw_address"]: item for item in items}
    assert by_raw["存柜地址"]["mode_label"] == "存柜"
    assert by_raw["楼下地址"]["mode_label"] == "寝室楼下"
    # 没写存柜方式的显示「—」，无手机号时用姓名做身份键与展示名。
    assert by_raw["其他"]["mode_label"] == "—"
    assert (by_raw["其他"]["person"], by_raw["其他"]["person_label"]) == ("name:李四", "李四")


def test_delete_record_removes_only_exact_key():
    remember(order=_order(address="地址一", note=""), point="A5", campus="东湖")
    remember(order=_order(address="地址二", note=""), point="b6", campus="东湖")

    assert delete_record("13800000000", "", "地址一") is True
    assert [record.raw_address for record in load_memory()] == ["地址二"]
    # 已删除 / 参数对不上 / 缺身份键 → False，且不改动剩下的记录。
    assert delete_record("13800000000", "", "地址一") is False
    assert delete_record("13900000000", "", "地址二") is False
    assert delete_record("", "", "地址二") is False
    assert [record.raw_address for record in load_memory()] == ["地址二"]


def test_clear_records_returns_removed_count():
    remember(order=_order(address="地址一", note=""), point="A5", campus="东湖")
    remember(order=_order(address="地址二", note=""), point="b6", campus="东湖")

    assert clear_records() == 2
    assert load_memory() == []
    assert clear_records() == 0
    payload = json.loads(memory_path().read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert payload["records"] == []


def test_concurrent_remember_keeps_memory_file_readable():
    barrier = threading.Barrier(8)
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            barrier.wait(timeout=5)
            remember(order=_order(address=f"并发地址{index}"),
                     point=f"A{index}", campus="东湖")
        except BaseException as exc:  # 线程里的异常带回主线程断言
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert len(load_memory()) == 8
    # 文件仍是一份完整、可解析的 JSON（没被并发写坏）。
    payload = json.loads(memory_path().read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert len(payload["records"]) == 8
