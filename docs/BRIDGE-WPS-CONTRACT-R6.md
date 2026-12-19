# Bridge / WPS 最终请求-响应契约（R6 安全修复后，给前端 D）

- 基线：`main c9a79cf` / v3.6.12；本文件对应 A 会话 R6 接线修复（W1/W3/W5/W6/W7/R6-9）。
- **2026-12-19 变更**：测试模式/测试副本相关字段与 `wps_check_copies` 接口已移除；目标表改由
  「上传表格对应关系」（固定 8 个本地子表 → 云端表格名称 + `file_id`）配置，并新增只读
  `wps_search_tables(keyword)` 供界面搜索云端表格。下表与示例中涉及 `wps_check_copies`、
  `test_mode`、`wps_test_*`、`wps_production_tables` 的条目仅作历史契约参考，其余字段仍适用。
- 适用对象：`frontend/` 的所有调用方（`CloudForm.tsx`、`TaskPanel.tsx`、
  `lib/bridge.ts`、`lib/taskOutcome.ts`、`lib/operationStatus.ts`）。
- 只描述**已实现且已验证**的行为；证据命令见文末第 10 节。
- 权威实现：`app/api/bridge.py`、`app/web/server.py`（R6 之前的优化记录未随仓库保留）。

> **2026-10-15 修正（只影响权限，字段契约与「铁律」不变）**：整套账号体系已删除，
> 本文件里凡是提到「普通用户 / 管理员 / 会话 Cookie / `login_required` / `admin_only` /
> `scope="summary"`」的表述都只反映当时的历史状态。现在只有**访问令牌**一种凭据：
> 除 `/healthz` 外所有路径都要求 `X-Yikou-Token` 或 `?token=`；经网关（带
> `CF-Connecting-IP` / `X-Forwarded-*`）的请求一律 403 `remote_denied`；
> `wps_recovery_status` 恒定返回 `scope="admin"` 的白名单 DTO（无管理员门槛，
> 字段白名单不变）。

---

## 1. 调用约定与权限

```text
POST /api/<method>
Content-Type: application/json
Cookie: yikou_session=<token>        # 或 X-Yikou-Token / ?token=（本地直连）
```

请求体可以是 **JSON 数组（按位置传参）** 或 **JSON 对象（按关键字传参）**：

```jsonc
["pv-xxxx"]                                  // wps_upload(preview_id)
{"operation_id": "wps-...", "decision": "retire_guarded", ...}   // wps_recovery_resolve
```

失败状态码：

| HTTP | `code` | 含义 |
| --- | --- | --- |
| 401 | `login_required` | 未登录 |
| 403 | `admin_only` | 该桥接方法仅管理员（白名单外一律 403） |
| 400 | `bad_arguments` / `bad_json` | 参数或 JSON 不合法 |
| 404 | `unknown_method` | 方法不存在 |
| 500 | `call_failed` | 非预期异常逃出桥接方法。只读入口（preview / check_copies / day_orders）即使走到这里也**已经释放互斥槽位**，重试即可；`operation_status().active` 必为 `false`。前端应把它当“可重试的服务端错误”，不要当成业务状态 |

### 1.1 角色白名单（服务端强制，前端隐藏按钮不算）

| 方法 | 普通用户 | 管理员 |
| --- | --- | --- |
| `wps_status` / `wps_recovery_status` / `pending_interactions` / `operation_status` | ✅ | ✅ |
| `wps_preview` / `wps_upload` / `wps_check_copies` / `sss_day_orders` | ✅ | ✅ |
| `wps_reupload_check` / `wps_reupload_upload`（核对并补传，2026-11-10 新增） | ✅ | ✅ |
| `start_order` / `start_sss` / `stop_task` / `drain_events` / `resolve_*` | ✅ | ✅ |
| **`wps_recovery_resolve`**（恢复/退场旧任务） | ❌ **403 `admin_only`** | ✅ |
| `save_order_config` / `save_sss_config` / `save_wps_config` / `clear_password` / `new_template` / `choose_excel` / `check_updates` / `install_update` / `wps_authorize` / `wps_logout` | ❌ 403 | ✅ |

`wps_recovery_resolve` 除了 HTTP 白名单，Bridge 方法内部还会再校验一次
`is_admin`：绕过 HTTP 直接调用（脚本/旧客户端）返回
`{"ok": false, "status": "forbidden", "code": "forbidden"}`，且不改任何文件。

---

## 2. 计划口径 vs 执行口径（W6，前端必须分流）

从本版本起，预览/上传结果里**行数有两种口径，绝不能混用**：

| 字段 | `kind` | 含义 |
| --- | --- | --- |
| `planned_summary` | `"plan"` | **计划**要改几行：`rows.to_update / to_append / unchanged / skipped / warned` |
| `execution_summary` | `"execution"` | **实际**结果：`sheets.*` 是**表数**，`rows.*` 才是行数 |
| `summary` / `stats` | `"execution"` | 旧字段名保留，但**含义已改为执行口径**（= `execution_summary`） |

```jsonc
"execution_summary": {
  "kind": "execution",
  "contract_version": 1,
  "status": "success",
  "executed": true,
  "counts_source": "apply_plan",        // 或 rejected_before_write
  "sheets": {"total": 1, "verified": 1, "noop": 0, "failed": 0,
             "uncertain": 0, "skipped": 0, "blocked": 0, "other": 0},
  "rows":    {"verified": 1, "failed": 0, "uncertain": 0, "skipped": 0,
              "planned": 1},
  "rows_unknown": false,
  "proven_no_write": false,
  "written_sheets": 1,
  "failed_sheets": 0,
  "note": "rows.verified 只统计 apply_plan 逐格回读校验通过的行；无法证明时为 null（未知）…",
  "next_action": ""
}
```

固定统计口径（后端唯一实现：`Bridge._wps_execution_summary`）：

1. `sheets.verified` = 状态 `ok/verified` 的**表数**；`sheets.noop` = `noop` 表数；
   `sheets.failed` = `failed/stale_batch` 表数；`sheets.uncertain`；`sheets.skipped`；
   `sheets.blocked`；`sheets.other` = 未知/畸形状态表数。
2. `rows.verified` = 逐表执行器回读证明的 `people` 求和；**只要（a）某张 ok 表拿不到
   整数计数、（b）整轮结果不是确定的（`uncertain` 非 false）、（c）存在
   `uncertain/other` 表、（d）执行了却一张表都没回报、或（e）顶层状态是
   `failed/error/blocked/rejected` 但又有表声称 ok（自相矛盾），就为 `null`（未知）**。
   `noop`、`not_started` 表按 0 计入。只有在“确实零写入”
   （`proven_no_write=true`）或整轮确定成功/部分成功时才给出整数。
3. `rows.failed` = 0（执行器对 `failed/stale_batch` 表保证零写入）或 `null`。
4. `rows.uncertain` = 0（确实没有不确定表）或 `null`（未知）。
5. `rows.skipped` = 0（skipped 表在写入前被跳过）或 `null`。
6. `rows.planned` = 计划行数，**只作对照**，永远不能拿去当成功行数展示。
7. `rows_unknown = true` 表示上面任意一个是 `null`。
8. `proven_no_write = true` 表示这次调用**已被证明**没有发生任何云端写入
   （例如在取占位/消费令牌之前就拒绝）。
9. `counts_source` 说明这些计数是怎么来的，前端**不要**把它当成状态：
   `apply_plan`（真实执行器返回）、`rejected_before_write`（写入之前就拒绝，
   计数可信为 0）、`unknown_after_exception`（写入之后结果组装异常：行数与
   `written/failed` 全部未知）。

前端渲染要求：

- 旧代码 `result.summary.to_update` 显示“更新 N 行”必须改为读
  `planned_summary.rows.to_update`（并标注“计划”），成功行数只能读
  `execution_summary.rows.verified`；
- `execution_summary.rows.verified === null`（或 `rows_unknown === true`）时，
  显示“**实际写入行数未知，请只读核对云端**”，不得显示 0 或计划数；
- 表数只能读 `execution_summary.sheets.*`，不得当行数用。

---

## 3. `wps_preview()`

请求：`POST /api/wps_preview`，无参数（`body=[]`）。

拒绝（`ok=false`，且全部可证明零云端写入）：

| `code` | 触发 | `next_action` |
| --- | --- | --- |
| `wps_disabled` | `wps_enabled=false`（W5，服务端强制） | 在「云文档同步」中开启后再试 |
| `missing_excel` / `missing_tables` / `effective_tables_error` | 未选排单表 / 测试副本未配置 / 目标表非法 | 相应配置后重试 |
| `local_file_unreadable` / `local_file_changed` | 本地表读不到 / 读取期间被改 | 文件稳定后重新预览 |
| `local_state_blocked` | 账本/意图日志损坏（`status="blocked"`） | 先修复本地日志/账本 |
| `local_ledger_lost` | 账本丢过锚点：意图日志记着已同步、账本里查不到（`status="blocked"`，`proven_no_write=true`） | 走「账本锚点重建」（§12）后重新预览 |
| `unauthenticated` | 未授权云文档 | 去授权后重新预览 |
| `plan_failed` / `preview_format_failed` / `unexpected` | 计划/格式化失败（`status="failed"`） | 查看日志后重试 |
| `operation_conflict` | W7：上传/任务/其他只读入口占用中 | 等待后重新预览 |

成功（`ok=true, status="preview_ready"`）关键字段：

```text
preview_id, state, created_at, expires_at, expires_in, ttl_seconds,
local_sha256, context_fingerprint, plan_fingerprint, fingerprint{local_sha256,context,plan},
target_date, target_tables, tables[], blocked[], warnings[], text,
summary, stats,                       # = 计划摘要（预览阶段没有执行结果）
planned_summary{kind:"plan"}, execution_summary{kind:"execution", proven_no_write:true},
test_mode, next_action="wps_upload(preview_id)"
```

`tables[i]`：`sheet/file_id/drive_id/target_date/target_col/target_header/weekday_number/
append_row/last_data_row/row_keys/insert_blocks/format_rows/columns/sort_enabled/
sort_range/sort_key_col/sort_probe_col/sort_mismatch/unknown_addresses/blocked_reason/
previous_batch/warnings/changes[]/counts{to_update,to_append,unchanged,skipped,warned,blocked}`

`changes[j]`：`kind("existing"/"new")/name/phone/address/meal_type/meal_kind/row/slot/
delta/local_meals/ledger_prev/local_rows/total_before/total_after/target_col/
target_occupied/target_ok/needs_write/target_blocked/fill_type/fill_kind/fill_formula/
insert_row/detail`

**W5**：`wps_enabled=false` 时预览直接拒绝，**不读云端、不建计划、不发令牌**。

---

## 4. `wps_upload(preview_id)`

请求：`POST /api/wps_upload`，`["<preview_id>"]`。

### 4.1 成功

```jsonc
{
  "ok": true, "status": "success", "reason": "", "code": "", "next_action": "",
  "written": 1, "failed": 0, "written_verified": 1,
  "planned_summary": {"kind": "plan", "rows": {"to_update": 1, "to_append": 0, ...}},
  "execution_summary": {"kind": "execution", "sheets": {...}, "rows": {...}},
  "summary": "<= execution_summary>", "stats": "<= execution_summary>",
  "summary_stats": "<= planned_summary>",
  "operation_id": "op-000001-xxxxxx", "preview_id": "pv-...", "target_date": "2026-09-20",
  "tables": [...], "blocked": [], "warnings": [], "text": "...",
  "executor_status": "ok", "executor_next_action": "", "executor_operation_id": "wps-...",
  "journal_path": "...", "recovery": null,
  "verification_missing": false, "contradictory": false,
  "possible_write": true, "uncertain": false, "test_mode": false,
  "failed_sheets": [], "result": {...B 执行器原始返回...}
}
```

`status="noop"` 同样是 `ok=true`（执行器确认无需写入），不要渲染成“成功更新 N 行”。

### 4.2 非成功

| `status` | 含义 | `next_action` | 用户动作 |
| --- | --- | --- | --- |
| `uncertain` | 可能已写但无法确认（含 `verification_missing/contradictory`） | 固定「只读核对，不重新上传」 | **不要重试**；只读核对云端，确认后重新预览 |
| `blocked` | 本地账本/意图日志不可用或仍有防重复闸门 | `fix_journal` / 人工核对指引 | 联系管理员修复或走恢复入口 |
| `failed` | 明确失败，未成功写入 | `repreview` | 查原因后重新预览 |
| `partial` | 部分表失败 | 建议 `repreview` | 核对失败表 |
| `recovered` / `not_started` | 处理了历史未完成操作，**本轮计划没有执行** | `repreview` | 重新预览（旧令牌不可复用） |
| `rejected` | 前置闸门拒绝（下表） | 见 `code` | 见下表 |

拒绝 `code`（全部可证明零写入，`written=0, failed=0`、
`execution_summary.proven_no_write=true`）：

| `code` | 触发 | 说明 |
| --- | --- | --- |
| `missing_preview` | 无参/空 `preview_id` | 旧无参上传已禁用 |
| `wps_disabled` | `wps_enabled=false`（W5） | 关闭动作一发生（`save_wps_config({enabled:false})`）就**立刻作废所有未使用令牌**，关闭期间旧 `preview_id` 一律不可用；重新开启后也必须重新预览 |
| `preview_not_found` / `preview_expired` / `preview_consumed` | 不存在 / 超 10 分钟 / 已消费 | 重新预览 |
| `preview_changed` / `preview_invalidated` | 本地文件、目标表配置、日期/时段、排序、地址顺序、计划指纹变化 | 重新预览 |
| `operation_conflict` | 有互斥操作（订单/闪时送/上传/授权/更新/只读入口） | 等待或查 `operation_status` |
| `local_file_changed` / `local_file_unreadable` / `unauthenticated` | 本地表变化或不可读 / 未授权 | 处理后重新预览 |
| `cloud_error` / `unexpected` / `local_state_blocked` | 执行期异常 | `written/failed` 可能为 `null`（未知），必须按“未知”展示 |

**W1（跨进程旧计划）**：计划携带构建时的账本快照；`apply_plan` 在跨进程锁内比较
“计划快照 vs 锁内最新磁盘账本”，不一致时零云端写入并返回
`status="failed"` / `next_action="repreview"`（`reason` 含“请重新预览”）。
前端只需按 `next_action` 提示重新预览即可。

---

## 5. `wps_check_copies()` 与 `sss_day_orders()`

两者都是只读云入口，**W7：与上传/任务共用同一互斥槽位**。

**与 W5 的边界（明确，不是遗漏）**：`wps_enabled=false` 只拒绝 `wps_preview` /
`wps_upload`（会派生上传/写入链路）；`wps_check_copies`（副本结构核对诊断）与
`sss_day_orders`（闪时送下单来源名单）都是**只读**入口，且后者属于下单流程而不是
云同步开关的语义范围，因此不受 `wps_enabled` 影响。它们同样受进程内互斥保护。

**异常安全**：三个只读入口在内部抛异常时（例如 `effective_tables()` 配置非法、
`kdocs-cli` 缺失、非 `WpsCloudError` 的意外异常）会**先释放互斥槽位再把异常抛出**
（既有异常语义不变），不会出现“一次失败把 Bridge 永久锁死、之后所有操作都
`operation_conflict`”的情况。前端如遇 500，重试即可；`operation_status().active`
必须是 `false`。

冲突时返回：

```jsonc
// wps_check_copies
{"ok": false, "reason": "busy", "status": "rejected", "code": "operation_conflict",
 "operation_id": "op-...", "message": "已有云文档上传进行中，已拒绝核对云文档副本…",
 "next_action": "等待云文档上传结束或查询 operation_status"}

// sss_day_orders
{"ok": false, "reason": "<同上 message>", "status": "rejected",
 "code": "operation_conflict", "operation_id": "op-...", "next_action": "..."}
```

成功结构不变：`wps_check_copies → {ok, drifted[], tables[], all_aligned}`；
`sss_day_orders → {ok, target_date, date_text, total, meals{...}, archive, ...}`。

前端行为：遇到 `operation_conflict` 时不要重试轰炸，提示“另一个任务正在运行，
请等待后刷新”，并可用 `operation_status` 显示当前是谁在跑（`mode`）。

---

## 6. `wps_recovery_status()`

> **注记（2026-11-06）**：前端 UI 入口已于 2026-11-06 移除；接口保留，供 API/人工恢复用。

只读，普通用户可调用。普通用户返回 `scope="summary"`（无 `operations`）；
管理员返回 `scope="admin"`（白名单 DTO）。

本版本新增 `retired_guarded`（管理员带审计退场、但保留同目标防重复闸门）：

```jsonc
"counts": {"planned":0,"writing":0,"ledger_pending":0,"uncertain":0,
           "verified":0,"failed":0,"not_started":0,"retired_guarded":1},
"summary": {..., "uncertain_count":0, "failed_count":0, "not_started_count":0,
            "retired_guarded_count":1, "has_pending":false, "needs_review":true,
            "guidance":"存在不确定结果：请先只读核对云端与日志，不要直接重传"},
"next_action": "manual_reconcile"
```

管理员 `operations[]` 中该操作：`status="retired_guarded"`、`pending=false`、
`error_code="wps_recovery_retired_guarded"`、
`allowed_next_actions=["manual_reconcile"]`。

状态含义与下一步：

| `status` | 含义 | 允许动作 |
| --- | --- | --- |
| `planned` / `writing` / `ledger_pending` | 未完成（可能已写云端） | 管理员走恢复流程（`recover_journal`） |
| `uncertain` | 无法判定 | 只读核对（`manual_reconcile`） |
| `retired_guarded` | 已带审计退场，**同日期+云表仍被闸门阻断** | 只读核对；证实后才能清除闸门 |
| `failed` | 已确认未写入 | 重新预览 |
| `not_started` | 已确认完全未执行 | 重新预览 |
| `verified` | 已确认完成 | 无 |

---

## 7. `wps_recovery_resolve(payload)` —— 管理员专用（W3）

> **注记（2026-11-06）**：前端 UI 入口已于 2026-11-06 移除；接口保留，供 API/人工恢复用。

请求（数组单对象或对象键值均可）：

```jsonc
// 两种合法写法，二选一（数组里必须是**对象**，不要放 JSON 字符串）
[{"operation_id": "wps-0123456789abcdef", "decision": "retire_guarded",
  "confirm": "retire_guarded", "note": "人工核对云端后仍无法判定",
  "confirm_structure_checked": true}]

{"operation_id": "wps-0123456789abcdef", "decision": "retire_guarded",
 "confirm": "retire_guarded", "note": "人工核对云端后仍无法判定",
 "confirm_structure_checked": true}
```

把 JSON 字符串放进数组（`["{...}"]`）不会被解析：那种写法只会被当成
`operation_id` 并返回 `invalid_operation_id`（失败关闭，但前端会永远调不通）。

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `operation_id` | ✅ | 必须是内部格式 `wps-<16位小写hex>`；用 `wps_recovery_status` 取 |
| `decision` | ✅ | `retire_guarded` / `cloud_verified` / `cloud_untouched` / `keep`（别名 `retire/abandon/...` 归一到 `retire_guarded`） |
| `confirm` | ✅ | **逐字确认**：必须与 `decision` 完全相同 |
| `note` | ✅ | ≥4 字符的人工核对说明，写入 journal 审计 |
| `confirm_structure_checked` | 仅 `retire_guarded` | 必须为 `true`（确认已人工核对云端表结构） |

失败响应（HTTP 200，`ok=false`；`changed=false`，不改任何文件）：

| `code` | 触发 | `next_action` |
| --- | --- | --- |
| `forbidden` | 非管理员（HTTP 层是 403 `admin_only`） | 联系管理员 |
| `invalid_operation_id` | ID 格式非法 | 用 `wps_recovery_status` 重新取 |
| `decision_not_allowed` | 决策不在白名单（附 `allowed_decisions`） | 选择允许的决策 |
| `note_required` | 备注为空或过短 | 补充 `note` |
| `confirmation_required` | `confirm != decision` | 重新提交并逐字确认 |
| `structure_confirmation_required` | 未传 `confirm_structure_checked=true` | 确认已核对后重试 |
| `operation_conflict` | 其他互斥操作进行中 | 等待后重试 |
| `not_found` | 该 operation 不存在/已归档 | 重新查询 |
| `not_pending` | 已确认完成，无需备注 | 无需操作 |
| `cli_unavailable` | 需要读云端的决策但 kdocs-cli 不可用 | 先完成授权 |
| `cloud_verify_failed` / `cloud_not_untouched` | 云端**证明不了**“已完成/完全未执行” | `manual_reconcile`（**不得**当作可重传） |
| `journal_write_failed` / `journal_unreadable` / `local_state_blocked` | 本地日志不可写/不可读 | 先修复本地日志 |
| `internal_error` | 未预期异常 | 查看日志后重试 |

成功响应：

```jsonc
{
  "ok": true,
  "status": "retired_guarded" | "cloud_verified" | "cloud_untouched"
            | "keep_recorded" | "already_retired",
  "code":   "<同上>",
  "reason": "已按管理员决策处理，本地 journal 已写入审计",
  "next_action": "manual_reconcile" | "repreview",
  "contract_version": 1,
  "read_only": false,
  "cloud_write": false,                  // 本入口永不写云端
  "operation_id": "wps-0123456789abcdef",
  "operation_ref": "wps-op:abc123def456",
  "changed": true,                       // already_retired 时为 false
  "verified_on_disk": true,              // 重新读盘确认效果已落盘
  "scope": {
    "operation_ref": "wps-op:...",
    "target_dates": ["2026-09-20"],
    "target_refs": ["wps-target:..."],
    "sheet_count": 1,
    "guard_retained": true,
    "blocking": "retired_guarded" | "pending" | "none"
  },
  "audit": {"actor": "admin@example.com", "at": "2026-09-20T10:00:00",
            "decision": "retire_guarded", "note_recorded": true,
            "duplicate": false, "effects": {"cloud_written": false,
            "guard_retained": true, "blocking": "retired_guarded",
            "auto_retry_allowed": false}},
  "recovery": {"counts": {...}, "next_action": "manual_reconcile",
               "error_code": "", "summary": {...}}
}
```

语义要点（前端必须如实呈现）：

- `retire_guarded`：只把旧任务带审计地退出全局 pending；**同一 `target_date`+云表
  的防重复闸门仍在**，`apply_plan` 会以 `uncertain` + `manual_reconcile` 拒绝写入。
  即：**未知写入结果不会因为“退场/归档”变成可以自动重传**。
- `cloud_verified` / `cloud_untouched`：会重新只读云端并按实际证据判定；证明不了就
  失败（`cloud_verify_failed` / `cloud_not_untouched`），**不是**强制清除。
- `keep`：只写审计备注，保持阻断。
- 重复请求幂等：已退场再提交同一 `retire_guarded` → `status="already_retired"`、
  `changed=false`，**不再写盘**。
- 响应里**不含** sheet 原名、`file_id`、客户姓名/电话/地址、异常原文。
- 前端没有“强制清除 uncertain”入口；不要为它设计按钮。

---

## 8. 任务事件里的 `blocked_concurrent`（R6-9）

闪时送 runner 拿不到批次级跨进程锁时返回 `status="blocked_concurrent"`
（未发送任何 POST）。Bridge 映射：

```jsonc
// task:error payload
{
  "status": "blocked_concurrent", "result_status": "blocked_concurrent",
  "ok": false, "success": false, "real_order": false,
  "stopped": true, "partial": false, "blocked": true,
  "uncertain": false, "needs_review": false,
  "message": "另一个任务正在运行，请等待后刷新（本次未发送任何下单请求）",
  // runner 有更详细的说明时优先用它（例如“另一进程正在处理同一批次…未发送任何 POST”）；
  // runner 没给时 Bridge 兜底为“另一个任务正在运行，请等待后刷新”。
  "next_action": "另一进程正在处理同一批次或跨进程锁不可用；未发送任何 POST，请等待锁释放后重试…"
}
```

前端要求：

- **新增 `blocked_concurrent` 分支**，标题“另一个任务正在运行”，
  提示“请等待后刷新”，`level` 用 `warning`/`info`（不是 error），
  `needsReview=false`（不需要对账）；
- **不得**落入“站内对账失败 / 任务失败 / 结果不确定”分支：
  本次没有发送任何下单请求；
- 日志级别为 `WARN`。

---

## 9. `operation_status()` 新增 mode

只读入口也占互斥槽位，冲突时会把占用者显示出来：

```text
order / sss / wps_upload / wps_authorize / wps_logout / check_update / install_update
wps_preview / wps_check_copies / sss_day_orders / wps_recovery_resolve
wps_reupload_check / wps_reupload_upload                                ← 新增
```

因此 `operation_status().mode` 与 `_MODE_LABELS` 的中文名可用于“谁在跑”的提示：

| mode | 中文 |
| --- | --- |
| `wps_preview` | 云文档预览 |
| `wps_check_copies` | 云文档副本核对 |
| `sss_day_orders` | 云端当天名单读取 |
| `wps_recovery_resolve` | 旧任务恢复/退场 |
| `wps_ledger_rebuild` | 账本锚点重建 |
| `wps_reupload_check` | 核对并补传（只读核对） |
| `wps_reupload_upload` | 云文档补传 |

---

## 12. `wps_ledger_rebuild(payload)` —— 账本锚点重建（2026-10-15 新增）

> **注记（2026-11-06）**：前端 UI 入口已于 2026-11-06 移除；接口保留，供 API/人工恢复用。

账本是唯一的幂等锚点（云端只存总餐次与日期格），锚点一丢增量从任何地方都推算不
出来。这个入口是账本丢失/损坏之后**唯一**能继续上传的出路；设计与取舍见
`design/WPS-账本丢失与损坏的兜底.md` 第 7.1 节。

**两段式**（与预览/上传同一套纪律）：

```jsonc
// ① 只读提案：不写任何东西（不写云端、不写账本、不发令牌）
{}                       // 或 body=[]、{"confirm": ""}

// ② 确认写入：只写**本地账本**（先留档原件），仍然不写云端
{"confirm": "rebuild",   // 逐字确认，必须完全等于 rebuild
 "note": "账本丢失，按云端日期格核对后重建",   // ≥4 字符，写进账本审计
 "expected_fingerprint": "<① 返回的 fingerprint>"}
```

① 成功（`ok=true`，`read_only=true`，`ledger_write=false`，`cloud_write=false`）：

```jsonc
{"status": "rebuild_ready", "target_date": "2026-09-20",
 "ledger_state": "missing_with_history", "ledger_lost": false,
 "ledger_path": "…/wps_sync_state.json", "fingerprint": "<64hex>",
 "counts": {"mark_synced": 3, "leave_empty": 12, "cloud_person_absent": 4,
            "cloud_cell_marked": 3, "cloud_cell_empty": 8, "rows": 15,
            "people": 3, "sheets": 2, "skipped_sheets": 1},
 "tables": [{"sheet": "东湖中餐", "file_id": "…", "target_date": "2026-09-20",
             "skipped_reason": "",
             "rows": [{"name": "…", "phone": "…", "slot": 1, "local_meals": 6,
                       "cloud_present": true, "cell_marked": true,
                       "cell_value": "1", "decision": "mark_synced",
                       "reason": "cloud_cell_marked", "anchor": 6,
                       "order_no": "W1", "row": 3}]}],
 "warnings": ["…"], "next_action": "wps_ledger_rebuild(confirm='rebuild')"}
```

逐行判定（**方向永远宁漏勿重**：漏加能人工补，重复加要按云端日期格往回减）：

| 本地这一行 | 云端 | `decision` | 后果 |
| --- | --- | --- | --- |
| 云端有这个人 | 目标日期格已有值（我们写的 `1`，或协作者写的 `0` 等） | `mark_synced` | 锚点 = 本地餐次，下一批 +0，不写云端 |
| 云端有这个人 | 目标日期格是空的 | `leave_empty` | 留空，下一批正常加 |
| 云端**没有**这个人 | 无所谓 | `leave_empty` | 必须留空，否则这一批的新客户永远建不出来 |

② 失败响应（HTTP 200，`ok=false`，`changed=false`，不改任何文件）：

| `code` | 触发 | `next_action` |
| --- | --- | --- |
| `confirmation_required` | `confirm != "rebuild"` | 逐字重新确认 |
| `note_required` | `note` 少于 4 字符 | 补充 `note` |
| `rebuild_changed` | 云端或本地表在提案之后变化（指纹不一致） | 重新生成提案 |
| `wps_disabled` | `wps_enabled=false` | 开启后重试 |
| `operation_conflict` | 其他互斥操作进行中 | 等待后重试 |

② 成功（`cloud_write=false`；`verified_on_disk` 是**重新读盘**证明锚点已落盘）：

```jsonc
{"ok": true, "status": "rebuilt", "code": "rebuilt",
 "changed": true, "ledger_write": true, "verified_on_disk": true,
 "written_people": 3, "written_slots": 3,
 "backup": "…/wps_sync_state.json.pre-rebuild-<12hex>",
 "replaced_corrupt": false,
 "audit": {"source": "cloud_scan", "fingerprint": "…",
           "effects": {"cloud_written": false, "ledger_written": true}},
 "next_action": "repreview"}
```

语义要点：

- **永不写云端**（`cloud_write` 恒为 `false`），也**不解除**任何防重复闸门：账本锚点
  与意图日志闸门是两条独立防线。重建完仍然要走「预览 → 上传」。
- 账本损坏时也能跑：先留档原件（`<账本>.pre-rebuild-<摘要>`），再从空账本重建本批，
  返回 `replaced_corrupt=true`；健康账本上其它日期/其它表的锚点原样保留。
- 没有任何一行判成 `mark_synced` 时返回 `status="rebuild_noop"`、`changed=false`，
  一个字节都不写。
- 本地批次日期与目标日期不符（整表拒绝写入）的表**不重建**，在 `skipped_reason`
  里说明 —— 那时本地行与目标日期不对应，没有可推断的前提。

## 13. `wps_ledger_salvage(payload)` —— 账本抢救（2026-10-15 新增）

> **注记（2026-11-06）**：前端 UI 入口已于 2026-11-06 移除；接口保留，供 API/人工恢复用。

账本读盘时有一道很严的校验：**一个人的一条数据坏掉，整本账本就读不出来**，预览与
上传全部失败关闭。但账本结构是「日期 → 表 → 人 → 槽位」互相独立的映射，一处坏不
该整本陪葬。这个入口把**坏的那几条丢掉**、好的锚点原样留下。

判据与严格校验**完全同源**（同一个检查函数），所以抢救结果一定还能被读回来；
写盘前还有一道自查，过不了宁可不写。

**两段式**，与重建同一套纪律：

```jsonc
{}                          // ① 只读清单：不写任何东西
{"confirm": "salvage",      // ② 逐字确认，必须完全等于 salvage
 "note": "账本损坏，按清单抢救"}   // ≥4 字符，写进账本审计
```

① 成功（`ok=true`，`read_only=true`，`ledger_write=false`，`cloud_write=false`）：

```jsonc
{"status": "salvage_ready", "changed": false, "ledger_path": "…/wps_sync_state.json",
 "counts": {"kept_people": 12, "kept_batches": 3,
            "dropped_people": 2, "dropped_batches": 1, "dropped_total": 3},
 "dropped": [{"scope": "person", "day": "2026-09-20", "file": "…",
              "name": "张三", "phone": "138…", "reason": "账本 slots 值非法"}],
 "warnings": [], "next_action": "wps_ledger_salvage(confirm='salvage')"}
```

`dropped[]` 里带**姓名与电话**（与「账本锚点重建」提案同一口径）：用户必须知道丢的
是**谁**的锚点，才能去核对那些人这一批到底加没加过。`scope` 是 `person` / `batch` /
`day`（整层坏掉时没有姓名，只有层级）。清单最多列 64 条，`dropped_total` 是真实总数。

② 成功（`cloud_write=false`；`verified_on_disk` 是重新读盘证明账本能读回来了）：

```jsonc
{"ok": true, "status": "salvaged", "changed": true, "ledger_write": true,
 "verified_on_disk": true, "backup": "…/wps_sync_state.json.pre-salvage-<12hex>",
 "ledger_state": "ok", "ledger_lost": false,
 "audit": {"source": null, "note_recorded": true,
           "effects": {"cloud_written": false, "ledger_written": true}},
 "next_action": "repreview"}
```

失败与拒绝（HTTP 200，`ok=false`，`changed=false`，不改任何文件）：

| `code` / `status` | 触发 | `next_action` |
| --- | --- | --- |
| `confirmation_required` | `confirm != "salvage"` | 逐字重新确认 |
| `note_required` | `note` 少于 4 字符 | 补充 `note` |
| `missing` / `unreadable` | 账本文件不在 / 读不出来 | 检查数据目录；改走重建 |
| `parse_failed` | 连 JSON 都解析不了 | **改走「账本锚点重建」**（原件已留档） |
| `unsalvageable` | 根节点或 `batches` 结构非法 | 改走重建 |
| `self_check_failed` | 抢救结果过不了自查（程序 bug） | 报维护者；不要上传 |
| `nothing_to_salvage` | 账本本来是好的 | 一个字节都没写；重新预览 |
| `operation_conflict` | 有上传/恢复正持有 `<账本>.oplock` | 等它结束后重来 |

语义要点：

- **只写本地账本**，不读云端、不写云端，也不碰意图日志；
- **不看 `wps_enabled`**：这是纯本地修复，云同步关着也必须能用（否则用户被锁死）；
- 与 `apply_plan` / 恢复入口共用 `<账本>.oplock`：上传正在写账本时抢着抢救，会把那
  一批刚写下的锚点覆盖掉，所以宁可明确拒绝；
- 写盘前先留档原件（`<账本>.pre-salvage-<内容摘要>`），并在账本根节点记一条审计；
- 健康账本调用它返回 `nothing_to_salvage`，**不会**做一次无谓的重写。

## 10. 验证证据（本契约的可复现命令）

```bash
# W1 真实 build_plan/apply_plan 流经 Bridge（含 stale 零写入 + 旧接线反证）
python3 -m pytest -q tests/test_bridge_wps_e2e.py

# W5/W7 服务端闸门与只读入口互斥
python3 -m pytest -q tests/test_bridge_wps_gates.py

# W3 管理员权限/确认/审计/重复请求保护
python3 -m pytest -q tests/test_bridge_wps_admin_recovery.py

# W6 计划口径 vs 执行口径
python3 -m pytest -q tests/test_bridge_wps_result_counts.py

# R6-9 blocked_concurrent 映射
python3 -m pytest -q tests/test_bridge_task_results.py

# HTTP 权限（令牌闸门 / 经网关的请求一律 403）
python3 -m pytest -q tests/test_web_server.py

# 全量（本轮实测 1348 passed, exit 0）
python3 -m pytest -q
ruff check app tests
```

本轮独立复核结论（离线，合成数据 / 临时目录 / FakeCli）：

- W1 两层保护（B 的计划快照比较 + Bridge 的共享账本对象比较）**各自都能独立拦住**
  并发提交；两层同时关掉才复现旧接线的真实写云；
- 用 `os.fork()` 起真进程在窗口内提交账本 → 生产 Bridge 路径零云端写入；
- W7 冲突时云端调用次数为 0，真实线程并发下只读入口立即返回且无死锁；
- `wps_enabled=False` 时预览/上传连 `kdocs-cli` 都不会被调用。

---

## 11. 前端迁移清单（按优先级）

> 第 1、2、4、5 条是**独立复核在真实前端代码上实测到的用户可见缺陷**（不是理论风险）。
> 后端已经按契约返回正确字段；在 D 完成这些改动前，界面会显示下面“实测现象”一列。

| # | 文件 / 位置 | 必须改成 | 不改的实测现象 |
| --- | --- | --- | --- |
| 1 | `frontend/src/components/CloudForm.tsx:993`（`result.summary.to_update` 等） | 计划行数读 `planned_summary.rows.*` 并标注“计划”；成功行数读 `execution_summary.rows.verified`，为 `null` 时显示“实际写入行数未知，请只读核对云端” | **成功上传（计划 1 行 / 实际 1 行）渲染成“更新 0 · 新增 0 · 跳过 0 · 不变 0”**，真实写入行数无处可看 |
| 2 | `frontend/src/lib/bridge.ts` 的 `WpsUploadResult` 类型 | 补 `planned_summary` / `execution_summary` / `rows_unknown` / `summary_stats` / `counts_source` 字段 | 类型层拿不到新字段，后续改动继续踩坑 |
| 3 | 上传/预览失败卡片 | 按 `code` + `next_action` 渲染；只有 `execution_summary.proven_no_write === true` 时才可显示“未写入任何内容” | 可能把“未知”渲染成“没写过” |
| 4 | `frontend/src/lib/taskOutcome.ts`（`blocked_concurrent` 无分支，`payload.blocked=true` 命中“任务被阻断”分支） | 新增 `blocked_concurrent` 分支：标题“另一个任务正在运行”，`level`/`toast` 用 `warning`（或 `info`），`needsReview=false`，文案“请等待后刷新” | 实测输出 `{level:"error", toast:"error", title:"任务被阻断 · 待核对", needsReview:true}` |
| 5 | `frontend/src/lib/operationStatus.ts`：`viewOfOperation` 的 `default:` 分支；`operationViewFromStatus('blocked_concurrent')`；`operationModeLabel(...)` | `blocked_concurrent` 单独渲染成“另一个任务正在运行 / 等待后刷新”（`tone` 不要用 `danger`、`needsReview=false`）；`operationViewFromStatus` 补该状态而不是回退 `ready`；`operationModeLabel` 补 4 个新 mode 的中文名 | 实测：`viewOfOperation` → `{key:"error", label:"闪时送下单失败", tone:"danger", needsReview:true}`；`operationViewFromStatus('blocked_concurrent')` → 回退成**“就绪 / 没有正在执行的任务”**（与前者互相矛盾）；`operationModeLabel('wps_preview'…)` 返回原始英文 mode |
| 6 | 恢复面板 | `wps_recovery_status` 增加 `retired_guarded` 计数与 `wps_recovery_retired_guarded` 文案；管理员按钮接 `wps_recovery_resolve`（`[{...}]` 或 `{...}`，必须带 `confirm`=decision、`note`、退场的 `confirm_structure_checked=true`），重复点击处理 `already_retired` | 管理员没有解除阻断的入口 |
| 7 | 全局冲突提示 | 统一文案“另一个任务正在运行，请等待后刷新” | 各处文案不一致 |

`bridge.ts` 的 `OperationMode` / 状态联合类型也要补上
`wps_preview` / `wps_check_copies` / `sss_day_orders` / `wps_recovery_resolve`
与 `blocked_concurrent`（见第 8、9 节）。

---

## 13. `wps_reupload_check(sheets)` / `wps_reupload_upload(check_id)` —— 核对并补传（2026-11-10 新增）

用途：上传成功后云端可能「看不到」这批餐，而账本已记「本批已同步」，重新预览只会是
no-op。本入口先**只读核对**最近一次上传在云端缺哪些订单，确认后**只补缺失的格子**
（规则见 [WPS-SYNC-RULES.md](WPS-SYNC-RULES.md) 第 9 节）。

### 13.1 `wps_reupload_check(sheets?)` —— 只读核对 + 一次性令牌

请求：

```jsonc
null / 省略                       // = 全部有上传记录的子表
["东湖中餐"]                      // 单表：字符串数组
["东湖中餐", "衣锦中餐"]           // 多表：字符串数组
[]                                // 空选择 = 拒绝（empty_sheets），不是「全部」
```

成功（`ok=true`；**零云端写入、零账本/日志写入**）：

```jsonc
{"ok": true, "status": "check_ready",   // check_ready / noop / blocked
 "reason": "", "code": "",
 "next_action": "wps_reupload_upload(rw-…)",
 "check_id": "rw-1712345678901-abcdef123456",   // 一次性令牌（前缀 rw-）
 "created_at": "2026-11-10T21:00:00", "expires_at": "2026-11-10T21:10:00",
 "expires_in": 600, "ttl_seconds": 600, "state": "valid",
 "target_date": "2026-11-11", "test_mode": false,
 "context_fingerprint": "<64hex>", "plan_fingerprint": "<64hex>",
 "fingerprint": {"context": "<64hex>", "plan": "<64hex>"},
 "summary": {"sheets": 1, "writeable_sheets": 1, "to_resend": 3,
             "present": 10, "manual": 1, "complete_sheets": 0,
             "blocked_sheets": 0},
 "tables": [{
   "sheet": "东湖中餐", "file_id": "…", "target_date": "2026-11-11",
   "status": "ready",        // ready / partial / complete / manual / blocked
   "reason": "", "pending": false,
   "counts": {"total": 3, "to_resend": 3, "present": 0, "manual": 0},
   "orders": [{
     "order_no": "W1", "name": "张三", "phone": "138…", "slot": 1,
     "kind": "existing",           // existing / new
     "local_meals": 2,
     "status": "missing_meals",    // present / missing_row / missing_meals /
                                   // missing_mark / missing_fields / manual
     "missing": ["meals", "mark"], // row / meals / mark / fields
     "missing_meals": 2,
     "expected_total": 7, "before_total": 5, "actual_total": 5,
     "expected_mark": "1", "actual_mark": "", "actual_row": 3,
     "reason": ""                  // manual 时写原因
   }],
   "warnings": [], "target_col": 4, "target_header": "11.11 周三",
   "last_upload": {"operation_id": "wps-…", "sheet_key": "…",
                   "updated_at": "…", "op_status": "verified",
                   "status": "verified"},
   "plan_fingerprint": "<64hex>"
 }],
 "warnings": [], "archive_warnings": [],
 "target_tables": {"东湖中餐": {"file_id": "…", "target_date": "2026-11-11"}}}
```

要点：

- **只读**：不写云端、不写账本/日志；不发任何写请求；
- 只核对每张子表**最近一次**上传记录（热日志 + `.archive`）；该记录仍未结案时
  `tables[].pending=true`、整表 `blocked`，只读展示云端实际值但不能补传；
- 目标云文档与当前生效目标不一致（测试/正式切换、换了文件）→ 整表 `blocked`；
- `summary` 是**核对口径**（订单数），不是行数。

拒绝（`ok=false`，全部可证明零写入）：

| `code` | 触发 | `next_action` |
| --- | --- | --- |
| `wps_disabled` | 云同步关闭 | 开启后重试 |
| `missing_check` / `check_not_found` / `check_expired` / `check_consumed` / `check_invalidated` / `check_changed` | 令牌缺失/不存在/过期/已用/失效/核对后变化（仅上传接口） | `重新核对` |
| `no_upload_record` | 没有任何上传记录（日志已归档/全新安装） | 先完成一次上传 |
| `bad_sheets` / `empty_sheets` | 选表非法或为空 | 重新选择 |
| `local_state_blocked` / `local_ledger_lost` | 账本/日志不可用或丢过锚点 | 修本地日志/账本 |
| `unauthenticated` | 未授权 WPS | 去授权 |
| `cloud_error` / `unexpected` | 读云端/内部异常 | 查看日志后重试 |
| `operation_conflict` | 其它任务占用互斥槽位 | 等待后重试 |

### 13.2 `wps_reupload_upload(check_id)` —— 只补缺失部分

请求：`["rw-…"]` 或 `{"check_id": "rw-…"}`；可选第二个参数 `sheets`
（`["rw-…", ["东湖中餐"]]` / `{"check_id": "rw-…", "sheets": [...]}`）
只补核对结果里勾选的子表，省略 = 核对时覆盖的全部子表；传入不在核对结果里的
子表返回 `bad_sheets`，空数组返回 `empty_sheets`（均零写入）。

执行前会**重新只读核对**并比较 `context_fingerprint`/`plan_fingerprint`/日志记录身份；
任何变化都**零写入**并返回 `check_changed`（必须重新核对）。通过后只把核对出的缺失
格子交给执行器（`apply_plan`），已完整的行、无法判定的订单、协作者写的 `0` 一律不动。

成功（`ok=true`，`status` 沿用执行器口径）：

```jsonc
{"ok": true, "status": "ok",          // ok / noop / partial / failed / uncertain / blocked
 "reason": "", "code": "",
 "next_action": "none",
 "operation_id": "op-…", "executor_operation_id": "wps-…",
 "check_id": "rw-…", "target_date": "2026-11-11", "test_mode": false,
 "planned_summary": {"kind": "plan", "rows": {"to_update": 3, "to_append": 0, …}},
 "execution_summary": {"kind": "execution", "sheets": {…}, "rows": {…}},
 "tables": [{ …13.1 的逐表结构…,
              "write": {"status": "ok", "reason": "", "uncertain": false,
                        "next_action": "none", "people": 3, "cells": 5,
                        "problems": []}}],
 "written": 1, "failed": 0, "uncertain": false, "failed_sheets": [],
 "warnings": [], "result": {"written": 1, "failed": 0, "status": "ok",
                            "sheets": [{"sheet": "东湖中餐", "status": "ok", …}]}}
```

铁律：

- 写入必须走现有执行器：意图日志先落盘、写前只读复核、逐格回读校验、账本锚点提交；
- 不允许整表覆盖/强制重传；**无法判定的订单不写**；不得降低云端数值；
- 补传成功后账本锚点仍等于「本批本地餐次」，之后普通预览是 no-op；
- 与普通上传共用互斥槽位；令牌一次性、10 分钟有效。
