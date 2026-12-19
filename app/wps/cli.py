"""金山 kdocs-cli 的查找、授权状态与命令封装。"""

from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from app.wps.common import (
    HEADER_ROW,
    MAX_SCAN_COL,
    RATE_LIMIT_CODES,
    WRITE_BATCH_CELLS,
    _find_column,
    _is_transient,
    cell_value_text,
)
from app.wps.errors import WpsCloudError
from app.wps import android_runtime

CLI_NAME = "kdocs-cli"

#: 批量执行的整体超时上下限（毫秒）。单条命令按 60 秒预算，整批最多等 7 分钟：
#: 手机上一次上传最多 3~4 分钟量级，再长就是真的卡住了，宁可报超时也不要挂死。
_BATCH_TIMEOUT_PER_CALL_MS = 60_000
_BATCH_TIMEOUT_MIN_MS = 60_000
_BATCH_TIMEOUT_MAX_MS = 420_000


class WpsBatchError(WpsCloudError):
    """批量执行整体失败（至少有一条命令没能拿到可用结果）。

    ``results`` 按入队顺序保留**已执行且解析成功**的结果，未执行/解析失败的
    槽位为 ``None``；``retryable`` 为真表示一条命令都没真正执行过，调用方可以
    安全地把这批命令逐条重跑（读操作尤其需要这条信息）。写了云的命令**绝不**
    依据本异常自动重放。
    """

    def __init__(self, message: str, *, results: list[Any] | None = None,
                 failed_index: int = -1, executed_count: int = 0,
                 retryable: bool = False) -> None:
        super().__init__(message)
        self.results = list(results or [])
        self.failed_index = int(failed_index)
        self.executed_count = int(executed_count)
        self.retryable = bool(retryable)


class _CliBatch:
    """一次批量执行的命令队列（上下文管理器）。

    用法::

        with cli.batch() as b:
            b.call("sheet", "get-sheets-info", params={"file_id": fid})
            results = b.flush()

    只有真正支持批量（APK 原生层）时才合并成一个进程；其它运行环境在
    ``flush()`` 里逐条走原来的单命令路径，行为与未引入批量前完全一致。
    """

    def __init__(self, cli: "KdocsCli") -> None:
        self._cli = cli
        self._calls: list[tuple[tuple[str, ...], Mapping[str, Any] | None]] = []

    def call(self, *args: str, params: Mapping[str, Any] | None = None) -> None:
        """入队一条命令（不立即执行）。"""
        self._calls.append((tuple(str(item) for item in args), params))

    def __len__(self) -> int:
        return len(self._calls)

    def flush(self) -> list[dict[str, Any]]:
        """执行队列里的全部命令，返回按入队顺序排列的解析结果。"""
        calls = self._calls
        self._calls = []
        return self._cli._run_batch(calls)  # noqa: SLF001 - 同模块协作

    def __enter__(self) -> "_CliBatch":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        # 异常退出时丢弃未执行的队列：宁可少发请求，也不要悄悄在退出后补发。
        if exc_type is not None:
            self._calls = []
        return False


def find_cli(explicit: str | os.PathLike[str] | None = None) -> str:
    """按优先级查找 kdocs-cli：显式配置 → 打包内置 → 仓库 vendor → 程序同目录 → PATH。

    APK 内置模式下没有真实可执行文件路径，返回 :data:`android_runtime.RUNTIME_MARKER`；
    真正的 ``proot + kdocs-cli`` 由 Kotlin ``WpsRuntime`` 托管。

    只查 ``kdocs-cli``：Windows 的 ``kdocs-cli.exe`` 分支已随桌面端支持删除，
    本项目只跑 Android / Termux（Linux）。
    """
    if android_runtime.is_android():
        return android_runtime.RUNTIME_MARKER
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.append(Path(bundle) / CLI_NAME)
    # 源码运行：仓库内的 vendor/kdocs-cli/
    repo_vendor = Path(__file__).resolve().parents[2] / "vendor" / "kdocs-cli"
    candidates.append(repo_vendor / CLI_NAME)
    exe_dir = Path(sys.executable).parent
    candidates.append(exe_dir / CLI_NAME)
    found = shutil.which(CLI_NAME)
    if found:
        candidates.append(Path(found))
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    raise WpsCloudError(
        "找不到 kdocs-cli 组件。请确认程序完整安装，或在「云文档同步」里手动指定路径。")

def effective_tables(config: Any) -> dict[str, dict[str, str]]:
    """返回用户当前配置的云端目标表（``wps_tables``），并做结构性校验。

    每个条目必须同时有云端表格名称 ``name`` 与云文档 ID ``file_id``；
    名称与 ID 的**云端一致性**由 :func:`verify_effective_tables` 在实际访问云端
    前调用 ``drive get-file-info`` 校验（改名/删除/重名都要拒绝）。多个本地子表
    不能指向同一个云文档（否则会互相覆盖）。「闪时送下单」的云端名单读取同样
    走这里与 :func:`verify_effective_tables`。
    """
    raw = getattr(config, "wps_tables", None) or {}
    if not isinstance(raw, Mapping):
        raise WpsCloudError("云端表格映射配置格式非法，请重新选择")
    active: dict[str, dict[str, str]] = {}
    incomplete: list[str] = []
    for sheet, conf in raw.items():
        name_key = str(sheet or "").strip()
        if not name_key:
            continue
        if isinstance(conf, str):
            file_id, file_name, drive_id = conf.strip(), "", ""
        elif isinstance(conf, Mapping):
            file_id = str(conf.get("file_id") or "").strip()
            file_name = str(conf.get("name") or conf.get("file_name") or "").strip()
            drive_id = str(conf.get("drive_id") or "").strip()
        else:
            continue
        if not file_id and not file_name:
            continue
        if not file_id or not file_name:
            incomplete.append(name_key)
            continue
        entry = {"file_id": file_id, "name": file_name}
        if drive_id:
            entry["drive_id"] = drive_id
        active[name_key] = entry
    if incomplete:
        raise WpsCloudError(
            "以下子表的云端表格名称/ID 不完整，请重新搜索选择："
            + "、".join(incomplete))
    owners: dict[str, list[str]] = {}
    for sheet, conf in active.items():
        owners.setdefault(conf["file_id"], []).append(sheet)
    duplicated = [(fid, sheets) for fid, sheets in owners.items() if len(sheets) > 1]
    if duplicated:
        detail = "；".join(
            f"{'、'.join(sheets)} 指向同一云文档（file_id={fid}）"
            for fid, sheets in duplicated)
        raise WpsCloudError(
            f"多个本地子表不能指向同一个云端表格，请分别选择：{detail}")
    return active


def _normalize_file_name(value: Any) -> str:
    """云端文件名比对口径：NFKC + 去首尾空白（不做模糊匹配）。"""
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def _extract_file_info(payload: Any, *, fallback_file_id: str = "") -> dict[str, str]:
    """从 ``drive get-file-info`` 的响应里取出 file_id / name / drive_id。"""
    data: Any = payload
    if isinstance(data, Mapping):
        for key in ("detail", "file", "file_info", "fileInfo", "info", "item"):
            nested = data.get(key)
            if isinstance(nested, Mapping):
                data = nested
                break
    if not isinstance(data, Mapping):
        data = {}
    file_id = ""
    for key in ("file_id", "fileId", "fileID", "id", "fid"):
        value = str(data.get(key) or "").strip()
        if value:
            file_id = value
            break
    name = ""
    for key in ("name", "file_name", "fileName", "fname", "title"):
        value = str(data.get(key) or "").strip()
        if value:
            name = value
            break
    drive_id = ""
    for key in ("drive_id", "driveId", "driveID", "drive"):
        value = data.get(key)
        if isinstance(value, Mapping):
            value = value.get("drive_id") or value.get("id")
        text = str(value or "").strip()
        if text:
            drive_id = text
            break
    return {"file_id": file_id or fallback_file_id, "name": name, "drive_id": drive_id}


def search_result_items(payload: Any, *, limit: int = 50) -> list[dict[str, str]]:
    """把 ``drive search-files`` 响应规整成去重后的 ``[{name, file_id, drive_id}]``。"""
    def find_list(node: Any, depth: int = 0) -> list[Any]:
        if depth > 4 or not isinstance(node, Mapping):
            return []
        for key in ("items", "files", "file_list", "fileList", "list"):
            value = node.get(key)
            if isinstance(value, list):
                return value
            if isinstance(value, Mapping):
                found = find_list(value, depth + 1)
                if found:
                    return found
        for key in ("data", "result", "response"):
            value = node.get(key)
            if isinstance(value, Mapping):
                found = find_list(value, depth + 1)
                if found:
                    return found
        return []

    raw_items = list(payload) if isinstance(payload, list) else find_list(payload)
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("type") or item.get("file_type") or "").lower()
        if kind in ("folder", "dir", "directory") or item.get("is_folder") is True:
            continue
        info = _extract_file_info(item)
        name = str(info.get("name") or "").strip()
        file_id = str(info.get("file_id") or "").strip()
        if not name or not file_id or file_id in seen:
            continue
        seen.add(file_id)
        entry = {"name": name, "file_id": file_id}
        drive_id = str(info.get("drive_id") or "").strip()
        if drive_id:
            entry["drive_id"] = drive_id
        result.append(entry)
        if len(result) >= max(1, int(limit)):
            break
    return result


def verify_effective_tables(cli: Any, tables: Mapping[str, Mapping[str, str]]
                            ) -> dict[str, dict[str, str]]:
    """校验生效目标：每个云文档必须仍存在，且云端当前名称等于保存的名称。

    返回规整后的映射（含云端返回的最新 drive_id，如有）。任何一张表读不到、
    改名或名称不符都抛 :class:`WpsCloudError`，绝不悄悄换表或按旧 ID 硬写。
    测试替身若没有提供 ``file_info`` / ``file_info_many``（也没有
    ``get_file_info``）时跳过名称校验，保持离线单元测试替身兼容。
    """
    if not tables:
        return {}
    normalized = {sheet: dict(conf) for sheet, conf in tables.items()}
    file_ids: list[str] = []
    for conf in normalized.values():
        fid = str(conf.get("file_id") or "").strip()
        if fid and fid not in file_ids:
            file_ids.append(fid)

    def _method(obj: Any, attr: str) -> Any:
        try:
            value = getattr(obj, attr, None)
        except Exception:  # noqa: BLE001 - 严格测试替身可能对未知属性抛错
            return None
        return value if callable(value) else None

    many = _method(cli, "file_info_many")
    single = _method(cli, "file_info") or _method(cli, "get_file_info")
    infos: dict[str, Any] = {}
    if callable(many):
        try:
            raw = many(file_ids)
            if isinstance(raw, Mapping):
                infos = {str(k): v for k, v in raw.items()}
        except WpsCloudError:
            raise
    if not infos and file_ids and callable(single):
        for fid in file_ids:
            infos[fid] = single(fid)
    if not infos:
        return normalized

    problems: list[str] = []
    for sheet, conf in normalized.items():
        fid = str(conf.get("file_id") or "").strip()
        expected = str(conf.get("name") or "").strip()
        info = _extract_file_info(infos.get(fid)) if fid in infos else {}
        current_name = _normalize_file_name(info.get("name"))
        if not info or not current_name:
            problems.append(f"{sheet}（云端读不到名称或文件，file_id={fid}）")
            continue
        if current_name != _normalize_file_name(expected):
            problems.append(
                f"{sheet}（保存名称「{expected}」，云端现名「{current_name}」）")
            continue
        if info.get("drive_id"):
            conf["drive_id"] = str(info["drive_id"]).strip()
        if info.get("file_id") and info["file_id"] != fid:
            problems.append(f"{sheet}（云端返回的 file_id 与配置不一致）")
    if problems:
        raise WpsCloudError(
            "以下子表的云端表格名称或 file_id 已变化，请重新搜索选择："
            + "；".join(problems))
    return normalized

def termux_cli_runtime() -> tuple[list[str], dict[str, str]]:
    """Termux/Android 上运行 kdocs-cli 需要的 (命令前缀, 额外环境变量)。

    kdocs-cli 是**静态链接**的 linux/arm64 Go 程序，不经过 Termux 对绝对路径的
    重写（那套机制依赖动态链接器），因此在 Android 上会遇到两个必然失败的问题：

    1. 读不到 ``/etc/resolv.conf``。Android 的 ``/etc`` 是指向只读 ``/system/etc``
       的符号链接，里面没有 resolv.conf；纯 Go 解析器因此退化成只查本机 DNS，
       所有请求都以 ``lookup ... connection refused`` 失败。
       用 ``proot`` 把 Termux 的 resolv.conf 绑定到 ``/etc/resolv.conf`` 解决。
    2. 读不到 ``/etc/ssl/certs/ca-certificates.crt``（Termux 的 CA 包在
       ``$PREFIX/etc/tls/cert.pem``），证书池为空，每个 HTTPS 请求都报
       ``x509: certificate signed by unknown authority``。
       用 ``SSL_CERT_FILE`` 指过去解决。

    非 Termux 环境返回空前缀与空环境变量，桌面端行为完全不变。
    """
    prefix = os.environ.get("PREFIX", "")
    if "com.termux" not in prefix:
        return [], {}
    extra_env: dict[str, str] = {}
    ca_bundle = Path(prefix) / "etc" / "tls" / "cert.pem"
    if ca_bundle.is_file():
        extra_env["SSL_CERT_FILE"] = str(ca_bundle)
    resolv_conf = Path(prefix) / "etc" / "resolv.conf"
    proot = shutil.which("proot")
    # 只有当系统真的缺 /etc/resolv.conf 时才套 proot（有则无需付出开销）。
    if proot and resolv_conf.is_file() and not Path("/etc/resolv.conf").exists():
        return [proot, "-b", f"{resolv_conf}:/etc/resolv.conf"], extra_env
    return [], extra_env

class KdocsCli:
    """kdocs-cli 的最小封装。"""

    def __init__(self, cli_path: str | os.PathLike[str] | None = None,
                 *, timeout: int = 300, token: str | None = None) -> None:
        self.path = find_cli(cli_path)
        self.timeout = timeout
        self.token = token or os.environ.get("KINGSOFT_DOCS_TOKEN")
        #: 本实例一共发起过多少次 kdocs-cli 调用（含重试 attempt）。
        #: 一次云同步 = 几十次调用 × App 每次新起 proot 进程的固定开销，
        #: 日志里报出来才能判断“慢”是调用次数还是平台本身变慢（2026-11-30）。
        self.call_count = 0
        #: 真正启动过多少次 ``proot + kdocs-cli`` 进程。批量执行时一条进程能跑
        #: 多条命令，这个数才是“慢在起进程”的直接证据（2026-12 批量执行）。
        self.process_count = 0
        #: 批量执行诊断日志回调（可空）；批量失败时用它把“已执行几条”写进日志。
        self._batch_log: Any = None

    # ---- 批量执行 ----

    @staticmethod
    def batch_supported() -> bool:
        """当前运行环境是否支持「一条进程跑多条命令」。

        只有 APK 内置模式（Kotlin ``WpsRuntime.runBatchJson``）支持；Termux /
        桌面走 subprocess，起进程本来就便宜，保持逐条执行最省事、行为不变。
        """
        try:
            return bool(android_runtime.is_android() and android_runtime.supports_batch())
        except Exception:  # noqa: BLE001 - 能力探测失败一律按“不支持”处理
            return False

    def batch(self) -> _CliBatch:
        """返回一个批量执行队列上下文（见 :class:`_CliBatch`）。"""
        return _CliBatch(self)

    def _run_batch(self, calls: list[tuple[tuple[str, ...], Mapping[str, Any] | None]]
                   ) -> list[dict[str, Any]]:
        """执行一批命令；支持批量时合并成一个进程，否则逐条执行。

        失败语义：
        * 一条都没真正执行（进程没起来/超时在第一条之前）→ ``retryable=True``，
          调用方可以安全地把整批按读操作重跑；
        * 执行到中间失败 → 已完成部分按解析结果返回，失败的槽位为 ``None``，
          **绝不自动重放**已发出的命令。
        """
        if not calls:
            return []
        if len(calls) == 1 or not self.batch_supported():
            return [self._run(*args, params=params) for args, params in calls]
        self.process_count = int(getattr(self, "process_count", 0)) + 1
        timeout_ms = max(_BATCH_TIMEOUT_MIN_MS,
                         min(_BATCH_TIMEOUT_MAX_MS,
                             len(calls) * _BATCH_TIMEOUT_PER_CALL_MS))
        payload = [{"args": list(args), "params": params} for args, params in calls]
        try:
            raw_results = android_runtime.run_cli_batch(payload, timeout_ms=timeout_ms)
        except android_runtime.AndroidRuntimeError as exc:
            # 与单条路径同口径：原生层不可用/崩溃统一转成 WpsCloudError。
            # 一条命令都没执行，因此整批可按读操作安全重跑。
            raise WpsBatchError(f"批量执行不可用（{exc.error_code}）：{exc}",
                                executed_count=0, retryable=True) from exc
        by_index = {item.index: item for item in raw_results}
        parsed: list[dict[str, Any] | None] = []
        failed_index = -1
        for index, (args, _params) in enumerate(calls):
            item = by_index.get(index)
            if item is None or not item.executed:
                parsed.append(None)
                if failed_index < 0:
                    failed_index = index
                continue
            self.call_count = int(getattr(self, "call_count", 0)) + 1
            try:
                parsed.append(self._parse_cli_output(
                    item.stdout, item.stderr, args,
                    exit_code=item.exit_code, timed_out=item.timed_out,
                    error_code=item.error_code))
            except WpsCloudError:
                parsed.append(None)
                if failed_index < 0:
                    failed_index = index
        if failed_index >= 0:
            executed = sum(1 for item in raw_results if item.executed)
            retryable = executed == 0
            if log := getattr(self, "_batch_log", None):
                log(f"批量执行未全部成功（已执行 {executed}/{len(calls)} 条）；"
                    + ("整批未执行，可按读操作重跑" if retryable
                       else "已发出的命令不会自动重放"))
            raise WpsBatchError(
                f"批量执行失败（第 {failed_index + 1}/{len(calls)} 条未拿到结果；"
                f"已执行 {executed} 条，其中 {sum(1 for p in parsed if p is not None)} "
                "条解析成功）",
                results=parsed, failed_index=failed_index,
                executed_count=executed, retryable=retryable)
        return [item or {} for item in parsed]

    # ---- 批量读便捷方法（多张表 / 多个区域一次取） ----

    def sheets_info_many(self, file_ids: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
        """批量读多张表的子表信息；不支持批量时逐条执行。

        返回 ``{file_id: sheetsInfo}``；某张表读不到时为 ``[]``（与 ``sheets_info``
        语义一致，由调用方给出“不可读”警告）。
        """
        unique: list[str] = []
        for fid in file_ids:
            if fid not in unique:
                unique.append(fid)
        if len(unique) <= 1:
            return {fid: self.sheets_info(fid) for fid in unique}
        if not self.batch_supported():
            return {fid: self.sheets_info(fid) for fid in unique}
        try:
            with self.batch() as batch:
                for fid in unique:
                    batch.call("sheet", "get-sheets-info", params={"file_id": fid})
                results = batch.flush()
        except WpsBatchError as exc:
            # 读表是幂等的：整批一条都没执行时退回逐条读；部分执行时结果不可信，
            # 如实报错让上层按“本表不可读”处理（宁可少写也不要拿错表写）。
            if not exc.retryable:
                raise
            return {fid: self.sheets_info(fid) for fid in unique}
        out: dict[str, list[dict[str, Any]]] = {}
        for fid, data in zip(unique, results):
            detail = data.get("detail") or {}
            out[fid] = detail.get("sheetsInfo") or []
        return out

    def read_grids_many(
        self,
        specs: Sequence[dict[str, Any]],
    ) -> list[dict[tuple[int, int], Any]]:
        """批量读多个矩形区域（同库不同表也行）；不支持批量时逐条执行。

        ``specs`` 每项：``{"file_id", "worksheet_id", "row_from", "row_to",
        "col_from", "col_to", "with_format": bool}``。
        """
        def one(spec: dict[str, Any]) -> dict[tuple[int, int], Any]:
            return self.read_grid(
                spec["file_id"], int(spec["worksheet_id"]),
                int(spec["row_from"]), int(spec["row_to"]),
                int(spec["col_from"]), int(spec["col_to"]),
                with_format=bool(spec.get("with_format")))

        if len(specs) <= 1 or not self.batch_supported():
            return [one(spec) for spec in specs]
        try:
            with self.batch() as batch:
                for spec in specs:
                    batch.call("sheet", "get-range-data", params={
                        "file_id": spec["file_id"],
                        "worksheet_id": int(spec["worksheet_id"]),
                        "range": {
                            "rowFrom": int(spec["row_from"]),
                            "rowTo": int(spec["row_to"]),
                            "colFrom": int(spec["col_from"]),
                            "colTo": int(spec["col_to"]),
                        }})
                results = batch.flush()
        except WpsBatchError as exc:
            # 读区域同样幂等：只有「一条都没执行」才退回逐条；部分执行如实报错。
            if not exc.retryable:
                raise
            return [one(spec) for spec in specs]
        out = []
        for spec, data in zip(specs, results):
            out.append(self._grid_from_payload(data, with_format=bool(spec.get("with_format"))))
        return out

    def _grid_from_payload(self, data: dict[str, Any],
                           *, with_format: bool) -> dict[tuple[int, int], Any]:
        """把一次 ``get-range-data`` 的响应解析成网格（与 ``read_grid`` 同口径）。"""
        if not isinstance(data, dict) or not isinstance(data.get("detail"), dict):
            raise WpsCloudError(f"表格内容读取失败：{str(data)[:200]}")
        cells = data["detail"].get("rangeData") or []
        grid: dict[tuple[int, int], Any] = {}
        for cell in cells:
            if not isinstance(cell, dict):
                continue
            text = self._cell_text(cell)
            if text == "":
                continue
            key = self._cell_origin(cell)
            if with_format:
                grid[key] = {"text": text,
                             "fill": (cell.get("cell_background_color")
                                      or cell.get("fill") or "")}
                continue
            grid[key] = text
        return grid

    def read_cell_formats_many(self, specs: Sequence[dict[str, Any]]
                               ) -> list[dict[str, Any] | None]:
        """批量读多个单元格的完整格式（1-based 行列）。

        ``specs`` 每项：``{"file_id", "worksheet_id", "row", "col"}``。返回值与
        ``read_cell_format`` 一致（空单元格为 ``None``）。用于 ``learn_row_format``
        在没有缓存底色时逐列读格式——那是最容易把调用次数放大的一步。
        """
        def one(spec: dict[str, Any]) -> dict[str, Any] | None:
            return self.read_cell_format(spec["file_id"], int(spec["worksheet_id"]),
                                         int(spec["row"]), int(spec["col"]))

        if len(specs) <= 1 or not self.batch_supported():
            return [one(spec) for spec in specs]
        try:
            with self.batch() as batch:
                for spec in specs:
                    batch.call("sheet", "get-range-data", params={
                        "file_id": spec["file_id"],
                        "worksheet_id": int(spec["worksheet_id"]),
                        "range": {
                            "rowFrom": int(spec["row"]) - 1,
                            "rowTo": int(spec["row"]) - 1,
                            "colFrom": int(spec["col"]) - 1,
                            "colTo": int(spec["col"]) - 1,
                        }})
                results = batch.flush()
        except WpsBatchError as exc:
            if not exc.retryable:
                raise
            return [one(spec) for spec in specs]
        out: list[dict[str, Any] | None] = []
        for data in results:
            detail = data.get("detail") if isinstance(data, dict) else None
            cells = (detail or {}).get("rangeData") or []
            picked = None
            for cell in cells:
                if isinstance(cell, dict) and self._cell_text(cell):
                    picked = cell
                    break
            out.append(picked)
        return out

    # ---- 底层 ----

    def _run(self, *args: str, params: Mapping[str, Any] | None = None,
             retries: int = 2) -> dict[str, Any]:
        """调用 kdocs-cli 并解析 JSON。

        网络抖动（TLS handshake timeout / connection reset）会重试 ``retries`` 次 ——
        实测写入过程中偶发 TLS 超时，一次失败就让整张表判定失败代价太大。
        接口业务错误（code != 0）不重试。
        """
        last_error: WpsCloudError | None = None
        for attempt in range(retries + 1):
            try:
                return self._run_once(*args, params=params)
            except WpsCloudError as exc:
                if not _is_transient(exc):
                    raise
                last_error = exc
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
        assert last_error is not None
        raise last_error

    def _run_once(self, *args: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        self.call_count = int(getattr(self, "call_count", 0)) + 1
        self.process_count = int(getattr(self, "process_count", 0)) + 1
        # APK 内置模式：命令行、proot、DNS/CA、保留 token 都由 Kotlin 处理。
        if android_runtime.is_android():
            try:
                result = android_runtime.run_cli(
                    args, params, timeout_ms=max(1, int(self.timeout)) * 1000)
            except android_runtime.AndroidRuntimeError as exc:
                raise WpsCloudError(
                    f"Android 运行时不可用（{exc.error_code}）：{exc}") from exc
            return self._parse_cli_output(
                result.stdout, result.stderr, args,
                exit_code=result.exit_code, timed_out=result.timed_out,
                error_code=result.error_code)

        # Termux/Android 需要 proot 绑 resolv.conf + SSL_CERT_FILE；桌面端两项都为空。
        prefix, extra_env = termux_cli_runtime()
        cmd = [*prefix, self.path, *args]
        if self.token:
            cmd += ["--token", self.token]
        tmp: str | None = None
        if params is not None:
            # 关键：参数走临时文件，避免命令行长度上限（约 128 KiB）
            fd, tmp = tempfile.mkstemp(prefix="kdocs-", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(params, fh, ensure_ascii=False)
            cmd += ["--file", tmp]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=self.timeout,
                                  env={**os.environ, **extra_env} if extra_env else None)
        except FileNotFoundError as exc:
            raise WpsCloudError(f"无法执行 kdocs-cli：{exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise WpsCloudError(f"kdocs-cli 超时（{self.timeout}s）：{' '.join(args)}") from exc
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

        return self._parse_cli_output(
            proc.stdout or "", proc.stderr or "", args,
            exit_code=proc.returncode, timed_out=False, error_code=None)

    def _parse_cli_output(self, stdout: str, stderr: str, args: tuple[str, ...], *,
                          exit_code: int, timed_out: bool = False,
                          error_code: str | None = None) -> dict[str, Any]:
        """解析 kdocs-cli 的 JSON 输出；桌面与 Android 两条路径共用。"""
        if timed_out:
            raise WpsCloudError(f"kdocs-cli 超时（{self.timeout}s）：{' '.join(args)}")
        raw = (stdout or "").strip()
        payload: dict[str, Any] | None = None
        if raw.startswith("{"):
            try:
                payload, _ = json.JSONDecoder().raw_decode(raw)
            except json.JSONDecodeError:
                payload = None
        if payload is None:
            hint = (stderr or raw or "").strip()[:300]
            if error_code:
                hint = f"{error_code}: {hint}".strip(": ")
            raise WpsCloudError(f"kdocs-cli 无有效输出（exit {exit_code}）：{hint}")
        # 注意：CLI 在接口报错时退出码仍可能是 0，必须看 code 字段
        code = payload.get("code")
        if code in RATE_LIMIT_CODES:
            # 429001 = 当日总量用尽；429002 = 短时间频繁触发，均次日 08:00 恢复。
            # 接口返回的 reset_at 时区口径不稳定（实测与提示文案差 8 小时），
            # 因此只显示"还有多久"，不显示具体时点，避免误导。
            detail = payload.get("data") or {}
            when = ""
            reset_at = detail.get("reset_at")
            if isinstance(reset_at, (int, float)) and reset_at > 0:
                remain = reset_at - _dt.datetime.now().timestamp()
                if remain > 0:
                    hours, minutes = divmod(int(remain // 60), 60)
                    when = f"，约 {hours} 小时 {minutes} 分钟后恢复"
            elif detail.get("retry_after"):
                when = f"，约 {int(detail['retry_after']) // 60} 分钟后可再试"
            raise WpsCloudError(
                "今日云文档调用额度已用尽（金山接口限流）"
                f"{when}。这不是程序故障：读表、写表、搜索都会受限，"
                "本地排单任务不受影响。")
        if code not in (0, None):
            raise WpsCloudError(
                f"云文档接口返回 code={code}：{payload.get('message') or payload.get('msg')}")
        data = payload.get("data", payload)
        return data if isinstance(data, dict) else {"data": data}
    # ---- 认证 ----

    def authenticated(self) -> bool:
        """kdocs-cli 是否已授权（跑 ``auth status``）；命令缺失或超时按未授权处理。"""
        if android_runtime.is_android():
            try:
                return android_runtime.auth_status()
            except android_runtime.AndroidRuntimeError as exc:
                raise WpsCloudError(
                    f"Android 运行时不可用（{exc.error_code}）：{exc}") from exc
        try:
            proc = subprocess.run([self.path, "auth", "status"],
                                  capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return False
        try:
            return bool(json.loads(proc.stdout.strip()).get("authenticated"))
        except (json.JSONDecodeError, AttributeError):
            return False

    def login_argv(self) -> list[str]:
        """返回可交给调用方在终端/新窗口里执行的授权命令。

        在 Termux/Android 上会带上 ``proot`` 前缀：``auth login`` 原本会因 Android
        seccomp 拦截 ``faccessat2`` 而以 ``SIGSYS: bad system call`` 崩溃，
        proot 接管系统调用后即可正常走完 OAuth 流程。

        APK 内置模式不走这里：授权由 Kotlin ``WpsRuntime.authorize`` 拉起浏览器。
        """
        if android_runtime.is_android():
            raise WpsCloudError(
                "APK 内置模式的 WPS 授权请调用 WpsRuntime.authorize()")
        prefix, _ = termux_cli_runtime()
        return [*prefix, self.path, "auth", "login"]

    def login_env(self) -> dict[str, str] | None:
        """授权命令需要的环境变量（Termux 下需要 ``SSL_CERT_FILE``），无需时返回 None。"""
        if android_runtime.is_android():
            return None
        _, extra_env = termux_cli_runtime()
        return {**os.environ, **extra_env} if extra_env else None

    def logout(self) -> bool:
        """退出授权；成功返回 True。Android 模式走 Kotlin WpsRuntime.logout。"""
        if android_runtime.is_android():
            return android_runtime.logout().ok
        prefix, extra_env = termux_cli_runtime()
        try:
            proc = subprocess.run([*prefix, self.path, "auth", "logout"],
                                  capture_output=True, text=True, timeout=60,
                                  env={**os.environ, **extra_env} if extra_env else None)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return proc.returncode == 0

    # ---- 表格读写 ----

    def sheets_info(self, file_id: str) -> list[dict[str, Any]]:
        """读取在线表格的子表信息列表（``sheetsInfo``）；读不到返回空列表。"""
        data = self._run("sheet", "get-sheets-info", params={"file_id": file_id})
        detail = data.get("detail") or {}
        return detail.get("sheetsInfo") or []

    def read_grid(self, file_id: str, worksheet_id: int,
                  row_from: int, row_to: int,
                  col_from: int, col_to: int,
                  *, with_format: bool = False) -> dict[tuple[int, int], str]:
        """读取矩形区域，返回 {(0-based 行, 0-based 列): 值文本}。

        值文本**优先取单元格原值** ``originalCellValue``，``cellText``（显示文本）
        只作兜底：12 位电话被平台按数字存下后，显示文本是科学计数
        ``1.59679E+11``（信息已经丢了），原值仍是 ``159678999961`` —— 用显示文本
        做人键会把同一个人算成另一个人（2026-10-12 医学院中餐事故）。老接口/老
        响应里没有原值字段时退回显示文本，行为与引入原值读取之前一致。

        接口返回里没有 ``detail`` 说明这张表读不了（例如是二进制 xlsx 而非在线
        表格），此时抛错而不是返回空结果 —— 否则调用方会把"读不了"误判成"表是空的"。
        """
        data = self._run("sheet", "get-range-data", params={
            "file_id": file_id, "worksheet_id": worksheet_id,
            "range": {"rowFrom": row_from, "rowTo": row_to,
                      "colFrom": col_from, "colTo": col_to}})
        if not isinstance(data, dict) or not isinstance(data.get("detail"), dict):
            raise WpsCloudError(
                f"表格内容读取失败（file_id={file_id}）：{str(data)[:200]}")
        cells = data["detail"].get("rangeData") or []
        grid: dict[tuple[int, int], str] = {}
        for cell in cells:
            if not isinstance(cell, dict):
                continue
            text = self._cell_text(cell)
            if text == "":
                continue
            key = self._cell_origin(cell)
            if with_format:
                grid[key] = {"text": text,
                             "fill": (cell.get("cell_background_color")
                                      or cell.get("fill") or "")}
                continue
            grid[key] = text
        return grid

    def read_grid_with_formulas(self, file_id: str, worksheet_id: int,
                                row_from: int, row_to: int,
                                col_from: int, col_to: int,
                                ) -> tuple[dict[tuple[int, int], str],
                                           dict[tuple[int, int], str]]:
        """一次请求同时取回**值文本**与**公式本体**（回读校验用）。

        接口的单格响应本来就同时带 ``cellText``（显示值）和 ``fmlaText``（公式），
        以前回读校验要连读两遍同一区域（``read_grid`` + ``read_formulas``），
        白白多一次往返 —— APK 里每次往返都要新起一个 proot 进程，代价很实。
        """
        data = self._run("sheet", "get-range-data", params={
            "file_id": file_id, "worksheet_id": worksheet_id,
            "range": {"rowFrom": row_from, "rowTo": row_to,
                      "colFrom": col_from, "colTo": col_to}})
        if not isinstance(data, dict) or not isinstance(data.get("detail"), dict):
            raise WpsCloudError(
                f"表格内容读取失败（file_id={file_id}）：{str(data)[:200]}")
        cells = data["detail"].get("rangeData") or []
        grid: dict[tuple[int, int], str] = {}
        formulas: dict[tuple[int, int], str] = {}
        for cell in cells:
            if not isinstance(cell, dict):
                continue
            key = self._cell_origin(cell)
            text = self._cell_text(cell)
            if text != "":
                grid[key] = text
            formula = cell.get("fmlaText")
            if formula:
                formulas[key] = str(formula)
        return grid, formulas

    @staticmethod
    def _cell_origin(cell: Mapping[str, Any]) -> tuple[int, int]:
        """单元格的 ``(0-based 行, 0-based 列)``，兼容两种接口响应字段。

        * 旧响应（2026-09 及以前）：``originRow`` / ``originCol``；
        * 新响应（2026-11 起）：``rowFrom`` / ``colFrom``，旧字段整体消失。

        只认旧字段会让**每个格子都落到 (0,0)**：表头读成空、日期列找不到、
        人也匹配不上（2026-11-29 事故，WPS 平台接口升级）。因此两种都必须认，
        且缺失时退回 0 的行为保持不变（老响应/异常数据不应抛错）。
        """
        row = cell.get("originRow")
        if row is None:
            row = cell.get("rowFrom", 0)
        col = cell.get("originCol")
        if col is None:
            col = cell.get("colFrom", 0)
        try:
            return int(row or 0), int(col or 0)
        except (TypeError, ValueError):
            return 0, 0

    @staticmethod
    def _cell_text(cell: Mapping[str, Any]) -> str:
        """从接口的单格数据里取出**值文本**（优先原值，显示文本兜底）。"""
        original = cell.get("originalCellValue")
        if original not in (None, ""):
            return cell_value_text(original)
        return cell_value_text(cell.get("cellText"))

    def read_row(self, file_id: str, worksheet_id: int, row: int,
                 col_from: int = 0, col_to: int = MAX_SCAN_COL - 1) -> dict[int, str]:
        """读一整行，返回 {0-based 列号: 文本}（表头解析用，避免坐标元组混淆）。

        ``row`` 为 **1-based** 行号（与 Excel 一致）。
        """
        grid = self.read_grid(file_id, worksheet_id, row - 1, row - 1, col_from, col_to)
        return {col: text for (_r, col), text in grid.items()}

    def find_column(self, file_id: str, worksheet_id: int, names: Sequence[str],
                    row: int = HEADER_ROW) -> int | None:
        """按表头文字找列，返回 **1-based** 列号；找不到返回 None。"""
        return _find_column(self.read_row(file_id, worksheet_id, row), names)

    def write_cells(self, file_id: str, worksheet_id: int,
                    cells: Sequence[Mapping[str, Any]]) -> None:
        """写入多个单元格，自动按接口上限分批。

        cells 每项：{"row": 1-based 行, "col": 1-based 列, "value": str}

        实测：``update-range-data`` 单次 ``rangeData`` 最多 **100** 项，超出返回
        ``400001 rangeData length N exceeds limit 100``。排单表追加新客户时
        单元格数很容易过百（东湖中餐一次 25 人 ≈ 175 格），因此这里必须分批。
        """
        if not cells:
            return
        pending = list(cells)
        for start in range(0, len(pending), WRITE_BATCH_CELLS):
            batch = pending[start:start + WRITE_BATCH_CELLS]
            range_data = [{
                "opType": "formula",
                "rowFrom": int(c["row"]) - 1, "rowTo": int(c["row"]) - 1,
                "colFrom": int(c["col"]) - 1, "colTo": int(c["col"]) - 1,
                "formula": str(c["value"]),
            } for c in batch]
            self._run("sheet", "update-range-data", params={
                "file_id": file_id, "worksheet_id": worksheet_id,
                "rangeData": range_data})

    def read_formulas(self, file_id: str, worksheet_id: int,
                      row_from: int, row_to: int,
                      col_from: int, col_to: int) -> dict[tuple[int, int], str]:
        """读取指定区域的公式本体（而不是计算后的显示值）。"""
        data = self._run("sheet", "get-range-data", params={
            "file_id": file_id, "worksheet_id": worksheet_id,
            "range": {"rowFrom": row_from, "rowTo": row_to,
                      "colFrom": col_from, "colTo": col_to}})
        cells = (data.get("detail") or {}).get("rangeData") or {}
        return {self._cell_origin(c): str(c["fmlaText"])
                for c in cells if isinstance(c, dict) and c.get("fmlaText")}

    # ---- 格式 ----

    def insert_rows(self, file_id: str, worksheet_id: int, *,
                    row: int, count: int) -> None:
        """在 1-based 行号 ``row`` 之前插入 ``count`` 个空行。

        新行占据 row..row+count-1，原有内容（含公式、底色）整体下移。
        接口参数是 0-based 闭区间：row_from = row_to = row - 1 + count - 1。
        """
        if count <= 0:
            return
        self._run("sheet", "insert-rows-cols", params={
            "file_id": file_id, "worksheet_id": worksheet_id, "type": "row",
            "row_from": row - 1, "row_to": row - 1 + count - 1})

    def delete_rows(self, file_id: str, worksheet_id: int, *,
                    row: int, count: int) -> None:
        """删除 1-based 行号 ``row`` 起的 ``count`` 行（插入失败时的回滚手段）。"""
        if count <= 0:
            return
        self._run("sheet", "delete-range-data", params={
            "file_id": file_id, "worksheet_id": worksheet_id,
            "range_data": [{
                "col_from": 0, "col_to": 16383,
                "row_from": row - 1, "row_to": row - 1 + count - 1}],
            "shift_type": "shift_up"})

    def delete_columns(self, file_id: str, worksheet_id: int, *,
                       column: int, rows: int) -> None:
        """删除一整列（排序辅助列的收尾清理）。``column`` 为 1-based 列号。

        辅助列一定在该表所有内容列的右侧，所以左移删除不会动到任何数据。
        """
        self._run("sheet", "delete-range-data", params={
            "file_id": file_id, "worksheet_id": worksheet_id,
            "range_data": [{
                "col_from": column - 1, "col_to": column - 1,
                "row_from": 0, "row_to": max(0, rows - 1)}],
            "shift_type": "shift_left"})

    def write_format_ops(self, file_id: str, worksheet_id: int,
                         ops: Sequence[Mapping[str, Any]]) -> None:
        """批量写格式操作（opType=format），按接口单次上限自动分批。"""
        if not ops:
            return
        pending = [dict(op) for op in ops]
        for start in range(0, len(pending), WRITE_BATCH_CELLS):
            self._run("sheet", "update-range-data", params={
                "file_id": file_id, "worksheet_id": worksheet_id,
                "rangeData": pending[start:start + WRITE_BATCH_CELLS]})

    def read_cell_format(self, file_id: str, worksheet_id: int,
                         row: int, col: int) -> dict[str, Any] | None:
        """读取单个单元格的格式（1-based 行列）；空单元格返回 None。

        只用于"学一行参考格式"。注意：**只有带内容的格才会被接口返回**，
        所以调用方要挑一个确实有值的格子。
        """
        data = self._run("sheet", "get-range-data", params={
            "file_id": file_id, "worksheet_id": worksheet_id,
            "range": {"rowFrom": row - 1, "rowTo": row - 1,
                      "colFrom": col - 1, "colTo": col - 1}})
        detail = data.get("detail") if isinstance(data, dict) else None
        cells = (detail or {}).get("rangeData") or []
        for cell in cells:
            if isinstance(cell, dict) and self._cell_text(cell):
                return cell
        return None

    def sort_range(self, file_id: str, worksheet_id: int, *, range_ref: str,
                   key: str, order: str = "asc", header: bool = True,
                   key2: str | None = None, order2: str | None = None) -> None:
        """原地排序（供后续功能使用）。``range_ref`` 形如 ``A3:L42``。"""
        params: dict[str, Any] = {
            "file_id": file_id, "worksheet_id": worksheet_id,
            "range": range_ref, "key": key, "order": order, "header": header}
        if key2:
            params["key2"] = key2
        if order2:
            params["order2"] = order2
        self._run("sheet", "range-sort", params=params)

    def file_info(self, file_id: str) -> dict[str, str]:
        """按 file_id 取云端文件信息（至少含 name / file_id / drive_id）。"""
        data = self._run("drive", "get-file-info", params={"file_id": file_id})
        return _extract_file_info(data, fallback_file_id=file_id)

    def file_info_many(self, file_ids: Sequence[str]) -> dict[str, dict[str, str]]:
        """批量按 file_id 取文件信息；支持批量时合并成一条进程。"""
        unique: list[str] = []
        for fid in file_ids:
            text = str(fid or "").strip()
            if text and text not in unique:
                unique.append(text)
        if not unique:
            return {}
        if len(unique) == 1 or not self.batch_supported():
            return {fid: self.file_info(fid) for fid in unique}
        try:
            with self.batch() as batch:
                for fid in unique:
                    batch.call("drive", "get-file-info", params={"file_id": fid})
                results = batch.flush()
        except WpsBatchError as exc:
            if not exc.retryable:
                raise
            return {fid: self.file_info(fid) for fid in unique}
        return {fid: _extract_file_info(data or {}, fallback_file_id=fid)
                for fid, data in zip(unique, results)}

    def search_files(self, keyword: str, *, page_size: int = 50,
                     page_token: str = "") -> dict[str, Any]:
        """按关键词搜索云文档（文件名匹配）；返回接口原始 data 字典。"""
        text = str(keyword or "").strip()
        if not text:
            raise WpsCloudError("搜索关键词不能为空")
        params: dict[str, Any] = {
            "keyword": text, "type": "file_name", "file_type": "file",
            "page_size": max(1, min(500, int(page_size))),
        }
        if page_token:
            params["page_token"] = page_token
        return self._run("drive", "search-files", params=params)

    def list_files(self, drive_id: str, parent_id: str = "0",
                   page_size: int = 200) -> list[dict[str, Any]]:
        """列出云盘目录下的文件；接口两种返回形态都兼容，取不到时返回空列表。"""
        data = self._run("drive", "list-files", params={
            "drive_id": drive_id, "parent_id": parent_id, "page_size": page_size})
        return data.get("data", {}).get("items") or data.get("items") or []
