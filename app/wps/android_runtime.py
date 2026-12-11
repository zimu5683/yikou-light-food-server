"""Android 原生 ``WpsRuntime`` 的 Python 适配层。

桌面 / Termux 走 :mod:`app.wps.cli` 里的 ``subprocess``；APK 内没有可以合法
``fork/exec`` 整套用户空间的路径，因此由 Kotlin 侧的 ``WpsRuntime`` 负责
proot + kdocs-cli + DNS/CA/授权浏览器。本模块是 Python 侧唯一的调用入口，
接口与 ``design/APK-PLAN.md`` 第 2.2/2.3 节保持一致。

设计约束：
* 只有 ``YIKOU_APP_MODE=android`` 时才接管，桌面与 Termux 行为完全不变；
* 不复制、不记录 token；``authorize`` 只把授权 URL 交给调用方写日志；
* Java/Kotlin 异常在这里统一转成带 ``errorCode`` 的 :class:`ExecResult` /
  :class:`AndroidRuntimeError`，上层不直接接触 Chaquopy。
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

#: ``find_cli`` 在 Android 模式下返回的占位标记，不要求真实文件存在。
RUNTIME_MARKER = "@android-runtime"

#: Kotlin 侧对象名（Java 反射视角；Kotlin ``object`` 的方法已加 ``@JvmStatic``）。
RUNTIME_CLASS = "com.yikou.lightfood.WpsRuntime"
#: 应用内更新接口在独立的 AppUpdater 对象上，不能也当 WpsRuntime 调。
UPDATE_RUNTIME_CLASS = "com.yikou.lightfood.AppUpdater"

#: APK 启动时由 Kotlin 写入的环境变量；只有显式设置了它才启用原生路径。
APP_MODE_ENV = "YIKOU_APP_MODE"
APP_MODE_ANDROID = "android"


class AndroidRuntimeError(RuntimeError):
    """原生 WpsRuntime 不可用或调用失败，消息可直接展示给用户。"""

    def __init__(self, message: str, *, error_code: str = "RUNTIME_UNAVAILABLE") -> None:
        super().__init__(message)
        self.error_code = error_code


@dataclass(frozen=True)
class ExecResult:
    """与 Kotlin ``ExecResult`` 对齐的命令执行结果。"""

    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    error_code: str | None = None

    @property
    def ok(self) -> bool:
        return not self.timed_out and self.error_code is None and self.exit_code == 0


@dataclass(frozen=True)
class AuthResult:
    """一次完整授权流程的结果。"""

    ok: bool
    url: str = ""
    error_code: str | None = None
    message: str = ""


def is_android() -> bool:
    """是否为 APK 内置模式。

    故意**不**用 ``sys.platform`` 或 Android 内核信息判断：Termux 也是 Android，
    本项目的 Termux 路径必须继续走 ``subprocess`` + proot。Kotlin 启动时显式设置
    ``YIKOU_APP_MODE=android``，这是唯一开关。
    """
    return os.environ.get(APP_MODE_ENV, "").strip().lower() == APP_MODE_ANDROID


def _load_class(runtime_class: str) -> Any:
    """按类名返回 Chaquopy ``jclass``；测试可直接 monkeypatch 上层函数。"""
    try:
        from java import jclass  # type: ignore[import-not-found]  # noqa: PLC0415
    except Exception as exc:  # pragma: no cover - 仅 APK 之外会走到
        raise AndroidRuntimeError(
            "Android 原生运行时不可用（Chaquopy 未初始化）",
            error_code="RUNTIME_UNAVAILABLE",
        ) from exc
    try:
        return jclass(runtime_class)
    except Exception as exc:  # pragma: no cover - APK 类缺失时才发生
        raise AndroidRuntimeError(
            f"Android 原生运行时类缺失：{runtime_class}",
            error_code="RUNTIME_UNAVAILABLE",
        ) from exc


def _runtime_class() -> Any:
    """返回 ``WpsRuntime`` 的 jclass；在桌面测试中由 monkeypatch 替换。"""
    return _load_class(RUNTIME_CLASS)


def _updater_class() -> Any:
    """返回 ``AppUpdater`` 的 jclass；更新接口不在 WpsRuntime 上。"""
    return _load_class(UPDATE_RUNTIME_CLASS)


def _call_runtime(runtime: Any, method: str, *args: Any) -> Any:
    """调用已加载 Kotlin 对象的静态方法；只传字符串/整数，避免类型擦除歧义。"""
    try:
        function = getattr(runtime, method)
    except AttributeError as exc:
        raise AndroidRuntimeError(
            f"Android 原生运行时缺少方法：{method}",
            error_code="RUNTIME_UNAVAILABLE",
        ) from exc
    try:
        return function(*args)
    except Exception as exc:  # noqa: BLE001 - Kotlin/Python 异常都转成统一错误
        name = type(exc).__name__
        raise AndroidRuntimeError(
            f"Android 原生运行时调用失败（{method}）：{name}: {exc}",
            error_code="RUNTIME_CRASHED",
        ) from exc


def _call(method: str, *args: Any) -> Any:
    """调用 ``WpsRuntime`` 静态方法。"""
    return _call_runtime(_runtime_class(), method, *args)


def _call_updater(method: str, *args: Any) -> Any:
    """调用 ``AppUpdater`` 静态方法（版本检查/校验/安装）。"""
    return _call_runtime(_updater_class(), method, *args)


def _decode_json(raw: Any, *, default: Any = None) -> Any:
    """把 Java 字符串或 Python mapping 解码成对象；坏数据返回 ``default``。"""
    if isinstance(raw, (dict, list)):
        return raw
    if raw is None:
        return default
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _as_mapping(raw: Any) -> dict[str, Any]:
    value = _decode_json(raw, default={})
    return value if isinstance(value, dict) else {}


def _as_int(value: Any, default: int = -1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def run_cli(args: Sequence[str], params: Mapping[str, Any] | None = None, *,
            timeout_ms: int = 300_000) -> ExecResult:
    """在 Android 原生兼容层里运行一次 kdocs-cli 命令。

    ``args`` 不含 ``--file``，参数通过 ``params`` 传入临时 JSON；Kotlin 组装命令并
    在结束后删除临时文件。不会把 token 拼到命令行。
    """
    args_json = json.dumps([str(item) for item in args], ensure_ascii=False)
    params_json = None if params is None else json.dumps(
        params, ensure_ascii=False, separators=(",", ":"))
    raw = _call("runJson", args_json, params_json, int(timeout_ms))
    data = _as_mapping(raw)
    result = ExecResult(
        exit_code=_as_int(data.get("exitCode")),
        stdout=str(data.get("stdout") or ""),
        stderr=str(data.get("stderr") or ""),
        timed_out=bool(data.get("timedOut", False)),
        error_code=str(data["errorCode"]) if data.get("errorCode") else None,
    )
    if data and "exitCode" not in data and data.get("ok") is False:
        return ExecResult(exit_code=-1, stderr=result.stderr, timed_out=result.timed_out,
                          error_code=result.error_code or "RUNTIME_CRASHED")
    return result


@dataclass(frozen=True)
class BatchCallResult:
    """批量执行里单条 kdocs-cli 命令的结果。

    ``executed`` 表示该命令是否**真的开始执行**（原生层 meta 记录；超时被强杀时
    按 out/err 文件是否存在推断）。``stdout``/``stderr`` 来自原生层保留的临时文件，
    本模块读完即删除。``timed_out`` / ``error_code`` 描述该条自身的失败：
    批量级故障（超时/运行时崩溃）只继承给「未执行或退出码未知」的条目，
    已执行且有明确退出码的命令保留自己的分类结果。
    """

    index: int
    executed: bool
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    error_code: str | None = None

    @property
    def ok(self) -> bool:
        """命令确认执行成功：执行过、未超时、无错误码且退出码为 0。"""
        return (
            self.executed
            and not self.timed_out
            and self.error_code is None
            and self.exit_code == 0
        )


def supports_batch() -> bool:
    """原生层是否支持「一次进程跑一批」的批量执行。

    只有 APK 内置模式（``YIKOU_APP_MODE=android``）且 Kotlin ``WpsRuntime`` 暴露
    ``runBatchJson`` 时才为 True；旧版 APK、Chaquopy 未初始化或任何反射异常一律
    返回 False，调用方可安全回退到逐条 :func:`run_cli`。
    """
    if not is_android():
        return False
    try:
        runtime = _runtime_class()
        return callable(getattr(runtime, "runBatchJson", None))
    except Exception:  # noqa: BLE001 - 任何原生/反射异常都视为不支持
        return False


def _read_artifact(path: Any) -> str:
    """读取原生层保留的 out/err 临时文件，读完删除（路径为空或删除失败都忽略）。

    用 ``errors="replace"`` 兜底：CLI 输出理论上都是 UTF-8，但被强杀时可能截断，
    不能因为半个字符让整批解析崩掉。删完顺手尝试移除空掉的 batch 临时目录，
    原生侧只保证删 params/脚本/meta（目录要等 Python 读完 out/err 才能删）。
    """
    value = str(path or "").strip()
    if not value:
        return ""
    file = Path(value)
    try:
        text = file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    try:
        file.unlink()
    except OSError:
        pass
    try:
        file.parent.rmdir()
    except OSError:
        pass
    return text


def run_cli_batch(
    calls: Sequence[Mapping[str, Any]],
    *,
    timeout_ms: int = 300_000,
) -> list[BatchCallResult]:
    """一次原生进程内顺序批量执行 kdocs-cli 命令。

    ``calls`` 每项 ``{"args": [...], "params": dict | None}``，语义与逐条
    :func:`run_cli` 相同；参数通过临时文件传给 CLI，token 不会出现在命令行。

    **批量路径绝不自动重放**：原生层一条命令非零退出就停止后续命令，返回的每条
    结果用 ``executed`` 区分「真的执行过」与「没轮到」，超时/崩溃时由调用方决定
    降级或按不确定收尾。批量级失败（超时、运行时不可用）但原生层仍返回 results
    时本函数不抛异常，错误码放在对应条目上；完全拿不到 results 才抛
    :class:`AndroidRuntimeError`（与单条路径的调用方处理保持一致）。
    """
    payload: list[dict[str, Any]] = []
    for call in calls:
        args = [str(item) for item in (call.get("args") or [])]
        params = call.get("params")
        payload.append({"args": args, "params": params})
    calls_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    raw = _call("runBatchJson", calls_json, int(timeout_ms))
    data = _as_mapping(raw)
    if not data:
        raise AndroidRuntimeError(
            "Android 批量执行返回空数据", error_code="RUNTIME_UNAVAILABLE")

    raw_results = data.get("results")
    results_list = raw_results if isinstance(raw_results, list) else []
    if data.get("ok") is False and not results_list:
        raise AndroidRuntimeError(
            str(data.get("message") or "Android 批量执行失败"),
            error_code=str(data.get("errorCode") or "RUNTIME_CRASHED"),
        )

    batch_timed_out = bool(data.get("timedOut", False))
    batch_error = str(data["errorCode"]) if data.get("errorCode") else None
    by_index: dict[int, BatchCallResult] = {}
    for item in results_list:
        if not isinstance(item, Mapping):
            continue
        index = _as_int(item.get("index"))
        exit_code = _as_int(item.get("exitCode"))
        executed = bool(item.get("executed", False))
        # 只有「没确认执行过 / 退出码未知」的条目才继承批量级超时与错误码。
        uncertain = not executed or exit_code < 0
        item_error = item.get("errorCode")
        by_index[index] = BatchCallResult(
            index=index,
            executed=executed,
            exit_code=exit_code,
            stdout=_read_artifact(item.get("outFile")),
            stderr=_read_artifact(item.get("errFile")),
            timed_out=batch_timed_out and uncertain,
            error_code=(str(item_error) if item_error else None)
            or (batch_error if uncertain else None),
        )

    # 原生层保证 results 覆盖全部入参下标；这里仍兜底补齐，避免索引缺口传到上层。
    return [
        by_index.get(index)
        or BatchCallResult(
            index=index,
            executed=False,
            timed_out=batch_timed_out,
            error_code=batch_error,
        )
        for index in range(len(payload))
    ]


def auth_status() -> bool:
    """读取授权状态。

    ``auth status`` 本身返回 false 是正常状态；但如果原生层连命令都没跑起来
    （PROOT_MISSING / DNS_FAILED / TLS_CA_FAILED），必须抛出带 errorCode 的错误，
    否则界面只会显示「未授权」，用户拿不到可诊断的原因。
    """
    try:
        data = _as_mapping(_call("authStatusJson"))
    except AndroidRuntimeError:
        return False
    if not data:
        return False
    authenticated = bool(data.get("authenticated", False))
    if not authenticated and data.get("errorCode"):
        raise AndroidRuntimeError(
            str(data.get("message") or "auth status 执行失败"),
            error_code=str(data["errorCode"]),
        )
    if "authenticated" in data:
        return authenticated
    # 兼容直接返回布尔 JSON 的实现。
    return bool(_decode_json(data, default=False))


def begin_authorization() -> dict[str, Any]:
    """启动原生授权流程，立即返回状态 JSON（URL 稍后由浏览器 shim 写入）。"""
    return _as_mapping(_call("beginAuthorizeJson"))


def authorization_state() -> dict[str, Any]:
    """读取当前授权流程的快照（running / url / authenticated / errorCode）。"""
    return _as_mapping(_call("authorizationStateJson"))


def cancel_authorization() -> dict[str, Any]:
    """取消正在进行的授权；同一时刻只允许一个流程。"""
    try:
        return _as_mapping(_call("cancelAuthorizeJson"))
    except AndroidRuntimeError:
        return {"ok": True}


def _safe_state() -> dict[str, Any]:
    try:
        return authorization_state()
    except AndroidRuntimeError as exc:
        return {"running": False, "finished": True, "ok": False,
                "errorCode": exc.error_code, "message": str(exc)}


def authorize(*, timeout_ms: int = 330_000, poll_interval_s: float = 1.0,
              on_url: Callable[[str], None] | None = None) -> AuthResult:
    """等待用户在浏览器里完成 WPS OAuth 授权。

    Python 负责轮询原生状态并把 URL 交给 ``on_url``（Bridge 用它写日志），
    Kotlin 的 ``AuthCoordinator`` 负责实际拉起 Custom Tabs 并用文件监听拿到 URL。
    ```
    """
    started = begin_authorization()
    if started.get("ok") is False:
        return AuthResult(
            ok=False,
            error_code=str(started.get("errorCode") or "AUTH_START_FAILED"),
            message=str(started.get("message") or "无法启动 WPS 授权流程"),
        )

    reported_url = ""
    deadline = time.monotonic() + max(0.0, timeout_ms / 1000.0)
    interval = max(0.1, float(poll_interval_s))
    while time.monotonic() < deadline:
        state = _safe_state()
        url = str(state.get("url") or "").strip()
        if url and url != reported_url:
            reported_url = url
            if on_url is not None:
                try:
                    on_url(url)
                except Exception:  # noqa: BLE001 - 日志回调失败不能中断授权
                    pass
        if state.get("authenticated") or (state.get("finished") and state.get("ok")):
            return AuthResult(ok=True, url=reported_url or url)
        if state.get("finished") and not state.get("running"):
            return AuthResult(
                ok=False,
                url=reported_url or url,
                error_code=str(state.get("errorCode") or "AUTH_FAILED"),
                message=str(state.get("message") or "授权未完成"),
            )
        time.sleep(interval)

    cancel_authorization()
    return AuthResult(
        ok=False,
        url=reported_url,
        error_code="TIMEOUT",
        message=f"授权等待超时（{int(timeout_ms / 1000)} 秒），请重试",
    )


def logout() -> ExecResult:
    """退出 WPS 授权，供前端/诊断页使用。"""
    return run_cli(["auth", "logout"], timeout_ms=60_000)


def notify_interaction(kind: str) -> bool:
    """通知原生层弹出「等待验证码/等待地址确认」前台通知。"""
    if not str(kind or "").strip():
        return False
    try:
        raw = _call("notifyInteraction", str(kind))
    except AndroidRuntimeError:
        return False
    return bool(raw)


def clear_interaction_notifications() -> bool:
    """用户回应交互后取消对应的前台通知。"""
    try:
        raw = _call("clearInteraction")
    except AndroidRuntimeError:
        return False
    return bool(raw)


def open_external(url: str) -> bool:
    """用系统浏览器打开外部链接；失败返回 False，不抛异常给 Bridge。"""
    if not str(url or "").strip():
        return False
    try:
        raw = _call("openExternal", str(url))
    except AndroidRuntimeError:
        return False
    if raw is None:
        return False
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"true", "1"}


def cache_dir() -> Path | None:
    """返回 Kotlin 注入的应用缓存目录（APK 更新包放在这里）。"""
    raw = os.environ.get("YIKOU_CACHE_DIR") or ""
    return Path(raw) if raw else None


def update_capabilities() -> dict[str, Any]:
    """读取原生更新能力：当前 versionCode/versionName、能否安装未知来源应用。

    返回 dict；原生桥不可用时返回 ``{"ok": False, ...}``，不抛异常。
    """
    try:
        data = _as_mapping(_call_updater("updateCapabilitiesJson"))
    except AndroidRuntimeError as exc:
        return {"ok": False, "errorCode": exc.error_code, "message": str(exc)}
    if not data:
        return {"ok": False, "errorCode": "RUNTIME_UNAVAILABLE",
                "message": "Android 更新接口返回空数据"}
    return data


def verify_update_apk(path: str) -> dict[str, Any]:
    """让原生层校验下载的 APK：包名、签名、versionCode。"""
    value = str(path or "").strip()
    if not value:
        return {"ok": False, "code": "APK_NOT_FOUND", "message": "安装包路径为空"}
    try:
        data = _as_mapping(_call_updater("verifyUpdateApkJson", value))
    except AndroidRuntimeError as exc:
        return {"ok": False, "code": exc.error_code, "message": str(exc)}
    if not data:
        return {"ok": False, "code": "APK_VERIFY_FAILED", "message": "APK 校验失败"}
    return data


def install_apk(path: str) -> dict[str, Any]:
    """让原生层通过 FileProvider 拉起系统 PackageInstaller。"""
    value = str(path or "").strip()
    if not value:
        return {"ok": False, "code": "APK_NOT_FOUND", "message": "安装包路径为空"}
    try:
        data = _as_mapping(_call_updater("installApkJson", value))
    except AndroidRuntimeError as exc:
        return {"ok": False, "code": exc.error_code, "message": str(exc)}
    if not data:
        return {"ok": False, "code": "INSTALL_FAILED", "message": "拉起系统安装器失败"}
    return data


def open_install_permission_settings() -> bool:
    """打开系统「安装未知应用」设置页；失败返回 False。"""
    try:
        raw = _call_updater("openInstallPermissionSettingsJson")
    except AndroidRuntimeError:
        return False
    if isinstance(raw, bool):
        return raw
    data = _as_mapping(raw)
    return bool(data.get("ok"))



def diagnostics() -> dict[str, Any]:
    """返回原生运行时诊断快照（不含 token/密码）。"""
    try:
        data = _as_mapping(_call("diagnosticsJson"))
    except AndroidRuntimeError as exc:
        return {"ok": False, "errorCode": exc.error_code, "message": str(exc)}
    return data


def files_dir() -> Path | None:
    """返回 Kotlin 注入的应用私有目录；仅供诊断与兜底定位。"""
    raw = os.environ.get("YIKOU_FILES_DIR") or os.environ.get("HOME") or ""
    return Path(raw) if raw else None
