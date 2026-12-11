"""地址记忆：同一人 + 相同存柜方式 + 相同原始地址第二次出现时自动套用上次的填写结果。

订单流程第一次遇到识别不出的地址时仍弹「地址待确认」让用户手工填写；填写
成功后按「人 + 存柜方式 + 原始地址」记一条记忆。下次同一个人用同样的存柜
方式、同样的地址再来时，直接按记忆里的点位写表，不再弹窗。记忆放在用户
数据目录的 ``address_memory.json``，界面可查看/单条删除/清空。

存储结构::

    {"version": 1, "updated_at": "...", "records": [{...}, ...]}

所有读写都由模块级锁保护，文件采用「临时文件 + os.replace」原子替换，避免
并发写坏记忆文件；文件损坏时改名 ``.bak`` 备份后按空记忆处理，绝不抛异常。
"""
from __future__ import annotations

import json
import os
import re
import threading
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from app.core.config import user_data_dir
from app.core.models import OrderInfo
from app.order.delivery import get_donghu_delivery_mode

#: 记忆文件结构版本（以后字段有变时按版本号迁移）。
MEMORY_VERSION = 1
#: 最多保留的记忆条数；超出按 updated_at 从旧到新淘汰。
MAX_RECORDS = 500

#: 存柜方式的中文展示标签（空表示商品规格里没写存柜/寝室楼下）。
MODE_LABELS = {"存柜": "存柜", "楼下": "寝室楼下", "": "—"}

_LOCK = threading.RLock()


@dataclass(frozen=True)
class AddressMemoryRecord:
    """一条地址记忆：某个人在某档存柜方式下、某个原始地址对应的最终点位。"""

    person: str            # 身份键：11 位手机号优先，否则 "name:张三"
    person_label: str      # 展示用（手机号脱敏 138****0000；无号用姓名）
    mode: str              # "存柜" / "楼下" / ""
    raw_address: str       # 规范化后的原始收货地址
    point: str             # 最终填写的地址（如 学三 / D2 / 医 5号）
    campus: str            # 校区 base（东湖/衣锦/医学院/杭电），可空
    updated_at: str        # ISO 秒
    hits: int = 0


def memory_path() -> Path:
    """地址记忆文件的路径（与地址别名、待确认报告放在同一个用户数据目录）。"""
    return user_data_dir() / "address_memory.json"


def normalize_raw_address(value: Any) -> str:
    """规范化原始收货地址：NFKC 统一全半角、去首尾空白、内部连续空白折叠成一个空格。"""
    text = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(text.split())


def person_key(name: Any, phone: Any) -> tuple[str, str]:
    """身份键与展示名：11 位手机号优先，否则用 ``name:姓名``。

    返回 ``(person, person_label)``：person 参与记忆匹配；person_label 供界面
    展示（手机号脱敏成 ``138****0000``，没有手机号时直接用姓名）。姓名与手机号
    都为空时返回两个空串——这种订单无法稳定识别「同一个人」，调用方按未命中处理。
    """
    digits = re.sub(r"\D", "", str(phone or ""))
    # 手机号里的全角数字/空格/短横线先统一成半角纯数字，再按 11 位判断。
    digits = unicodedata.normalize("NFKC", digits)
    if len(digits) == 11:
        return digits, f"{digits[:3]}****{digits[-4:]}"
    label = str(name or "").strip()
    return (f"name:{label}", label) if label else ("", "")


def mode_key(product_note: Any) -> str:
    """存柜方式键：复用东湖「存柜 / 寝室楼下」判定；认不出时返回空串。"""
    return get_donghu_delivery_mode(product_note)


def load_memory() -> list[AddressMemoryRecord]:
    """读取全部地址记忆。

    文件不存在时返回空表（不主动建文件）；文件为空/损坏/根节点不对时把原文件
    改名 ``.bak`` 备份后返回空表，绝不向上抛异常影响订单处理。
    """
    with _LOCK:
        return _load_locked(memory_path())


def save_memory(records: Iterable[AddressMemoryRecord]) -> Path:
    """原子替换整个记忆文件（写失败抛 ``OSError``，由调用方决定是否告警）。"""
    target = memory_path()
    with _LOCK:
        _save_locked(target, list(records))
    return target


def match_record(records: Iterable[AddressMemoryRecord],
                 order: OrderInfo) -> AddressMemoryRecord | None:
    """按「同一人 + 相同存柜方式 + 相同原始地址」在记忆里找条目；找不到返回 None。"""
    person, _label = person_key(order.name, order.phone)
    if not person:
        return None
    raw_address = normalize_raw_address(order.delivery_address or order.address)
    if not raw_address:
        return None
    mode = mode_key((order.metadata or {}).get("product_note"))
    for record in records:
        if (record.person == person and record.mode == mode
                and record.raw_address == raw_address):
            return record
    return None


def remember(*, order: OrderInfo, point: str, campus: str) -> Path:
    """记录（或更新）一条地址记忆：同键 hits+1、更新时间刷新，超过上限淘汰最旧。

    身份（姓名 + 手机号）或地址/点位为空时抛 ``ValueError``——这种数据存下来也
    匹配不上，由调用方记告警后继续写表。写文件失败抛 ``OSError``。
    """
    person, person_label = person_key(order.name, order.phone)
    if not person:
        raise ValueError("无法识别收货人身份（姓名与手机号均为空），未写入地址记忆")
    raw_address = normalize_raw_address(order.delivery_address or order.address)
    point_text = str(point or "").strip()
    if not raw_address or not point_text:
        raise ValueError("原始地址或填写点位为空，未写入地址记忆")
    mode = mode_key((order.metadata or {}).get("product_note"))
    target = memory_path()
    with _LOCK:
        merged: list[AddressMemoryRecord] = []
        updated = False
        hits = 1
        for record in _load_locked(target):
            if (record.person == person and record.mode == mode
                    and record.raw_address == raw_address):
                hits = record.hits + 1
                merged.append(AddressMemoryRecord(
                    person=person, person_label=person_label, mode=mode,
                    raw_address=raw_address, point=point_text,
                    campus=str(campus or "").strip(), updated_at=_now_iso(), hits=hits,
                ))
                updated = True
            else:
                merged.append(record)
        if not updated:
            merged.append(AddressMemoryRecord(
                person=person, person_label=person_label, mode=mode,
                raw_address=raw_address, point=point_text,
                campus=str(campus or "").strip(), updated_at=_now_iso(), hits=hits,
            ))
        if len(merged) > MAX_RECORDS:
            # 按 updated_at 从旧到新淘汰，只留最新 MAX_RECORDS 条（同一秒的
            # 记录按文件里的先后顺序稳定保留后出现的）。
            ordered = sorted(enumerate(merged), key=lambda pair: pair[1].updated_at)
            keep = {index for index, _record in ordered[-MAX_RECORDS:]}
            merged = [record for index, record in enumerate(merged) if index in keep]
        _save_locked(target, merged)
    return target


def records_for_api() -> list[dict[str, Any]]:
    """给桥接接口/管理界面用的记忆列表：按更新时间从新到旧，带中文存柜方式标签。"""
    records = load_memory()
    records.sort(key=lambda record: record.updated_at, reverse=True)
    return [{
        "person": record.person,
        "person_label": record.person_label,
        "mode": record.mode,
        "mode_label": MODE_LABELS.get(record.mode, record.mode or "—"),
        "raw_address": record.raw_address,
        "point": record.point,
        "campus": record.campus,
        "updated_at": record.updated_at,
        "hits": record.hits,
    } for record in records]


def delete_record(person: str, mode: str, raw_address: str) -> bool:
    """删掉一条记忆，返回是否真的删掉了；参数口径与 records_for_api 一致。"""
    key_person = str(person or "").strip()
    key_mode = str(mode or "").strip()
    key_raw = normalize_raw_address(raw_address)
    if not key_person or not key_raw:
        return False
    target = memory_path()
    with _LOCK:
        records = _load_locked(target)
        kept = [record for record in records
                if not (record.person == key_person and record.mode == key_mode
                        and record.raw_address == key_raw)]
        if len(kept) == len(records):
            return False
        _save_locked(target, kept)
    return True


def clear_records() -> int:
    """清空全部地址记忆，返回清掉的条数（清空后仍保留一个空的记忆文件）。"""
    target = memory_path()
    with _LOCK:
        removed = len(_load_locked(target))
        _save_locked(target, [])
    return removed


def _now_iso() -> str:
    """当前时间的 ISO 秒字符串（本地时区，与待确认报告的时间口径一致）。"""
    return datetime.now().isoformat(timespec="seconds")


def _record_from_payload(payload: Any) -> AddressMemoryRecord | None:
    """把 JSON 里的一条还原成记录；缺关键字段的脏数据直接跳过而不是整份报错。"""
    if not isinstance(payload, dict):
        return None
    person = str(payload.get("person") or "").strip()
    raw_address = normalize_raw_address(payload.get("raw_address"))
    point = str(payload.get("point") or "").strip()
    if not person or not raw_address or not point:
        return None
    try:
        hits = int(payload.get("hits") or 0)
    except (TypeError, ValueError):
        hits = 0
    return AddressMemoryRecord(
        person=person,
        person_label=str(payload.get("person_label") or "").strip() or person,
        mode=str(payload.get("mode") or "").strip(),
        raw_address=raw_address,
        point=point,
        campus=str(payload.get("campus") or "").strip(),
        updated_at=str(payload.get("updated_at") or "").strip(),
        hits=max(0, hits),
    )


def _load_locked(path: Path) -> list[AddressMemoryRecord]:
    """读取并解析记忆文件；任何读取/解析问题都备份成 .bak 后按空记忆处理。"""
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("根节点必须是对象")
        raw_records = payload.get("records")
        if raw_records is None:
            raw_records = []
        if not isinstance(raw_records, list):
            raise ValueError("records 必须是数组")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        _backup_corrupt(path)
        return []
    records: list[AddressMemoryRecord] = []
    for item in raw_records:
        record = _record_from_payload(item)
        if record is not None:
            records.append(record)
    return records


def _backup_corrupt(path: Path) -> None:
    """把损坏的记忆文件改名成 .bak，避免每次读取都重复报错；备份失败只忽略。"""
    try:
        path.replace(path.with_name(f"{path.name}.bak"))
    except OSError:
        pass


def _save_locked(target: Path, records: list[AddressMemoryRecord]) -> None:
    """原子写记忆文件：先写同目录唯一临时文件，再 ``os.replace`` 覆盖。"""
    payload = {
        "version": MEMORY_VERSION,
        "updated_at": _now_iso(),
        "records": [asdict(record) for record in records],
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    # 临时文件名带进程号与线程号：并发写入时互不覆盖（模块锁之外再兜一层）。
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


__all__ = [
    "AddressMemoryRecord",
    "MAX_RECORDS",
    "MEMORY_VERSION",
    "MODE_LABELS",
    "clear_records",
    "delete_record",
    "load_memory",
    "match_record",
    "memory_path",
    "mode_key",
    "normalize_raw_address",
    "person_key",
    "records_for_api",
    "remember",
    "save_memory",
]
