"""``Bridge`` 地址记忆 js_api 回归锁：只读列表、单条删除、清空与运行中互斥。

全部离线：默认用 monkeypatch 替换 ``app.order.address_memory`` 的三个入口，
不读写真实用户数据目录；最后一条用例再把记忆文件路径指到 ``tmp_path``，用
**真实模块**跑一遍列表 → 删除，钉住桥接层与模块、以及前端接口之间的字段契约。
"""
from __future__ import annotations

import json

import pytest

from app.api import bridge as bridge_module
from app.api.bridge import Bridge
from app.order import address_memory as address_memory_module
from tests.test_frontend_contract import ts_fields

#: 前端 ``AddressMemoryRecord`` 与后端 ``records_for_api()`` 约定的 9 个字段。
RECORD_KEYS = {
    "person", "person_label", "mode", "mode_label", "raw_address",
    "point", "campus", "updated_at", "hits",
}


def _bridge(tmp_path) -> Bridge:
    return Bridge(config_path=str(tmp_path / "config.json"))


def _record(**overrides) -> dict:
    record = {
        "person": "13800000000",
        "person_label": "138****0000",
        "mode": "存柜",
        "mode_label": "存柜",
        "raw_address": "浙江农林大学东湖校区 学三",
        "point": "学三",
        "campus": "东湖",
        "updated_at": "2026-12-11T08:59:42",
        "hits": 2,
    }
    record.update(overrides)
    return record


@pytest.fixture
def memory_calls(monkeypatch):
    """记录三个记忆入口是否被调用、参数是什么；默认全部成功。"""
    calls: dict[str, list] = {"list": [], "delete": [], "clear": []}

    def fake_list():
        calls["list"].append(True)
        return [_record()]

    def fake_delete(person, mode, raw_address):
        calls["delete"].append((person, mode, raw_address))
        return True

    def fake_clear():
        calls["clear"].append(True)
        return 2

    monkeypatch.setattr(bridge_module, "records_for_api", fake_list)
    monkeypatch.setattr(bridge_module, "delete_record", fake_delete)
    monkeypatch.setattr(bridge_module, "clear_records", fake_clear)
    return calls


def _start_running_operation(bridge: Bridge):
    """占住统一互斥槽位，模拟订单/闪时送任务正在运行。"""
    reservation = bridge._operations.try_reserve(
        "order", summary={"title": "订单处理"}, next_action="等待订单处理结束")
    assert reservation.granted
    return reservation.operation


# ----------------------------------------------------------------------
# address_memory_list：只读，任何状态可用
# ----------------------------------------------------------------------
def test_address_memory_list_returns_records(tmp_path, memory_calls):
    got = _bridge(tmp_path).address_memory_list()

    assert got == {"ok": True, "records": [_record()]}
    assert memory_calls["list"] == [True]


def test_address_memory_list_reports_errors_without_raising(tmp_path, monkeypatch):
    def boom():
        raise OSError("磁盘只读")

    monkeypatch.setattr(bridge_module, "records_for_api", boom)

    got = _bridge(tmp_path).address_memory_list()

    assert got["ok"] is False
    assert got["records"] == []
    assert "磁盘只读" in got["message"]


def test_address_memory_list_is_readable_while_a_task_runs(tmp_path, memory_calls):
    """列表是纯只读：任务运行中也要能查看（否则用户无法核对命中情况）。"""
    bridge = _bridge(tmp_path)
    _start_running_operation(bridge)

    got = bridge.address_memory_list()

    assert got["ok"] is True and len(got["records"]) == 1
    assert memory_calls["list"] == [True]


# ----------------------------------------------------------------------
# address_memory_delete：单条删除
# ----------------------------------------------------------------------
def test_address_memory_delete_reports_deleted(tmp_path, memory_calls):
    got = _bridge(tmp_path).address_memory_delete(
        "13800000000", "存柜", "浙江农林大学东湖校区 学三")

    assert got["ok"] is True and got["deleted"] is True
    assert got["message"] and "重新确认地址" in got["message"]
    assert memory_calls["delete"] == [
        ("13800000000", "存柜", "浙江农林大学东湖校区 学三")]


def test_address_memory_delete_trims_the_three_keys(tmp_path, memory_calls):
    """界面回传的键可能与文件里的规范化值有首尾空白：剥掉再交给模块。"""
    got = _bridge(tmp_path).address_memory_delete(
        "  13800000000 ", " 楼下 ", "  学三  ")

    assert got["ok"] is True
    assert memory_calls["delete"] == [("13800000000", "楼下", "学三")]


def test_address_memory_delete_reports_a_missing_record(tmp_path, monkeypatch):
    """已经被别处删掉的记录不是错误：ok=True + deleted=False，界面照常更新列表。"""
    monkeypatch.setattr(bridge_module, "delete_record", lambda *args: False)

    got = _bridge(tmp_path).address_memory_delete("name:张三", "", "学三")

    assert got["ok"] is True and got["deleted"] is False
    assert "没有找到" in got["message"]


@pytest.mark.parametrize("person,mode,raw_address", [
    ("", "", ""),
    ("", "存柜", "学三"),
    ("13800000000", "存柜", "   "),
])
def test_address_memory_delete_with_missing_arguments_returns_a_result(
        tmp_path, monkeypatch, person, mode, raw_address):
    """参数缺失必须返回 ok=False 而不是抛异常（HTTP 少传参数也不该 500）。"""
    called: list[tuple] = []
    monkeypatch.setattr(bridge_module, "delete_record",
                        lambda *args: called.append(args) or True)

    got = _bridge(tmp_path).address_memory_delete(person, mode, raw_address)

    assert got["ok"] is False and got["deleted"] is False
    assert got["reason"] == "invalid_arguments"
    assert got["next_action"], "要给用户下一步怎么办"
    assert called == [], "参数不全时不能去动记忆文件"


def test_address_memory_delete_without_arguments_is_a_result(tmp_path):
    """前端漏传全部参数也只是 ok=False，不是 TypeError。"""
    got = _bridge(tmp_path).address_memory_delete()

    assert got["ok"] is False and got["deleted"] is False
    assert got["reason"] == "invalid_arguments"


def test_address_memory_delete_reports_write_failure(tmp_path, monkeypatch):
    def boom(*_args):
        raise OSError("磁盘只读")

    monkeypatch.setattr(bridge_module, "delete_record", boom)

    got = _bridge(tmp_path).address_memory_delete("13800000000", "存柜", "学三")

    assert got["ok"] is False and got["deleted"] is False
    assert "磁盘只读" in got["message"]


def test_address_memory_delete_is_rejected_while_a_task_runs(tmp_path, memory_calls):
    """运行中的任务可能正在读记忆写表：删除必须返回统一互斥载荷，且不动文件。"""
    bridge = _bridge(tmp_path)
    operation = _start_running_operation(bridge)

    got = bridge.address_memory_delete("13800000000", "存柜", "学三")

    assert got["ok"] is False
    assert got["status"] == "rejected"
    assert got["reason"] == "busy"
    assert got["code"] == "operation_conflict"
    assert got["operation_id"] == operation.operation_id
    assert "修改地址记忆" in got["message"]
    assert memory_calls["delete"] == [], "被互斥拒绝时不能改记忆文件"


def test_address_memory_delete_works_after_the_task_finishes(tmp_path, memory_calls):
    bridge = _bridge(tmp_path)
    operation = _start_running_operation(bridge)
    bridge._operations.finish(operation, status="success")

    got = bridge.address_memory_delete("13800000000", "存柜", "学三")

    assert got["ok"] is True and got["deleted"] is True


# ----------------------------------------------------------------------
# address_memory_clear：清空全部
# ----------------------------------------------------------------------
def test_address_memory_clear_reports_count(tmp_path, memory_calls):
    got = _bridge(tmp_path).address_memory_clear()

    assert got["ok"] is True and got["cleared"] == 2
    assert got["message"] == "已清空 2 条地址记忆"


def test_address_memory_clear_on_empty_memory_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge_module, "clear_records", lambda: 0)

    got = _bridge(tmp_path).address_memory_clear()

    assert got["ok"] is True and got["cleared"] == 0
    assert got["message"] == "地址记忆已经是空的"


def test_address_memory_clear_reports_write_failure(tmp_path, monkeypatch):
    def boom():
        raise OSError("磁盘只读")

    monkeypatch.setattr(bridge_module, "clear_records", boom)

    got = _bridge(tmp_path).address_memory_clear()

    assert got["ok"] is False and got["cleared"] == 0
    assert "磁盘只读" in got["message"]


def test_address_memory_clear_is_rejected_while_a_task_runs(tmp_path, memory_calls):
    bridge = _bridge(tmp_path)
    _start_running_operation(bridge)

    got = bridge.address_memory_clear()

    assert got["ok"] is False
    assert got["reason"] == "busy" and got["code"] == "operation_conflict"
    assert "修改地址记忆" in got["message"]
    assert memory_calls["clear"] == [], "被互斥拒绝时不能改记忆文件"


# ----------------------------------------------------------------------
# 记录形状：前端 AddressMemoryRecord 的必需字段一个都不能少
# ----------------------------------------------------------------------
def test_address_memory_record_shape_matches_the_frontend_interface():
    fields = ts_fields("AddressMemoryRecord")
    required = {name for name, optional in fields.items() if not optional}

    assert required == RECORD_KEYS, (
        "bridge.ts 的 AddressMemoryRecord 与后端 records_for_api() 字段不一致；"
        f"前端多出：{sorted(required - RECORD_KEYS)}，后端多出：{sorted(RECORD_KEYS - required)}")


def test_address_memory_list_satisfies_the_frontend_interface(tmp_path, memory_calls):
    result_required = {name for name, optional in ts_fields("AddressMemoryListResult").items()
                       if not optional}

    got = _bridge(tmp_path).address_memory_list()

    assert result_required <= set(got)
    for record in got["records"]:
        assert set(record) == RECORD_KEYS, "多余字段会让前端类型漂移，缺字段会显示 undefined"


# ----------------------------------------------------------------------
# 真实模块接线：列表 → 删除 → 列表，不碰真实用户数据目录
# ----------------------------------------------------------------------
def test_bridge_reads_and_deletes_through_the_real_module(tmp_path, monkeypatch):
    """把记忆文件指到 tmp_path，用真实模块跑一遍，确认不是只有桩能过。"""
    memory_file = tmp_path / "address_memory.json"
    memory_file.write_text(json.dumps({
        "version": address_memory_module.MEMORY_VERSION,
        "updated_at": "2026-12-11T08:59:42",
        "records": [{
            "person": "13800000000",
            "person_label": "138****0000",
            "mode": "存柜",
            "raw_address": "浙江农林大学东湖校区 学三",
            "point": "学三",
            "campus": "东湖",
            "updated_at": "2026-12-11T08:59:42",
            "hits": 2,
        }],
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(address_memory_module, "memory_path", lambda: memory_file)

    bridge = _bridge(tmp_path)
    listed = bridge.address_memory_list()

    assert listed["ok"] is True
    assert len(listed["records"]) == 1
    record = listed["records"][0]
    assert set(record) == RECORD_KEYS
    assert record["mode_label"] == "存柜"
    assert record["person_label"] == "138****0000"

    deleted = bridge.address_memory_delete(
        record["person"], record["mode"], record["raw_address"])
    assert deleted["ok"] is True and deleted["deleted"] is True
    assert bridge.address_memory_list()["records"] == []
    assert json.loads(memory_file.read_text(encoding="utf-8"))["records"] == []
