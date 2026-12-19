"""Application configuration persistence (non-sensitive values only)."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Dict, Optional


APP_NAME = "yikou-light-food"
MIN_SPLIT_RATIO = 0.30
MAX_SPLIT_RATIO = 0.55
_CONFIG_SAVE_LOCK = threading.RLock()

#: 出厂默认值的迁移版本号。`sss_max_workers` / `sss_read_timeout_s` 在界面上从来
#: 没有入口，杭电地址顺序出厂后也不会自动更新；旧配置里保存的只可能是**当时的
#: 出厂默认**。直接改默认值对已有安装无效（`load()` 会把磁盘上的旧值原样读回来），
#: 因此用这个版本号做**一次性**迁移：只把仍等于旧出厂默认的取值搬到新默认，用户
#: 显式改过的其它取值（2、6、12、20…）一律保留。旧配置缺这个键 → 视为 0（迁移前）。
DEFAULTS_REVISION = 5

#: v0 → v1：下单并发 4 → 8、读取超时 20 → 30 秒。
#: v1 → v2：下单并发 8 → 4（读取超时 30 秒不变）。
#: v2 → v3：下单并发 4 → 1（默认串行；读取超时 30 秒不变）。
#: v3 → v4：下单并发 1 → 4，提交节流 2.5 秒 → 0（关闭节流），回到提速取向。
#: v4 → v5：杭电取餐点地址顺序「北门、东1门」→「北门、东门、西区」（后台 2026-11
#: 起地址规则改成三个取餐点，见 `DEFAULT_ADDRESS_ORDER`）。
#: 并发依据：平台的建单路径存在偶发内部异常（`IndexOutOfBoundsException` 等），
#: 且失败比例与提交节奏无关——放慢提交并不能减少失败。因此出厂按并发 4 路、不限速；
#: 需要串行或另行节流时把 `sss_max_workers` 配成 1、`sss_submit_min_interval_s`
#: 配成非 0 即可（两个字段都没有界面入口，改 config.json 生效，上限分别 20 / 60）。
_V1_DEFAULT_SSS_MAX_WORKERS = 8
_V2_DEFAULT_SSS_MAX_WORKERS = 4
_V3_DEFAULT_SSS_MAX_WORKERS = 1
_LEGACY_DEFAULT_SSS_READ_TIMEOUT_S = 20.0
_DEFAULT_SSS_MAX_WORKERS = 4
_DEFAULT_SSS_READ_TIMEOUT_S = 30.0
#: 并发路数上限（夹紧用）。失败比例与提交节奏无关（见上），上限保留 20
#: 供受控实验；放开上限前先看 ``design/SSS-对账提速与并发.md``。
_SSS_MAX_WORKERS_CEILING = 20
#: 闪时送建单提交的全局最小间隔（秒）：相邻两次 POST 起点至少间隔该值。
#: 用途是给平台建单留出固定节奏；间隔**只在运行期按这个配置值生效**，不会因为
#: 平台返回内部异常（IndexOutOfBoundsException 等）自动放宽——内部异常只代表
#: “结果待对账”，既不是受理超速的证据，也不代表订单未创建。出厂 0（关闭节流）。
_DEFAULT_SSS_SUBMIT_MIN_INTERVAL_S = 0.0
_V3_DEFAULT_SSS_SUBMIT_MIN_INTERVAL_S = 2.5
_SSS_SUBMIT_MIN_INTERVAL_CEILING_S = 60.0
#: 本地排单工作簿里固定参与云同步的 8 个子表（顺序即界面展示顺序）。
WPS_LOCAL_SHEETS = (
    "东湖中餐", "衣锦中餐", "医学院中餐", "杭电午餐",
    "东湖晚餐", "衣锦晚餐", "医学院晚餐", "杭电晚餐",
)

# 本地排单子表 -> 云端排单表（{name: 云端文件名, file_id: 云文档 ID}）。
# 表名映射来自用户确认：本地「衣锦」= 云端「校门口」（云端表标题写的是「衣锦汇总」）。
# 允许用户在「云文档同步」页签里按名称搜索并重新选择；未配置的子表不上传。
DEFAULT_WPS_TABLES: Dict[str, Dict[str, str]] = {
    "东湖中餐": {"name": "东湖午餐9月.xlsx",
                 "file_id": "fr2FrpFVMrM8poHaSHFK1xAsmSSBMspye"},
    "衣锦中餐": {"name": "校门口午餐9月.xlsx",
                 "file_id": "amqzgcXVMrMWopCdyxkJrxnqzcQ8UbaJG"},
    "医学院中餐": {"name": "医学院午餐9月.xlsx",
                   "file_id": "qvuPzdurK1MyKwL2weiZ1xF8RzdijFdaJ"},
    # 杭电午餐9月.xlsx（协作者维护，2026-10-07 用 kdocs-cli 搜索确认）。
    # 杭电晚餐暂不配置：店家还没开放晚餐（云端虽有《杭电晚餐9月.xlsx》，
    # 但正式开放后确认再用同一行格式补上即可）。
    "杭电午餐": {"name": "杭电午餐9月.xlsx",
                 "file_id": "bDV7kDE3nxMmpbLBEXvL1xeYd5SMMSTRn"},
    "东湖晚餐": {"name": "东湖晚餐9月.xlsx",
                 "file_id": "noJa93Xq9xM62hfVqj6UrxEmgLjAHmqka"},
    "衣锦晚餐": {"name": "校门口晚餐9月.xlsx",
                 "file_id": "mAc5hDw1q1MV33kW8JE7xxnnW1KEdYc1V"},
    "医学院晚餐": {"name": "医学院晚餐9月.xlsx",
                   "file_id": "PpnGwh9ERxMRByaRp2EHrxUgCDjP4kZpA"},
}


# 云端表「列B（地址）」的规定顺序（用户 2026-09-15 口述）。
# 列表里没有的地址一律排到表格最后面；**空列表 = 按地址自然升序**（医学院用这种）。
DEFAULT_ADDRESS_ORDER: Dict[str, list] = {
    "东湖中餐": (["小", "大西"]
               + [f"A{i}" for i in range(1, 7)]
               + [f"b{i}" for i in range(1, 13)]
               + [f"C{i}" for i in range(1, 13)]
               + [f"D{i}" for i in range(1, 13)]),
    "东湖晚餐": (["小", "大西"]
               + [f"A{i}" for i in range(1, 7)]
               + [f"b{i}" for i in range(1, 13)]
               + [f"C{i}" for i in range(1, 13)]
               + [f"D{i}" for i in range(1, 13)]),
    "衣锦中餐": ["外卖柜", "校门口"],
    "衣锦晚餐": ["外卖柜", "校门口"],
    "医学院中餐": [],
    "医学院晚餐": [],
    # 杭电信工：2026-11 起三个取餐点，顺序 北门 → 东门 → 西区（用户 2026-11-09 确认）。
    "杭电午餐": ["北门", "东门", "西区"],
    "杭电晚餐": ["北门", "东门", "西区"],
}

#: v4 及更早的杭电出厂地址顺序（迁移用：配置仍等于它才搬到新默认）。
_V4_DEFAULT_HANGDIAN_ADDRESS_ORDER = ["北门", "东1门"]


def default_wps_address_order() -> Dict[str, list]:
    """返回地址顺序默认值的副本（避免多个实例共享同一 list）。"""
    return {sheet: list(order) for sheet, order in DEFAULT_ADDRESS_ORDER.items()}


def normalize_wps_address_order(value: Any,
                                base: Optional[Dict[str, Any]] = None
                                ) -> Dict[str, list]:
    """规整「地址排序清单」：{子表名: [地址, ...]}。

    规则与 normalize_wps_tables 一致：以 ``base``（默认=出厂默认）为底，
    只覆盖传入值里出现的子表；**显式传空列表是有效值**（= 该表按地址升序），
    因此不能用"空即忽略"的写法，必须按键判断。
    """
    result = {sheet: list(order) for sheet, order in (base or default_wps_address_order()).items()}
    if not isinstance(value, dict):
        return result
    for sheet, order in value.items():
        if not isinstance(sheet, str) or not sheet.strip():
            continue
        name = sheet.strip()
        if isinstance(order, str):
            items = order.splitlines()
        elif isinstance(order, (list, tuple)):
            items = list(order)
        else:
            continue
        result[name] = [str(item).strip() for item in items if str(item or "").strip()]
    return result


#: 「云端缺少目标日期列时仍补齐资料」默认勾选全部校区子表（含杭电午餐/晚餐）。
DEFAULT_WPS_MISSING_DATE_FILL_TABLES = WPS_LOCAL_SHEETS


def default_wps_missing_date_fill_tables() -> list[str]:
    """返回默认勾选子表的副本，避免多个实例共享同一 list。"""
    return list(DEFAULT_WPS_MISSING_DATE_FILL_TABLES)


def normalize_wps_missing_date_fill_tables(
        value: Any, base: Optional[list[str]] = None) -> list[str]:
    """规整「缺少目标日期列时仍补齐资料」允许的子表列表。

    ``None``/无法解析时保留 ``base``（默认=全部 8 张子表）；显式空列表是有效值
    （= 关闭此行为）。只保留已知的本地排单子表，去空白并去重。
    """
    fallback = list(base) if base is not None else default_wps_missing_date_fill_tables()
    if value is None:
        return fallback
    if isinstance(value, str):
        items = value.splitlines()
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        return fallback
    known = set(DEFAULT_WPS_MISSING_DATE_FILL_TABLES)
    result: list[str] = []
    for item in items:
        sheet = str(item or "").strip()
        if sheet in known and sheet not in result:
            result.append(sheet)
    return result


def default_wps_tables() -> Dict[str, Dict[str, str]]:
    """返回默认表映射的副本（避免多个实例共享同一 dict）。"""
    return {sheet: dict(conf) for sheet, conf in DEFAULT_WPS_TABLES.items()}


def normalize_wps_tables(value: Any,
                         base: Optional[Dict[str, Dict[str, str]]] = None
                         ) -> Dict[str, Dict[str, str]]:
    """把表映射规整成 ``{本地子表: {"name": str, "file_id": str, "drive_id"?: str}}``。

    * 只接受固定的 8 个本地子表；其它键忽略。
    * 未传/非 dict 时使用 ``base``（默认=出厂默认表）；显式传 dict 时，未提及的
      子表保留 ``base`` 里的值（AppConfig 加载没有 base，则「未提及 = 未配置」，
      不会把用户清空的映射再从默认表补回来）。
    * 显式传 ``None`` / 空串 / 空 dict / ``{"name": "", "file_id": ""}`` 表示
      取消该子表的映射（界面「留空 = 不上传」）。
    * 只覆盖 ``file_id`` 且换成新 ID 时不能沿用旧名称（名称清空，界面提示重新
      选择）；名称与 ID 都非空才算完整映射，由 ``effective_tables`` 再做校验。
    """
    defaults = default_wps_tables()
    if value is None or not isinstance(value, dict):
        source = base if base is not None else defaults
        return {
            sheet: dict(conf)
            for sheet, conf in source.items()
            if sheet in WPS_LOCAL_SHEETS
        }
    # 显式传入磁盘/界面映射 dict 时：没有 base（AppConfig 加载）就以空表为底，
    # 「用户清空了某张表」不会因为出厂默认又被加回来；有 base（部分保存）则
    # 以当前配置为底，未提及的子表保持原样。
    result = {
        sheet: dict(conf)
        for sheet, conf in (base if base is not None else {}).items()
        if sheet in WPS_LOCAL_SHEETS
    }
    for sheet, conf in value.items():
        if not isinstance(sheet, str) or not sheet.strip():
            continue
        name = sheet.strip()
        if name not in WPS_LOCAL_SHEETS:
            continue
        if conf is None or (isinstance(conf, str) and not conf.strip()):
            result.pop(name, None)
            continue
        if isinstance(conf, str):
            new_file = conf.strip()
            override_name = ""
            drive = ""
            explicit_clear = False
        elif isinstance(conf, dict):
            new_file = str(conf.get("file_id") or "").strip()
            override_name = str(conf.get("name") or conf.get("file_name") or "").strip()
            drive = str(conf.get("drive_id") or "").strip()
            # 三个字段全空 = 显式取消映射（界面清空该行时发送的就是空对象/空字段）。
            explicit_clear = not (new_file or override_name or drive)
        else:
            continue
        if explicit_clear:
            result.pop(name, None)
            continue
        entry = dict(result.get(name, {}))
        old_file = str(entry.get("file_id") or "")
        if new_file:
            entry["file_id"] = new_file
            if new_file != old_file:
                # 换了云文档：旧名称一定不对应新文件，不能沿用。
                entry["name"] = override_name
            elif override_name:
                entry["name"] = override_name
        elif override_name:
            entry["name"] = override_name
        # 旧配置只存了 file_id、没有 name：若仍等于出厂默认表，可安全补回默认名；
        # 自定义 file_id 则保持名称空，界面提示重新搜索选择。
        if (base is None and not entry.get("name")
                and str(entry.get("file_id") or "") == str(defaults.get(name, {}).get("file_id") or "")):
            entry["name"] = str(defaults.get(name, {}).get("name") or "")
        if drive:
            entry["drive_id"] = drive
        if not str(entry.get("file_id") or "") and not str(entry.get("name") or ""):
            result.pop(name, None)
        else:
            result[name] = entry
    # 固定子表顺序，界面与指纹更稳定；没有任何名称/ID 的空壳条目一并丢掉。
    return {
        sheet: result[sheet]
        for sheet in WPS_LOCAL_SHEETS
        if sheet in result and (result[sheet].get("file_id") or result[sheet].get("name"))
    }


def clamp_split_ratio(value: object) -> float:
    """Keep the user-controlled pane ratio inside a usable range."""
    try:
        ratio = float(value)
    except (TypeError, ValueError):
        ratio = 0.38
    if ratio != ratio:  # NaN
        ratio = 0.38
    return max(MIN_SPLIT_RATIO, min(MAX_SPLIT_RATIO, ratio))


def user_data_dir() -> Path:
    """Return a per-user writable directory, independent of the repository.

    Android APK 通过 ``YIKOU_DATA_DIR`` 指向 ``context.filesDir`` 内的目录；
    未显式给出时退到 ``XDG_CONFIG_HOME``。本项目只跑 Android / Termux（Linux），
    Windows 与 macOS 的数据目录分支已随桌面端支持一起删除。
    """
    override = os.environ.get("YIKOU_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    app_mode = os.environ.get("YIKOU_APP_MODE", "").strip().lower()
    if app_mode == "android":
        # Kotlin 应在 configure() 里同时写入 YIKOU_DATA_DIR 与 XDG_CONFIG_HOME；
        # 只写后者的旧实现也能正确落到 App 私有目录。
        root = Path(os.environ.get("XDG_CONFIG_HOME")
                    or (Path.home() / ".config"))
        return root / APP_NAME
    root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return Path(root) / APP_NAME


@dataclass(init=False)
class AppConfig:
    target_url: str = "https://m.icall.me/admin/#/login"
    phone_number: str = ""
    excel_path: Path | None = None
    # 留空 = 当天；前端在开始前按 YYYY-MM-DD 校验。
    order_date: str = ""
    # 待处理订单数；None 表示「留空 = 处理全部」（与表单语义一致，随配置持久化）。
    order_count: int | None = None
    split_ratio: float = 0.38
    # 闪时送（sss）下单任务的独立配置，与管理后台订单处理互不影响。
    sss_url: str = "https://sssplusnew.zhuopaikeji.com/takeout"
    sss_account: str = ""
    sss_excel_path: Path | None = None
    # 名单来源：wps = 每次下单前从 WPS 云端读当天标 1 的人（东湖午餐/东湖晚餐）；
    # excel = 旧行为，读《闪时送.xlsx》。云端模式下标 1 名单仍会写一份到该 Excel 留档。
    sss_order_source: str = "wps"
    sss_product_name: str = "轻食"
    sss_common_address: str = "嗯哼"
    sss_store_name: str = "一口轻食"
    # 固定地址模式：跳过常用地址匹配，直接用以下坐标/地区/详细地址下单。
    sss_use_fixed_address: bool = True
    sss_fixed_lnt: float = 119.728224
    sss_fixed_lat: float = 30.256632
    sss_fixed_area_code: str = "330110"
    sss_fixed_address_detail: str = "浙江农林大学东湖校区"
    # 干跑模式：只组装并打印下单报文，不真实提交（用于验证流程）。
    sss_dry_run: bool = True
    # 预检模式：登录并检查门店、地址、余额、订单列表，但不提交订单。
    sss_preflight: bool = False
    # 门店 id 缓存：按门店名命中后跳过门店列表查询（门店几乎不变）。
    sss_store_id: int | None = None
    sss_store_name_cached: str = ""
    # 批量下单并发 worker 数（1 = 串行；v4 起出厂 4，需要串行时配成 1，上限 20）；
    # 提交节奏另由下方 sss_submit_min_interval_s 节流。
    sss_max_workers: int = _DEFAULT_SSS_MAX_WORKERS
    # 建单最小间隔（秒）：相邻两次 POST 起点的全局最小间隔；0 = 关闭节流（v4 起出厂值）。
    sss_submit_min_interval_s: float = _DEFAULT_SSS_SUBMIT_MIN_INTERVAL_S
    # 闪时送 API 读取超时（秒）；慢响应不会被误判成失败。3.6.15 起出厂 30。
    sss_read_timeout_s: float = _DEFAULT_SSS_READ_TIMEOUT_S
    # 闪时送单均价（元）：>0 时只提示预计送完结算费用，不拦截下单。
    sss_unit_price: float = 1.9
    # 可选：平台若支持客户端幂等字段，填字段名（如 clientRequestId）后启用稳定 UUID。
    # 默认空 = 抓包确认的平台 schema 没有该字段，采用至少一次提交+对账确认。
    sss_idempotency_field: str = ""
    # ---- WPS 云文档同步（见 design/WPS-CLOUD-SYNC-PLAN.md）----
    # 把本地排单表的内容增量写入云端排单表；单元格级写入，不整表覆盖。
    wps_enabled: bool = False
    wps_drive_id: str = "757726038"
    # 留空 = 自动查找内置 / 系统 PATH 里的 kdocs-cli。
    wps_cli_path: str = ""
    # {本地子表: {name: 云端表格名称, file_id: 云文档 ID, drive_id?: 云盘 ID}}
    wps_tables: Dict[str, Any] = field(default_factory=default_wps_tables)
    # 目标日期顺延窗口：[start, 24) ∪ [0, end) 内运行则写入"运行日 + 1 天"。
    wps_target_hour_start: int = 20
    wps_target_hour_end: int = 10
    # 是否写协作者通讯记号（备注列右侧第 2 列的周几数字）。
    wps_marker_enabled: bool = True
    # 新增客户时是否按「列B 地址顺序」重排整张表（见 DEFAULT_ADDRESS_ORDER）。
    wps_sort_enabled: bool = True
    # {子表名: [地址, ...]}；空列表 = 该表按地址自然升序。
    wps_address_order: Dict[str, Any] = field(default_factory=default_wps_address_order)
    # 云端缺少目标日期列时，仍补齐姓名/地址/电话/类型/餐种/总餐次/公式的子表
    # （不写日期 1、不新建日期列）。默认全部 8 张；显式空列表 = 关闭。
    wps_missing_date_fill_tables: list[str] = field(
        default_factory=default_wps_missing_date_fill_tables)
    # 出厂默认值迁移版本号（见模块顶部 DEFAULTS_REVISION）；旧配置缺键 = 0。
    defaults_revision: int = DEFAULTS_REVISION
    config_path: Optional[str] = None

    def __init__(self, target_url: str = "https://m.icall.me/admin/#/login", phone_number: str = "",
                 excel_path: str | os.PathLike[str] = "",
                 order_date: str = "",
                 order_count: int | None = None,
                 split_ratio: float = 0.38,
                 sss_url: str = "https://sssplusnew.zhuopaikeji.com/takeout",
                 sss_account: str = "",
                 sss_excel_path: str | os.PathLike[str] = "",
                 sss_order_source: str = "wps",
                 sss_product_name: str = "轻食",
                 sss_common_address: str = "嗯哼",
                 sss_store_name: str = "一口轻食",
                 sss_use_fixed_address: bool = True,
                 sss_fixed_lnt: float = 119.728224,
                 sss_fixed_lat: float = 30.256632,
                 sss_fixed_area_code: str = "330110",
                 sss_fixed_address_detail: str = "浙江农林大学东湖校区",
                 sss_dry_run: bool = True,
                 sss_preflight: bool = False,
                 sss_store_id: int | None = None,
                 sss_store_name_cached: str = "",
                 sss_max_workers: int = _DEFAULT_SSS_MAX_WORKERS,
                 sss_submit_min_interval_s: float = _DEFAULT_SSS_SUBMIT_MIN_INTERVAL_S,
                 sss_read_timeout_s: float = _DEFAULT_SSS_READ_TIMEOUT_S,
                 sss_unit_price: float = 1.9,
                 sss_idempotency_field: str = "",
                 wps_enabled: bool = False,
                 wps_drive_id: str = "757726038",
                 wps_cli_path: str = "",
                 wps_tables: Optional[Dict[str, Any]] = None,
                 wps_target_hour_start: int = 20,
                 wps_target_hour_end: int = 10,
                 wps_marker_enabled: bool = True,
                 wps_sort_enabled: bool = True,
                 wps_address_order: Optional[Dict[str, Any]] = None,
                 wps_missing_date_fill_tables: Optional[Any] = None,
                 defaults_revision: int = DEFAULTS_REVISION,
                 config_path: Optional[str] = None,
                 *, url: Optional[str] = None, phone: Optional[str] = None) -> None:
        # url/phone 是旧界面层用过的字段别名；两个字段都要**去首尾空格**：
        # 电话与账号同时是系统密钥链里的账号名，带空格的 " 138 " 与 "138"
        # 会被当成两个不同账号，导致「密码明明存过却取不到」。
        self.target_url = str(url if url is not None else target_url or "").strip()
        self.phone_number = str(phone if phone is not None else phone_number or "").strip()
        # ``Path("")`` 会解析成当前目录，曾被旧界面误当成“文件已选”。
        # 用 ``None`` 明确表示「没有选择工作簿」。
        self.excel_path = Path(excel_path) if excel_path else None
        self.order_date = str(order_date or "").strip()
        self.order_count = order_count
        self.split_ratio = clamp_split_ratio(split_ratio)
        self.sss_url = sss_url
        # 与 phone_number 同理：sss_account 也是密钥链里的账号名。
        self.sss_account = str(sss_account or "").strip()
        self.sss_excel_path = Path(sss_excel_path) if sss_excel_path else None
        # 只接受 wps / excel 两个取值；其它（含旧配置缺字段）一律按云端模式。
        source = str(sss_order_source or "").strip().lower()
        self.sss_order_source = "excel" if source == "excel" else "wps"
        # 先 strip 再判空：纯空白要当成「没填」，回落到默认值而不是把空格提交上去。
        self.sss_product_name = str(sss_product_name or "").strip() or "轻食"
        self.sss_common_address = str(sss_common_address or "").strip() or "嗯哼"
        self.sss_store_name = sss_store_name or "一口轻食"
        self.sss_use_fixed_address = bool(sss_use_fixed_address)
        self.sss_fixed_lnt = float(sss_fixed_lnt)
        self.sss_fixed_lat = float(sss_fixed_lat)
        self.sss_fixed_area_code = sss_fixed_area_code or "330110"
        self.sss_fixed_address_detail = (
            str(sss_fixed_address_detail or "").strip() or "浙江农林大学东湖校区")
        self.sss_dry_run = bool(sss_dry_run)
        self.sss_preflight = bool(sss_preflight)
        self.sss_store_id = int(sss_store_id) if sss_store_id not in (None, "") else None
        self.sss_store_name_cached = str(sss_store_name_cached or "")
        try:
            workers = int(sss_max_workers)
        except (TypeError, ValueError):
            workers = _DEFAULT_SSS_MAX_WORKERS
        self.sss_max_workers = max(1, min(_SSS_MAX_WORKERS_CEILING, workers))
        try:
            read_timeout = float(sss_read_timeout_s)
        except (TypeError, ValueError):
            read_timeout = _DEFAULT_SSS_READ_TIMEOUT_S
        self.sss_read_timeout_s = max(1.0, min(120.0, read_timeout))
        try:
            submit_interval = float(sss_submit_min_interval_s)
        except (TypeError, ValueError):
            submit_interval = _DEFAULT_SSS_SUBMIT_MIN_INTERVAL_S
        if submit_interval != submit_interval:  # NaN
            submit_interval = _DEFAULT_SSS_SUBMIT_MIN_INTERVAL_S
        # 旧 config.json 没有这个键时，构造默认值直接生效；显式写入的值按原值保留
        # （仍在 v3 出厂默认 2.5 上的取值由下方逐代迁移搬到 v4 的 0）。
        self.sss_submit_min_interval_s = max(
            0.0, min(_SSS_SUBMIT_MIN_INTERVAL_CEILING_S, submit_interval))
        try:
            revision = int(defaults_revision)
        except (TypeError, ValueError):
            revision = DEFAULTS_REVISION
        if revision < DEFAULTS_REVISION:
            # 逐代迁移：每一代只搬「仍等于该代出厂默认」的取值，用户改过的其它值不动。
            if revision < 2:
                if self.sss_max_workers == _V1_DEFAULT_SSS_MAX_WORKERS:
                    self.sss_max_workers = _V2_DEFAULT_SSS_MAX_WORKERS  # v1 出厂值 8 → 4
                if self.sss_read_timeout_s == _LEGACY_DEFAULT_SSS_READ_TIMEOUT_S:
                    self.sss_read_timeout_s = _DEFAULT_SSS_READ_TIMEOUT_S
            if revision < 3 and self.sss_max_workers == _V2_DEFAULT_SSS_MAX_WORKERS:
                self.sss_max_workers = _V3_DEFAULT_SSS_MAX_WORKERS  # v2 出厂值 4 → 1
            if revision < 4:
                if self.sss_max_workers == _V3_DEFAULT_SSS_MAX_WORKERS:
                    self.sss_max_workers = _DEFAULT_SSS_MAX_WORKERS  # v3 出厂值 1 → 4
                if self.sss_submit_min_interval_s == _V3_DEFAULT_SSS_SUBMIT_MIN_INTERVAL_S:
                    self.sss_submit_min_interval_s = _DEFAULT_SSS_SUBMIT_MIN_INTERVAL_S
        self.defaults_revision = DEFAULTS_REVISION
        try:
            self.sss_unit_price = max(0.0, float(sss_unit_price))
        except (TypeError, ValueError):
            self.sss_unit_price = 1.9
        self.sss_idempotency_field = str(sss_idempotency_field or "").strip()
        # ---- WPS 云文档同步 ----
        self.wps_enabled = bool(wps_enabled)
        self.wps_drive_id = str(wps_drive_id or "").strip()
        self.wps_cli_path = str(wps_cli_path or "").strip()
        self.wps_tables = normalize_wps_tables(wps_tables)
        try:
            start = int(wps_target_hour_start)
        except (TypeError, ValueError):
            start = 20
        try:
            end = int(wps_target_hour_end)
        except (TypeError, ValueError):
            end = 10
        self.wps_target_hour_start = max(0, min(23, start))
        self.wps_target_hour_end = max(0, min(23, end))
        self.wps_marker_enabled = bool(wps_marker_enabled)
        self.wps_sort_enabled = bool(wps_sort_enabled)
        self.wps_address_order = normalize_wps_address_order(wps_address_order)
        self.wps_missing_date_fill_tables = normalize_wps_missing_date_fill_tables(
            wps_missing_date_fill_tables)
        if revision < 5:
            # v4 及更早的出厂顺序是「北门、东1门」：仍等于它的搬到新顺序，
            # 用户自己改过的（例如把东1门放在最前）一律不动。
            for sheet in ("杭电午餐", "杭电晚餐"):
                if (self.wps_address_order.get(sheet)
                        == _V4_DEFAULT_HANGDIAN_ADDRESS_ORDER):
                    self.wps_address_order[sheet] = list(DEFAULT_ADDRESS_ORDER[sheet])
        self.config_path = config_path
        # Snapshot used by ``save`` to distinguish "this instance never touched
        # the field" from "another thread/process wrote a newer value".
        self._baseline: Dict[str, Any] = self._to_payload()
        # Last on-disk payload observed by this instance.  A fresh instance
        # that never loaded a file (``_last_seen_disk is None``) must not merge
        # stale disk values: it is intentionally writing a complete config.
        self._last_seen_disk: Dict[str, Any] | None = None

    @property
    def url(self) -> str:
        """管理后台网址（旧 Tkinter 层用的别名，等价于 ``target_url``）。"""
        return self.target_url

    @url.setter
    def url(self, value: str) -> None:
        """设置管理后台网址（旧 Tkinter 层用的别名）。"""
        self.target_url = value

    @property
    def phone(self) -> str:
        """登录账号（手机号）；同时用作系统密钥链里的账号名。"""
        return self.phone_number

    @phone.setter
    def phone(self, value: str) -> None:
        """设置登录账号。"""
        self.phone_number = value

    @classmethod
    def default_path(cls) -> Path:
        """配置文件默认位置：用户配置目录下的 ``config.json``。"""
        return user_data_dir() / "config.json"

    @classmethod
    def load(cls, path: Optional[os.PathLike[str] | str] = None) -> "AppConfig":
        """从磁盘读取配置；文件缺失/损坏/字段非法时退回默认值，不抛异常。"""
        target = Path(path) if path else cls.default_path()
        if not target.exists():
            return cls(config_path=str(target))
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
            valid = {f.name for f in fields(cls)}
            values = {k: v for k, v in payload.items() if k in valid and k != "config_path"}
            # 旧配置没有这个键 = 出厂默认迁移之前，让 __init__ 走一次性迁移。
            values.setdefault("defaults_revision", 0)
            config = cls(**values, config_path=str(target))
            config._last_seen_disk = dict(payload)
            return config
        except (OSError, ValueError, TypeError):
            # 损坏的配置不能阻止服务启动；下一次保存会用默认值覆盖，
            # 因此先留一份 .bak 供用户检查或恢复。
            try:
                target.replace(target.with_name(target.name + ".bak"))
            except OSError:
                pass
            return cls(config_path=str(target))

    def _to_payload(self) -> Dict[str, Any]:
        """Return the JSON-serialisable representation of this config."""
        payload: Dict[str, Any] = asdict(self)
        if isinstance(payload.get("excel_path"), Path):
            payload["excel_path"] = str(payload["excel_path"])
        if isinstance(payload.get("sss_excel_path"), Path):
            payload["sss_excel_path"] = str(payload["sss_excel_path"])
        payload.pop("config_path", None)
        return payload

    @staticmethod
    def _read_disk_payload(target: Path) -> Dict[str, Any] | None:
        try:
            value = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        return value if isinstance(value, dict) else None

    @staticmethod
    def _fsync_directory(directory: Path) -> None:
        """Best-effort fsync of the parent directory after os.replace.

        失败一律忽略：数据文件本身已经 flush 并原子替换完成，目录 fsync 只是
        尽力而为。Android / Termux / Linux 都允许把目录当文件打开。
        """
        try:
            fd = os.open(str(directory), os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    def save(self, path: Optional[os.PathLike[str] | str] = None) -> Path:
        """Atomically persist config, merging fields untouched by this instance.

        The process may have multiple writers (UI debounce save, worker store
        cache update).  A field whose current value is still equal to the
        value loaded/constructed for this instance is considered untouched, so
        the on-disk value is kept.  Fields changed in memory are written.
        The write itself uses a same-directory temporary file, fsync and
        ``os.replace`` to avoid truncated JSON after a crash.
        """
        target = Path(path or self.config_path or self.default_path())
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = self._to_payload()

        with _CONFIG_SAVE_LOCK:
            disk = self._read_disk_payload(target)
            baseline = getattr(self, "_baseline", None)
            last_seen = getattr(self, "_last_seen_disk", None)
            if (isinstance(disk, dict) and isinstance(baseline, dict)
                    and isinstance(last_seen, dict) and disk != last_seen):
                # 另一个实例/线程在本实例上次读盘后写过：对“本实例未改”的
                # 字段采用磁盘值，避免防抖保存把 worker 刚写入的门店缓存覆盖。
                for key, current in list(payload.items()):
                    if key in disk and baseline.get(key, current) == current:
                        payload[key] = disk[key]

            text = json.dumps(payload, ensure_ascii=False, indent=2)
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
            )
            temp_path = Path(temp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(text)
                    handle.flush()
                    os.fsync(handle.fileno())
                if target.exists():
                    try:
                        shutil.copy2(target, target.with_name(target.name + ".bak"))
                    except OSError:
                        pass
                os.replace(temp_path, target)
                self._fsync_directory(target.parent)
            except BaseException:
                temp_path.unlink(missing_ok=True)
                raise

            self._baseline = dict(payload)
            self._last_seen_disk = dict(payload)
            self.config_path = str(target)
            return target


def load_config(path: Optional[os.PathLike[str] | str] = None) -> AppConfig:
    """``AppConfig.load`` 的函数式别名。"""
    return AppConfig.load(path)


def save_config(config: AppConfig, path: Optional[os.PathLike[str] | str] = None) -> Path:
    """``AppConfig.save`` 的函数式别名。"""
    return config.save(path)
