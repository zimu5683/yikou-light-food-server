# 更新记录

只记录**已发布**的版本；开发过程资料见 `design/archive/`（历史，含逐轮迭代日志），
当前手册与规则见 `README.md` 与 `docs/`。

## 3.6.33

两个 WPS 云同步调整：**上传表格对应关系**（固定 8 个本地子表逐行搜索并选择云端表格，
取代测试模式/测试副本）与 **缺少目标日期列时仍补齐资料**（只补资料、不写日期 1）。
「闪时送下单」的云端名单读取共用同一份映射，并在读取前校验云端表格名称未变。

### 新增：上传表格对应关系

背景：旧配置把正式表 `file_id` 写死在配置里，协作者重建当月表或改名后只能手改配置，
界面也无法搜索云端文件；测试模式/测试副本的切换又容易让人写错目标。

- `app/core/config.py`：`wps_tables` 条目改为 `{name, file_id, drive_id?}` 并固定只接受
  8 个本地子表（东湖/衣锦/医学院 × 中餐/晚餐、杭电 × 午餐/晚餐），出厂映射补齐云端表格
  名称；显式清空某子表不再被出厂默认补回，旧配置仅缺名称且 `file_id` 等于出厂默认时
  补回默认名称，自定义 ID 缺名称则要求重新选择；
- `app/api/bridge.py`：新增只读桥接 `wps_search_tables(keyword)`（带统一操作互斥占位，
  空关键词直接拒绝），返回去重后的 `WpsSearchItem` 列表；`wps_status` 返回 `name` /
  `drive_id` / `mapping_error` 并移除 `test_mode` / `writing_test_copies` /
  `production_tables` 等测试模式字段；移除 `restore_wps_production_tables` 与
  `wps_check_copies`；
- `app/wps/cli.py`：`effective_tables` 校验固定 8 子表、名称+ID 完整且不同本地子表不
  指向同一云文档；新增 `search_files` / `file_info` / `file_info_many`（`drive
  search-files`、`drive get-file-info`，支持批量时一次批量进程取回全部文件信息）、
  `search_result_items` 与 `verify_effective_tables`（按 `file_id` 核对云端当前名称仍与
  保存名称一致，改名、删除、读不到或 `file_id` 变化一律拒绝并提示重新搜索选择）；
- 预览、上传、补传与「闪时送下单」云端名单读取（`app/ordering/roster.py`）在访问云端前
  都走同一映射与名称校验，不会拿旧 ID 猜表或悄悄换表；
- `frontend/src/components/CloudForm.tsx` / `frontend/src/lib/bridge.ts`：新增「上传表格
  对应关系」卡片，逐子表搜索、选择、清除；旧配置只有 ID 时显示「待重新选择」；
  移除「测试模式」开关、「重新核对副本一致性」与副本一致性卡片；
  `frontend/src/components/TitleBar.tsx` 云同步状态改为「写入云端表格」；
- `app/main.py` 的 `--wps-check` / `--sss-import-check` 自检输出同步新映射字段。

### 新增：缺少目标日期列时仍补齐资料

- `app/core/config.py`：新增 `wps_missing_date_fill_tables`（默认 8 张子表全选，
  显式空列表 = 关闭），`save_wps_config` 白名单更新并落盘；
- `app/wps/planner.py` / `app/wps/models.py` / `app/wps/executor.py`：云端没有目标日期列
  且该表被勾选时，仍补齐/新增姓名、地址、电话、类型、餐种、总餐次与公式（已出餐/剩余餐
  按其它日期列生成），但**不写日期 1、不新建日期列**；日期区间没有任何日期列时跳过公式
  并警告；上传前复核若发现目标日期列已出现则拒绝写入并要求重新预览；上传成功后账本照常
  记录，重复上传不重复加餐；未勾选的表保持旧行为（只提示、不写入）；
- `app/api/bridge.py` / `app/api/preview.py`：预览与上传结果返回 `target_missing` 与
  结构化 `missing_date_fill`（涉及子表、行数、写入行数与说明文案），逐表/逐行文字也标明
  「不写日期 1」；
- `app/wps/recovery.py` / `app/wps/rebuild.py` / `app/wps/reupload.py`：意图日志、文件
  核对、补传指纹与账本重建识别 `target_missing`；重建在没有目标日期列时按已入账处理
  （`cloud_target_date_absent`，宁漏勿重）；
- `frontend/src/components/CloudForm.tsx`：高级设置新增「缺少目标日期列时仍补齐资料」逐表
  复选框，预览/确认弹窗/结果卡片展示说明；`ReuploadPanel` 去掉测试模式文案。

### 测试与文档

- 新增 `tests/test_wps_missing_date_fill.py`，覆盖补齐语义、默认/关闭配置、Bridge 预览与
  上传说明、日志恢复分类与账本重建；更新桥接 API 面、配置归一化、前端契约、SSS 导入、
  WPS 预览/上传/补传/恢复等回归；移除 `wps_check_copies` 旧测试；
- 更新 `README.md`、`docs/WPS-SYNC-RULES.md`、`docs/BRIDGE-WPS-CONTRACT-R6.md`、
  `design/SSS-云端名单导入.md` 与浏览器交互门禁脚本。

### 验证（本机）

- 后端 `python -m pytest -q`：1740 passed；`ruff check app tests scripts`、
  `compileall -q app tests scripts`、`scripts/check_workspace_hygiene.py --working-tree`
  通过；
- 前端 `pnpm test`（232 passed）、`pnpm lint`、`pnpm check:anchors`（19/19）、
  `pnpm build` 通过；
- 浏览器交互门禁（本机 Playwright 缓存的 headless Chromium）：260 PASS / 0 FAIL。

### 发布

- 版本号 `3.6.32 → 3.6.33`（`app/__init__.py` 与 `android/version.properties` 同步，
  `versionCode 3063300`）；提交 `e9e16e0`（WPS 上传表格对应关系与缺目标日期列补齐资料）、
  `9a96a00`（版本 + CHANGELOG），标签 `v3.6.33` 指向 `9a96a00`；
- `Tests`（main，run 50450379909）、`Android APK`（main，run 50450379922）、
  `Android APK`（tag v3.6.33，run 50450832714）全部 success；Release 发布 job 同为 success；
- Release `v3.6.33` 非草稿、非预发布（创建 2026-12-19T05:41:32Z / 发布 05:56:19Z），产物
  `yikou-light-food-3.6.33-arm64.apk`（19,992,893 字节）与对应 `.apk.sha256`（124 字节）
  均已上传；
- 从 Release 实下载复核：APK **19,992,893 字节**，`sha256` 为
  `508be2c7d3c3d48df8bea1a917497df58847ce535d9ef7e8e6d9baefb21956e6`，与附件 `.apk.sha256`
  及 GitHub 资产 digest 逐字一致。

## 3.6.32

修复 **WPS 云文档「确认上传后界面锁在确认弹窗里」**：手机端点击确认后，弹窗一直停在
「提交中…」，既关不掉也看不到日志，只能干等上传结束。现在与订单处理 / 闪时送一致：
确认后立即关闭确认弹窗并展开运行日志，上传过程与结果实时可见。

### 修复

- `frontend/src/components/CloudForm.tsx`：`wps_upload` 是同步阻塞接口（最长几分钟），
  确认后先关闭确认弹窗并展开日志，再等待上传结果；上传完成后的结果卡片、统计口径、
  「重新预览」等原有语义不变；
- `frontend/src/components/ReuploadPanel.tsx`：「确认补传」同样在确认后立即关闭弹窗并展开
  日志，避免同类锁死；
- `frontend/src/components/TaskPanel.tsx` / `frontend/src/App.tsx`：仅手机布局把日志开合
  状态传入云文档表单（平板/桌面仍是日志常驻分栏）；
- `frontend/scripts/browser-interaction-check.mjs`：新增回归断言——上传请求仍在途时确认
  弹窗已关闭、日志面板已展开并可交互；上传结束后可从日志退回且结果卡片正常可见。
  既有上传流程在断言前等待上传结束并收起日志，避免后续断言撞上在途请求；
- `frontend/README.md`：补充「确认上传 / 确认补传」自动展开日志的触发点说明。

### 验证（本机）

- 前端 `pnpm test`（232 passed）、`pnpm lint`、`pnpm check:anchors`（19/19）、
  `pnpm build` 通过；
- 后端相关回归（架构边界、前端契约、WPS 上传安全）与文档引用门禁通过；
- 浏览器交互门禁（本机 Playwright 缓存的 headless Chromium）全量通过，含新增的
  「确认上传后不再锁在确认弹窗」「日志面板真实可见可交互」「可从日志退回且结果卡片正常可见」
  三条断言。

### 发布

- 版本号 `3.6.31 → 3.6.32`（`app/__init__.py` 与 `android/version.properties` 同步，
  `versionCode 3063200`）；提交 `b2ffc1f`（fix 确认上传后进入日志）、`d0db279`（CLAUDE.md）、
  `cedac6c`（版本 + CHANGELOG），标签 `v3.6.32` 指向 `cedac6c`；
- `Tests`（main，run 50039086160）、`Android APK`（main，run 50039086224）、
  `Android APK`（tag v3.6.32，run 50039117339）全部 success；Release 发布 job 同为 success；
- Release `v3.6.32` 非草稿、非预发布（创建 2026-12-17T11:10:14Z / 发布 11:19:09Z），产物
  `yikou-light-food-3.6.32-arm64.apk`（19,987,121 字节）与对应 `.apk.sha256`（124 字节）
  均已上传；
- 从 Release 实下载复核：APK **19,987,121 字节**，`sha256` 为
  `6a71ed2b4b5aa5aeb21e905cfaecbd2921acc92d65ad7ff9db59bc4a5fb3cbe4`，与附件 `.apk.sha256`
  及 GitHub 资产 digest 逐字一致。

## 3.6.31

两个需求：**地址记忆**（识别不出的地址填一次就记住，同一人 + 相同存柜方式 + 相同地址
下次自动填写、不再弹窗）与 **WPS 上传提速**（一次 proot 进程跑一批 kdocs-cli 命令，
一轮上传的进程启动次数 **119 → 59，约 −50%**）。

### 新增：地址记忆（订单处理）

背景：后台常有客户填的收货地址不在地址规则里，需要人工在「待确认地址」里填一次；
但同一个客户经常重复下单，每次都弹同一个窗、每次都要重填。

- 新增 `app/order/address_memory.py`：按「**人 + 存柜方式 + 原始地址**」记一条记忆，
  身份取 11 位手机号（无手机号退姓名），存柜方式复用东湖「存柜 / 寝室楼下」口径；
  文件落在用户数据目录 `address_memory.json`（原子替换、损坏自动备份 `.bak` 按空表继续、
  上限 500 条按更新时间淘汰最旧、模块级锁防并发写坏）；
- `app/order/runner.py`：待确认地址先过记忆——命中就走与手动填写**完全相同**的落表逻辑
  （`_manual_address_base_sheet` 校验校区、写 `address`/`address_base_sheet`/置信度），
  逐单日志 `W2 命中地址记忆：<原文> → <点位>`；记忆值算不出校区视为未命中并提示重填；
  **只剩真正未命中的才弹窗，全部命中时一次都不弹**；手动填写成功后立即写记忆
  （写失败只告警、不影响写表），结尾汇总 `地址记忆命中 N 单`；
- 新增桥接 `address_memory_list` / `address_memory_delete` / `address_memory_clear`
  （删除/清空受统一操作互斥保护，任务运行中被拒绝并返回可读原因；列表只读、随时可看）；
- 前端「订单处理更多工具 → **地址记忆**」（闪时送页不显示）：查看列表、单条删除、清空全部，
  各自二次确认，手机窄屏适配；删掉记录即恢复弹窗。

### 优化：WPS 上传批量执行（一次进程跑一批命令）

先澄清「以前为什么快」：**接口改版后的那段「快」是假快**（读表坐标字段改名后
「找不到日期列」秒退、一个格子都没写）；3.6.29 修好读表、3.6.30 把调用 77 → 49 次，
真实耗时显出来。慢的根因是 App 里**每次云端往返都要新起一个 proot + kdocs-cli 进程**
（约 1.5~2 秒），与平台延迟无关。

- Android 原生层新增 `WpsRuntime.runBatchJson`：一次 proot 进程内用 `/system/bin/sh`
  顺序执行一批命令；每条输出重定向到独立临时文件（避免大批 JSON 走管道）、把
  `<index>:rc:<code>` 记录进 meta，`rc != 0` 立即终止后续命令。参数仍走 `--file`
  （**token 不出现在命令行/脚本**），失败分类沿用 `classifyCliFailure`；
  - 实现细节：POSIX 的裸 `break` 在循环外不生效（实测会继续跑下一条 = 自动重放），
    脚本用一轮 `for` 循环包裹命令来保证「失败即停」；
  - `/system/bin/sh` 缺失时返回 `SHELL_MISSING`，上层自动退回逐条调用；
- Python 侧新增 `KdocsCli.batch()` 上下文与 `sheets_info_many` / `read_grids_many` /
  `read_cell_formats_many`；`app/wps/android_runtime.py` 新增 `supports_batch()` /
  `BatchCallResult` / `run_cli_batch()`（读回输出文件后清理）；
- 取数与写入按「可合并的相邻只读」分批：`planner.build_plan` 拆成「子表信息 → 整表 →
  参考格式」三批 + 纯计算；`executor` 把写前复核的多处读、排序后的人员行 + 人员明细、
  逐列读格式、回滚前的插入核对合并成批。**依赖边界不合并**（插入失败绝不继续写单元格）；
- 安全语义不变：意图日志、写前只读复核、逐格回读校验、账本锚点、防重复闸门全部保留；
  批量**中途失败绝不自动重放**（`executed` 区分「真执行过」；只有一条都没执行时读操作才
  允许退回逐条重跑）；批量能力不可用（老 APK / Termux / 测试替身）时逐条调用、行为逐字
  不变，建计划也保留原来的按子表并发（探测失败即退回，绝不让并发退化成串行）。

### 可观测性

- 预览：`云端读取/建计划完成：N 张表、云端调用 M 次（进程 P 次）、耗时 X 秒`；
- 上传：`上传完成：云端调用 M 次（进程 P 次，建计划 X 秒）、整轮耗时 Y 秒`；
- 写入：`写入阶段：N 张表 / 云端调用 M 次 / 进程 P 次 / 耗时合计 X 秒`；
- `procs == 0`（测试替身/逐条执行）时保持旧文案逐字不变。

### 验证（本机）

- 后端全量 `python -m pytest -q`：**1754 passed**；仅 1 条本机环境用例被排除
  （`test_w3_cloud_decision_without_cli_is_clearly_reported`：本机存在 `vendor/kdocs-cli`
  使「没有 CLI」的环境前提不成立，3.6.28/29/30 记录过同一条，CI 上正常）；
- 新增/更新用例：地址记忆模块 19 条 + 订单 e2e 4 条 + 桥接 20 条；WPS 批量执行
  9 条（分组与逐条**逐字段等价**、进程数上限、未执行/部分执行语义、无批量能力自动降级）
  + 恢复/并发回归全部通过；`ruff check app tests scripts` 与 `compileall` 通过；
- 前端 `pnpm lint`（0 warning/0 error）、`pnpm test`（232 passed）、`pnpm build` 通过、
  `pnpm check:anchors` 19/19；
- 提速实测（本机夹具，7 张子表、每表 1 个新客户）：建计划进程 **21 → 3**、写入阶段
  **98 → 56**、合计 **119 → 59（−50%）**；平台接口本身的往返延迟消不掉，目标是逼近
  物理下限，不承诺回到「十几秒」。方案与取舍见 `design/WPS-批量执行.md`；
- Android：Gradle 单测在本机被环境卡住（Chaquopy 需宿主 Python 3.13、aapt2 包装器缺失），
  改用 `kotlinc 2.1.20` 独立编译纯函数 + JUnitCore 跑 **14 条**全绿，`WpsRuntime.kt`
  用 android.jar(API35)+androidx 做全量类型检查通过；生成的 sh 脚本另用真实 `/bin/sh`
  跑过「成功后继续」与「失败即停」两种批次，token 不出现在脚本里。

### 发布

- 版本号 `3.6.30 → 3.6.31`（`app/__init__.py` 与 `android/version.properties` 同步，
  `versionCode 3063100`）；提交 `c7deb66`（feat 地址记忆）、`2131c83`（perf 批量执行）、
  `3a9d79c`（版本 + CHANGELOG），加两次上游依赖重新冻结后标签 `v3.6.31` 指向 `3c5eb95`；
- `Tests`（main，run 48694871994）、`Android APK`（main，run 48694872124）、
  `Android APK`（tag v3.6.31，run 48694878099）全部成功；Release 发布 job 同为 success；
- Release `v3.6.31` 非草稿、非预发布（创建 2026-12-11T02:01:40Z / 发布 02:12:35Z），产物
  `yikou-light-food-3.6.31-arm64.apk`（19,985,377 字节）与对应 `.apk.sha256`（124 字节）
  均已上传。

### 发布过程中重新冻结的上游依赖（代码无关，属已知 CI 漂移）

1. **Termux proot**：构建 48692546978 在「Fetch kdocs-cli and Android runtime」404 ——
   Termux 把 `proot_5.1.107.102` 从 pool 移除。按官方 `dists/stable/main/binary-aarch64/Packages`
   升到 **5.1.107.105**，sha256 与官方索引、本机独立下载 deb 后计算的值逐字一致
   （`da329490…`）；成员路径不变。提交 `cd627a0`；
2. **curl.se CA bundle**：构建 48693756326 卡在 CA 校验 —— 上游更新到 Mozilla 2026-12-03 版
   （113 张证书 / 189475 字节），按本机独立下载后的 sha256 重新冻结（`e356a521…`）。提交 `3c5eb95`；
3. 之后一次构建在 `sudo apt-get update` 撞上 GitHub 镜像里 `packages.microsoft.com` 源 403
   （退出码 100），重跑即恢复，未改代码。

### 发布产物实下载复核

- 从 Release 实下载 `yikou-light-food-3.6.31-arm64.apk`：**19,985,377 字节**；`sha256` 为
  `4731d14960925ebe38eb3298676b762bfa353e1fc21346a896d180e9aa5f1e11`，与附件
  `.apk.sha256` 逐字一致；
- 包内 **114 个条目**：`classes.dex`、**14 个 arm64 原生库**（含 `libproot.so` /
  `libproot_loader.so` / `libtalloc.so` / `libandroid-shmem.so` / `libkdocs_cli.so` /
  `libxdgopen_shim.so`）、`assets/chaquopy/app.imy`（773,838 字节）与
  `assets/chaquopy/cacert.pem`（287,634 字节，随新 CA bundle 变化）；
- `AndroidManifest.xml`（二进制 XML 解包）：`versionName=3.6.31`、`versionCode=3063100`、
  `package=com.yikou.lightfood`，与 `version.properties` 一致；
- 签名：`apksigner verify --print-certs` 显示 `CN=Yikou Light Food`，证书 SHA-256
  `e8e2b06daba6a6796cab8b610a18d179d9221225a7a38831a4802739ea72b9c5` 与 `v3.6.30` 完全一致，
  覆盖安装升级无签名冲突。

## 3.6.30

WPS 云同步**上传提速**：一次完整上传的云端往返从**约 77 次降到约 49 次（−36%）**，
并在日志里加上每阶段耗时与调用次数，以后判断“慢”是调用次数还是平台变慢不用再猜。

背景（2026-11-30 真机实测）：平台本身不慢（读整表 0.5~1.6 秒、写 80 格 0.5 秒），
慢在**调用次数** —— App 里每次云端往返都要新起一个 proot + kdocs-cli 进程
（约 1.5~2 秒），77 次 ≈ 2.5~4 分钟。之前觉得快，是因为接口故障期间上传在
“找不到日期列”那步就中止了：只发十几次调用、一个格子都没写。

### 优化（不改变任何安全语义）

- **没有新客户时不再读“带格式整表”**（预览与上传重建各 7 次）：学格式只服务于
  “新增行要照抄底色/字体”，没有新行就没有要涂的格子；有新增客户时行为不变；
- **写前复核合并成一次读取**（每张表 2 → 1 次）：表头格与“这次要改的那几行”放进
  同一个矩形区域；区域过大（>4 万格）时自动退回两次读；
- **回读校验的值与公式一次读回**（每张表 2 → 1 次）：接口同一份响应里本来就带
  `cellText` 与 `fmlaText`，新增 `KdocsCli.read_grid_with_formulas()`；没有该接口的
  测试替身自动退回两次读；
- **复用计划里的 worksheet id**（每张表 1 次）：`SheetPlan.worksheet_id` 由建计划时
  回填，写入阶段不再重复“读工作表信息”；老计划/手工构造的计划仍按原逻辑现查；
- 逐表实测：写入阶段每张表 5 → 3 次调用；整轮上传 77 → 49 次。

### 可观测性

- `KdocsCli` 新增调用计数 `call_count`（含重试 attempt；`cli_call_count()` 容错读取）；
- 预览日志：`云端读取/建计划完成：N 张表、云端调用 M 次、耗时 X.X 秒`；
- 上传日志：`写入阶段：N 张表 / 云端调用 M 次 / 耗时合计 X 秒`，
  以及 `上传完成：云端调用 M 次（建计划 X 秒）、整轮耗时 Y 秒`。

### 验证（本机）

- 真实云端（东湖午餐9月.xlsx）实测：建计划 **14 次调用 / 6.9 秒**（优化前 21 次 /
  8.6 秒）；单表 `apply_plan` **3 次调用**（优化前 5 次），结果 `ok`、14 条变更；
- 新增 7 条测试：无新客户不读格式 / 有新客户才读 / 复用 worksheet id 不再查 /
  写前复核单次读 / 值+公式合并读 / 调用计数容错 / 真实 CLI 计数递增；
- `pytest tests/test_wps_cloud.py` 137 passed；WPS 相关 9 个测试文件 288 passed；
- 全量 `pytest -q`：**1695 passed / 1 failed**。唯一失败是
  `test_w3_cloud_decision_without_cli_is_clearly_reported`：本机存在 `vendor/kdocs-cli`
  导致「无 CLI」用例失败，属已知本机环境问题（3.6.28/3.6.29 记录过同一条）；
  并发计划的 4 条用例把「每表 3 次调用」的点数更新为新的 2 次；
- `ruff check app tests scripts` 通过。

### 发布

- 版本号 `3.6.29 → 3.6.30`（`app/__init__.py` 与 `android/version.properties` 同步，
  `versionCode 3063000`）；提交 `5ad0d43`（perf(wps) 上传提速）、`0e24795`
  （版本 + CHANGELOG）；标签 `v3.6.30` 指向 `0e24795`；
- `Tests`（main，run 46446872144）、`Android APK`（main，run 46446872150）、
  `Android APK`（tag v3.6.30，run 46446923437）全部成功；发布 Release 的 job 同为 success；
- Release `v3.6.30` 非草稿、非预发布（创建 2026-11-30T15:03:16Z / 发布 15:17:17Z），产物
  `yikou-light-food-3.6.30-arm64.apk`（19,934,169 字节）与对应 `.apk.sha256`（124 字节）
  均已上传；应用内更新检查（`/releases/latest`）已显示 `v3.6.30`。

### 发布产物实下载复核

- 从 Release 实下载 `yikou-light-food-3.6.30-arm64.apk`：**19,934,169 字节**；`sha256` 为
  `9d940bb876aa6f139b289220396d6f0a9b70aa7f4aa3e77fac4309216cce7de6`，与附件
  `.apk.sha256` 逐字一致；
- 包内 **114 个条目**：`classes.dex`、**14 个 arm64 原生库**、`assets/chaquopy/`
  （`app.imy` 742,069 字节）与 `assets/chaquopy/cacert.pem`、`assets/runtime/cacert.pem`
  齐全；
- `AndroidManifest.xml`：`versionName=3.6.30`、`versionCode=3063000`、
  `package=com.yikou.lightfood`；
- 签名：release keystore 由 `YIKOU_KEYSTORE_BASE64` 还原（构建日志确认）；签名证书
  SHA-256 `e8e2b06daba6a6796cab8b610a18d179d9221225a7a38831a4802739ea72b9c5` 与
  `v3.6.29` 完全一致，覆盖安装升级无签名冲突。

## 3.6.29

修两个问题：**WPS 云同步读不到云端表格内容**（日期列、姓名、电话全读不到，预览只报
「云端表里没有 X.Y 这一列」），以及**「订单处理」的周表数据一周周堆积**。

### 修复

**1. 读表兼容 WPS 新接口的单元格字段（`app/wps/cli.py`）**

WPS 平台接口升级后，`sheet get-range-data` 返回的每个格子只带 `rowFrom`/`colFrom`
（不再有旧版 `originRow`/`originCol`，也不再带 `originalCellValue`）。旧解析只认旧字段、
缺省按 0 处理，等于把整张表所有格子都定位到 `(0,0)`：表头行读成空 → 找不到目标日期列
→ 预览对每张表都报「云端表里没有 X.Y 这一列」，后面的姓名/电话/类型校验也根本不会跑。
云同步预览/上传、上传后核对并补传、闪时送云端名单读取全部受影响。

- 新增 `KdocsCli._cell_origin()`：优先 `originRow/originCol`，缺失时用 `rowFrom/colFrom`，
  两者都没有才退回 0（老响应/异常数据行为不变）；
- `read_grid()`（含 `with_format=True`）与 `read_formulas()` 统一改走它：读表、回读校验、
  公式核对一次性恢复；
- 兼容新旧两种响应，升级前后都能用。

**2. 周表写前先清空（`app/order/excel_io.py`、`app/order/runner.py`）**

「订单处理」写「周一~周日」周表时是从第 3 行起**追加**的，同一张周表每次轮到都往上堆
（实测周一 411 行、周二 504 行、周三 524 行……）。

- 新增 `clear_weekday_sheet()`：每次写表前清空**本次要写的那一张**周表（次日周几，周日跑
  就是「周一」表）第 3 行起的旧数据；第 1 行三区块标题、第 2 行表头保留；其它周表不动
  （各自被写到的那一轮再清，一周内全部换成新数据）；
- 与校区子表清空同一套纪律：删除整行（否则 `max_row` 不收缩、下次仍从旧尾部续写）、
  数据区有合并单元格时退化为逐格置空、清空失败整轮中止且不保存；
- 历史补单模式行为不变（只追加历史日期表，不清周表）。

### 验证（本机）

- 用官方 `kdocs-cli 2.5.29` 实读云端「东湖午餐9月.xlsx」5450 个格子回放：修复前表头
  **0 格**、找不到 `11.30`；修复后表头 84 格、命中第 75 列 `11.30周一`，人员索引 144 行；
- 真实 CLI 端到端跑 `build_plan`：`target_col=75`、`target_header=11.30周一`，7 条变更，
  无阻断、无警告（只有「同一人两行=两餐」的正常提示）；
- 周表清理用真实《排单.xlsx》副本模拟：周二 `504 行 → 2 行`，其它周表行数不变，
  重新打开可读、`max_row=2`、无残留；
- 新增测试：`tests/test_wps_cloud.py` 4 条（新字段下坐标/格式/公式/目标日期列命中，旧字段
  用例保留）、`tests/test_processing.py` 3 条（只清目标周表、空表/缺表 no-op、`run_job`
  端到端清空后只剩本轮行）；
- `pytest tests/test_wps_cloud.py` 130 passed、`tests/test_processing.py` 49 passed、
  订单相关 3 个文件 100 passed；`ruff check app tests scripts` 通过；
- 本机全量 `pytest -q`：**1688 passed / 1 failed**。唯一失败是
  `test_w3_cloud_decision_without_cli_is_clearly_reported`：本机存在 `vendor/kdocs-cli`
  导致「无 CLI」用例失败，属已知本机环境问题（3.6.28 记录过同一条），不是代码回归。

### 发布

- 版本号 `3.6.28 → 3.6.29`（`app/__init__.py` 与 `android/version.properties` 同步，
  `versionCode 3062900`）；提交 `d2a8019`（fix(wps) 读表字段兼容）、`cd03ff5`
  （fix(orders) 周表写前清空）、`e28ae53`（版本 + CHANGELOG）；标签 `v3.6.29` 指向 `e28ae53`；
- `Tests`（main，run 46285362923）、`Android APK`（main，run 46285362871）、
  `Android APK`（tag v3.6.29，run 46285405719）全部成功；发布 Release 的 job 同为 success；
- Release `v3.6.29` 非草稿、非预发布（创建 2026-11-29T16:40:25Z / 发布 16:50:11Z），产物
  `yikou-light-food-3.6.29-arm64.apk`（19,931,317 字节）与对应 `.apk.sha256`（124 字节）
  均已上传；
- 应用内更新检查（GitHub `/releases/latest`）已能看到 `v3.6.29` 与上述两个附件。

### 发布产物实下载复核

- 从 Release 直接下载 `yikou-light-food-3.6.29-arm64.apk`：**19,931,317 字节**，与附件
  登记大小一致；`sha256` 为
  `fec3f3ad22883c100d8119d9d96132472038aa2537c7840d3b0f0d9e5cd8a581`，与附件
  `.apk.sha256` 逐字一致 —— 应用内更新校验拿到的就是这份值；
- 包内 **114 个条目**：`classes.dex`、**14 个 arm64 原生库**、`assets/chaquopy/`（含
  `app.imy` 739,373 字节与 `cacert.pem`）、`assets/runtime/cacert.pem` 齐全；
- `AndroidManifest.xml`：`versionName=3.6.29`、`versionCode=3062900`、
  `package=com.yikou.lightfood`、minSdk 26 / targetSdk 35（与 `version.properties` 一致）；
- 签名：release keystore 由 `YIKOU_KEYSTORE_BASE64` 还原（构建日志确认）；签名证书 SHA-256
  `e8e2b06daba6a6796cab8b610a18d179d9221225a7a38831a4802739ea72b9c5` 与 `v3.6.28` 完全一致，
  覆盖安装升级无签名冲突。

## 3.6.28

新增「核对并补传」：WPS 上传结束后可以选表再传 —— 先**只读核对**最近一次上传在云端
缺哪些订单（缺整行 / 缺日期格 / 总餐次不足 / 半成品行），确认后**只补缺失的格子**。
解决「上传成功但云端看不到、程序又无法再传」的问题，同时避免整表强制重传把已入账的
餐重复加一遍。

### 功能

- 新增后端接口 `wps_reupload_check(sheets?)`（只读核对 + 一次性 10 分钟令牌）与
  `wps_reupload_upload(check_id)`（重新核对后只补缺失部分）；真正写入仍走
  `executor.apply_plan`，意图日志、写前只读复核、逐格回读校验、账本锚点、
  排序/插行/格式全部沿用；
- 期望值来自意图日志（热日志 + `.archive`）里该表**最近一次上传**的 `intents`
  （订单号 / 写前与期望总餐次 / 日期格期望 / 本地餐次），**不重新读本地排班表**：
  本地表后来被「订单处理」重写也能补那一批；
- 逐单结论：已在云端 / 缺整行 / 缺日期格 / 总餐次不足 / 缺行内字段 / 无法判定；
  已完整的行、无法判定的订单、协作者写进日期格的非 1 值一律不动；需要新增行并重排
  整表而同一张表里有无法判定订单时整表停止补传（宁漏勿重）；
- 核对令牌绑定目标表配置、目标日期、云端现状指纹、计划指纹、日志记录身份；
  核对到写入之间任何变化都零写入并要求重新核对；与普通上传共用互斥锁；
  测试/正式目标变化、未结案记录直接拒绝；只支持已结案的最近一次上传；
- **账本只记「逐表回读校验通过」的表**：failed / uncertain / blocked 等没写成功或
  结果未知的表一律不补记锚点（与普通上传口径一致），避免「没写进去的餐」被记成
  已同步、下次普通预览直接 no-op；
- 前端新增常驻「核对并补传」面板（「云文档同步」页签 + 上传结果下方）：勾选子表、
  逐单查看「缺什么」、确认弹窗、逐表补传结果；失败/不确定不冒充完成；
- 同步更新 `docs/WPS-SYNC-RULES.md` 第 9 节、`docs/BRIDGE-WPS-CONTRACT-R6.md` 第 13 节
  与 README 要点。

### 验证（本机）

- 新增后端测试 `tests/test_wps_reupload.py`（核对判定矩阵、半成品行缺类型/餐种/公式、
  补传计划只补缺失、账本锚点不翻倍、二次补传幂等、归档记录、只读零写入）与
  `tests/test_bridge_wps_reupload.py`（Bridge 端到端、令牌一次性/失效、核对后云端
  变化零写入、未结案/目标变化/互斥拒绝、选表补传、写失败不动账本、前端契约），
  共 **39 条**；
- 前端新增 `src/lib/reupload.test.ts` **8 条**单测（216 → 224 条）；`pnpm lint`、
  `pnpm build` 通过，`pnpm check:anchors` 19/19；
- `python -m ruff check app tests scripts` 与 `python -m compileall -q app tests scripts`
  通过；
- 本机全量 `python -m pytest -q`（改动冻结后复跑）：**1678 passed / 4 failed（22:44）**；
  4 项均为**本机环境问题**，与本次改动无关：root 下 `chmod 000` 不可读用例 ×2（root
  仍可读）、独立验收 mutation 用例超时 ×1（真机跑 21 场景 180s 超时）、
  `vendor/kdocs-cli` 旧产物导致「无 CLI」用例 ×1（该二进制是 .gitignore 的本地产物）；
  新增/受影响用例 39 条单独复跑全绿；CI 上 Python 3.11 / 3.13 全量测试均通过。

### 发布与验证

- 版本号 `3.6.27 → 3.6.28`（`app/__init__.py` 与 `android/version.properties` 同步，
  `versionCode 3062800`）；提交 `49031d3`（功能）、`a70746b`（版本）、`589d278`（修复：
  写失败不动账本 + 半成品行判定，发布前审查发现的 2 个问题）；标签 `v3.6.28` 指向 `589d278`；
- `Android APK`（tag v3.6.28，run 42971604179）、`Android APK`（main，run 42971598987）、
  `Tests`（main，run 42971598994）全部成功（变异门禁按设计只在 PR 与手动触发时跑，本次 skip）；
- Release `v3.6.28` 非草稿、非预发布（2026-11-11T06:19:03Z 创建 / 06:27:54Z 发布），产物
  `yikou-light-food-3.6.28-arm64.apk`（19,931,477 字节）与对应 `.apk.sha256`（124 字节）
  均已上传；
- 应用内更新检查（GitHub `/releases/latest`）已能看到 v3.6.28 与上述两个附件。

### 发布产物实下载复核

- 从 Release 直接下载 `yikou-light-food-3.6.28-arm64.apk`：19,931,477 字节，与附件登记的
  大小一致；`sha256sum` 为
  `e1bc87e16203afb1f7853e2f63d03c08a17ffad99c99576cb110086938e8a99a`，与附件
  `.apk.sha256` 逐字一致 —— 应用内更新校验拿到的就是这份值；
- 包内 114 个条目，抽查 `classes.dex`、`lib/arm64-v8a/`（`libproot.so`、`libkdocs_cli.so` 等
  14 个）与 `assets/runtime/cacert.pem` 均在，不是截断或空壳包；`AndroidManifest.xml`
  里 `versionName=3.6.28`（CI 的 Collect artifact 步骤也会校验 tag 与
  `version.properties` 一致）；
- APK v2 签名证书与 v3.6.27 完全一致（SHA-256 指纹
  `E8:E2:B0:6D:AB:A6:A6:79:6C:AB:8B:61:0A:18:D1:79:D9:22:12:25:A7:A3:88:31:A4:80:27:39:EA:72:B9:C5`，
  `CN=Yikou Light Food` 的 release 密钥），应用内「下载并安装」可覆盖安装。

## 3.6.27

两处校区地址口径更新：杭电信工取餐点扩到三个（北门 / 东门 / 西区），东湖按商品规格（小字）
先分「存柜 / 寝室楼下」再到地址里找具体点位。两处都只改地址列与地址排序，不动云同步逻辑
与账本。

### 杭电信工：三个取餐点（后台 2026-11 地址规则调整）

- 商品规格（小字）固定为 `杭电信工（北门）` / `杭电信工（东门）` / `杭电信工（西区）`：
  表格地址列统一填「北门 / 东门 / 西区」；历史旧文案 `杭电信工（北门外卖架）` /
  `杭电信工（东1门）` 仍能识别，旧「东1门 / 东一门」并入「东门」；
- 地址顺序（本地表排序 + 云端「地址排序」默认）改为 **北门 → 东门 → 西区**；
  `DEFAULTS_REVISION 4 → 5`：老配置里仍是旧默认 `[北门, 东1门]` 的自动迁移，
  用户改过的顺序原样保留；
- 云端地址组别名：旧「东1门 / 东一门」排序时并入「东门」组；
- 实测依据：2026-11-08 四张杭电单（W7 / W11 / W16 / W20）小字分别为东门 / 西区 / 北门 /
  西区；小字与地址原文冲突时按小字落表（如 W20 地址写「东二门」仍填西区）。

### 东湖：先看小字，再找点位（店主 2026-11 新口径）

- 小字含「存柜 / 寄存」= 存柜单：地址只写门名 → `大西` / `小`；同时写了寝室楼和门名 →
  **按寝室楼记录**（不需要写门名）；只写寝室楼（没写门名）或两个门名都出现 → 交人工填写；
- 小字含「寝室楼下 / 送到楼下 / 送慢至楼下」= 寝室楼下单：地址里找寝室楼/命名取餐点；
  找不到 → 交人工填写；
- 小字认不出/为空、或地址命中别名表 → 沿用原地址规则（旧行为不变）；
- 待确认单沿用现有「地址待确认」弹窗：以原始地址追加到表尾、不丢单，填过的写法可继续
  走 `address_aliases.json` 别名；
- 实测回放：11-02~11-08 共 102 张东湖单 → 96 张自动识别 / 6 张待确认（含个例 A4204、
  教五、学院楼，按店主指示暂不处理）；衣锦 48、医学院 36、杭电 14 全部 high。

### 验证（本机）

- 后端全量 `python -m pytest -q`：**1638 passed / 5 failed**；5 个失败均为本机环境问题
  （root 下 `chmod 000` 不可读用例 ×2、独立验收 mutation ×2、vendor/kdocs-cli 旧产物 ×1），
  在干净 HEAD 副本上同样复现，与本次改动无关；
- `python -m ruff check app tests scripts` 与 `python -m compileall -q app tests scripts` 通过；
- 线上订单回放（管理后台只读，11-02~11-08 共 200 单）：杭电四单 北门 / 东门 / 西区，
  其余校区与改前一致。

### 发布与验证

- 提交 `f781718`（功能）、`ac4c58c`（版本）；标签 `v3.6.27` 指向 `ac4c58c`；
- `Android APK`（tag v3.6.27，run 42554335407）、`Android APK`（main，run 42554317729）、
  `Tests`（main，run 42554317733）全部成功（变异门禁按设计只在 PR 与手动触发时跑，本次 skip）；
- Release `v3.6.27` 非草稿、非预发布（2026-11-09T03:03:57Z 创建），产物
  `yikou-light-food-3.6.27-arm64.apk`（19,881,389 字节）与对应 `.apk.sha256`（124 字节）
  均已上传；
- 应用内更新检查（GitHub `/releases/latest`）已能看到 v3.6.27 与上述两个附件。

### 发布产物实下载复核

- 从 Release 直接下载 `yikou-light-food-3.6.27-arm64.apk`：19,881,389 字节，与附件登记的
  大小一致；`sha256sum` 为
  `fd4fc3d36a4d586c6202e55bd418db2edee46a6bd065c1e43de48b6aa45c0b21`，与附件
  `.apk.sha256` 逐字一致 —— 应用内更新校验拿到的就是这份值；
- 包内 114 个条目，抽查 `classes.dex`、`lib/arm64-v8a/`（`libproot.so`、`libkdocs_cli.so` 等
  14 个）与 `assets/runtime/cacert.pem` 均在，不是截断或空壳包。

## 3.6.26

一次 WPS 云同步的「减法」版本：删除上传失败后的整套恢复/退场/账本重建抢救界面，失败只留一条
警告；只读预览可以反复「重新预览」。安全机制全部保留在后端。

### 云文档同步：失败只给警告（删除兜底 UI）

- 前端删除：恢复卡片（待核对批次/恢复处置…）、旧任务恢复/退场 4 选 1 + 人工核对说明 +
  逐字确认 + 表结构勾选弹窗、账本重建/抢救卡片与两个逐字确认弹窗；`frontend/src/lib/` 的
  `recoveryResolve.ts`、`ledgerRepair.ts` 及单测一并删除；`CloudForm` 不再调用
  `wps_recovery_status` / `wps_recovery_resolve` / `wps_ledger_rebuild` / `wps_ledger_salvage`，
  `bridge.ts` 的对应方法与类型同步删除（后端接口保留，见下）。
- 上传失败/结果不确定时只保留一条警告：说明可能已写入、先去 WPS 云端核对；再次上传前
  服务端会先只读核对上次记录，证明不了「上次未写入」就不会写。结果卡动作统一为「重新预览」。
- `operationStatus` 的 uncertain/blocked 文案按 mode 分流：`wps_upload` 不再套用闪时送的
  「可再运行一次补单」「按日志处理后重跑」口径。
- 修正「启用云文档同步」开关关→开后界面仍以为旧预览有效的窄窗口：开关变化即清空本地预览句柄。
- 后端**保留**：防重复闸门、意图日志、账本备份/留档、上传前自动只读恢复，以及
  `wps_recovery_*` / `wps_ledger_*` 接口（只作 API/人工兜底，界面不再出现），不做自动解除阻断。

### 云文档同步：只读预览可重复生成

- 预览成功后底栏新增「重新预览」副按钮（主按钮仍是「确认上传」）；点击只调只读 `wps_preview`，
  不触发上传；每次预览由服务端签发新令牌，旧令牌按 TTL 自然过期，不放开任何写入。
- `onPreview` 加单飞闸门；重新预览失败不再清掉手上仍有效的旧预览（成功后整份替换）。
- 新增后端回归：连续两次 `wps_preview` 均成功、`preview_id` 不同、旧令牌不主动作废、
  不写账本/云端、不遗留操作占位。

### 界面门禁

- `browser-interaction-check.mjs`：整段删除恢复/退场/账本兜底场景；场景 5 重写为「只读刷新安全」
  （不上传、恢复类接口 0 次、页面不再出现已删 UI）；新增「预览可重复」6 条与「失败后只有警告」
  6 条；FE-1 uncertain 断言改为 WPS 口径。`mutation-check.mjs` 只同步被删断言的引用。

### 验证（本机）

- 后端：按相关分组跑 `tests/test_doc_references.py`、`test_release_check.py`、
  `test_frontend_contract.py`、`test_android_project.py`、`test_architecture_boundaries.py`、
  全部 `test_bridge_wps_*` / `test_wps_*`：**466 passed**；`ruff check app tests scripts` 通过；
  `python -m compileall -q app` 通过。
- 前端：`pnpm build`（tsc -b + vite）、`pnpm lint`（0 警告）、`pnpm test`（**216 passed**）、
  `pnpm check:anchors`（**19/19**）通过；两个门禁脚本 `node --check` 通过。
- 本机没有 Chrome：浏览器交互检查与变异门禁未在本机执行，需在 CI/真机补跑；后端全量套件
  因设备内存限制按相关分组执行（完整全量同样留给 CI）。

同步面：`README.md`、`frontend/README.md`、`docs/WPS-SYNC-RULES.md` §2/§6、
`docs/BRIDGE-WPS-CONTRACT-R6.md` §6/§7/§12/§13、`design/WPS-账本丢失与损坏的兜底.md`。

## 3.6.25

云同步底色的两处调整（用户 2026-10-19 要求）：豪华餐的金黄止于「剩余餐」列，「备注」不再
涂金；插入新行时「备注」右侧第 1 列（协作者做标记用的那一列）继承来的着色会被显式清掉。

### 豪华餐金黄止于「剩余餐」（`app/wps/executor.py`）

- `build_format_ops()` 新增 `lux_to` 参数：金黄区间右端取「剩余餐」列，它右边的「备注」按
  模板底色照抄（此前按 2026-09-12 的口径整段金黄到「备注」）；
- 表里没有「剩余餐」列时退回原来的整段行为，其它列不受影响。

### 清掉备注右侧标记列的底色（`app/wps/executor.py`）

- 新客户插到第 3 行与第 4 行之间时会继承上一行的格式，连「备注」右侧第 1 列（协作者做
  标记用的那一列）的着色也一并继承；现在对**本次新插入的行**额外清掉那一列的底色（新增
  `clear_cols` 参数），历史行不动；
- 清色用新常量 `FILL_NONE = 0x00FFFFFF`（`app/wps/common.py`）：底色在接口里是 ARGB 整数，
  alpha=0 即「没有底色」；平台若忽略 alpha，最坏结果是那一格变白（与整行一致），不会报错。

### 测试与仿真

- `tests/test_wps_cloud.py`：豪华餐区间断言改为「名字~剩余餐」，新增「备注右侧第 1 列在新行
  上被清色、且只覆盖新行」用例；
- `tools/simulate_wps_fixture.py`：离线夹具验收同步新规则，新增「标记列底色必须清干净」检查，
  逐格比对通过；
- 反证：把执行器还原成改动前，上述两条用例如期失败；
- 验证：后端全量 1619 passed；ruff / compileall 全绿；前端 `pnpm build`（tsc -b）/ lint /
  254 条用例 / 变异锚点 19/19 通过；浏览器交互检查 287 PASS / 0 FAIL、页面意外报错 0 条。

### 发布补记：Termux 轮转 proot 包 + 下载重试（2026-10-19）

- v3.6.25 首次出包（tag build 39191763375、main build 39191762017）都在「Fetch kdocs-cli
  and Android runtime」这一步 404：Termux 轮转包版本时把 `proot 5.1.107.96` 从 pool 移除。
  按官方 `dists/stable/main/binary-aarch64/Packages` 重新冻结为 **5.1.107.97**：新 sha256
  与官方索引、以及「本机独立下载 deb 后计算的值」逐字一致；该 deb 内成员名带 `./` 前缀，
  `_extract_member` 本就两种写法都接受，成员映射无需改。另两个包（libtalloc 2.5.0、
  libandroid-shmem 0.7）与 curl.se 的 CA bundle（`a41b5d35…0505`，188900 字节）复核未变。
- 顺带给 `_download` 补上有限重试（3 次，退避 2/4 秒）：实测 `packages.termux.dev` 会偶发
  `SSL: UNEXPECTED_EOF_WHILE_READING`（本机取三个包时命中两次）；404 仍立刻带「更新
  PACKAGES」的指引退出，不重试。
- 验证：`tests/test_fetch_android_runtime.py` 全绿（含新增的「瞬断要重试、404 不重试」用例）；
  ruff / compileall 全绿；后端全量 1620 passed。

同步面：`docs/WPS-SYNC-RULES.md` §1.5、`design/WPS-CLOUD-SYNC-PLAN.md`（2026-10-19 节）。

### 发布与验证

- 提交 `d89ef6a`（功能）、`bfd7b3f`（版本）、`a5e5cd8`（proot 轮转修复）；标签 `v3.6.25`
  已前移到 `a5e5cd8`；
- 首次出包（tag build 39191763375、main build 39191762017）因 Termux 轮转掉 proot
  `5.1.107.96` 在取包步骤 404；修 pin 后重建全部成功：`Android APK`（tag v3.6.25，
  run 39194407593）、`Android APK`（main，run 39194404657）、`Tests`（main，
  run 39194404575：python 3.11 / 3.13、前端、卫生四个作业全绿；变异门禁按设计只在
  PR 与手动触发时跑，本次为 skip）；
- Release `v3.6.25` 非草稿、非预发布（2026-10-19T03:16:44Z 创建），产物
  `yikou-light-food-3.6.25-arm64.apk`（19,860,773 字节）与对应 `.apk.sha256`（124 字节）
  均已上传；
- 应用内更新检查（GitHub `/releases/latest`）已能看到 v3.6.25 与上述两个附件，文件名符合
  更新器的 APK / sha256 选取规则；
- 提交前的本地验证：后端全量 1620 passed；ruff / compileall 全绿；前端 `pnpm build`
  （tsc -b）/ lint / 254 条用例 / 变异锚点 19/19 通过；浏览器交互检查 287 PASS / 0 FAIL。

### 发布产物实下载复核

- 从 Release 直接下载 `yikou-light-food-3.6.25-arm64.apk`：19,860,773 字节，与附件登记的
  大小一致；
- `sha256sum` 为 `f3054744a92ae9062446f298bc19f4281c37230f6aac0fe0b5921db6fe03422b`，
  与附件 `.apk.sha256` 逐字一致 —— 应用内更新的校验路径拿到的就是这份值；
- `file` 识别为 Android package（含 gradle app-metadata.properties）；包内 114 个条目，
  抽查到 `classes.dex`、`lib/arm64-v8a/`（`libproot.so`、`libproot_loader.so`、
  `libkdocs_cli.so`、`libtalloc.so`、`libandroid-shmem.so`）与 `assets/runtime/cacert.pem`，
  不是截断或空壳包。

## 3.6.24

账本兜底（第 14 项）。账本是云同步**唯一**的幂等锚点，而它此前没有备份、没有重建入口，
损坏时连「恢复/退场」入口都打不开（`design/WPS-账本丢失与损坏的兜底.md` 记录的就是这个
缺口）。本次把缺口补齐：写盘前留档、损坏时留证据、真丢了能**证明**、并给出两条只写本地
账本的人工出路。

### 账本备份与留档（`app/wps/atomicio.py`、`app/wps/ledger.py`）

- 每次落盘前留 `.bak` 三代 + 每日快照（保留 7 天），仿 `config.json` 的既有先例；
- 损坏 / 不可读 / 结构非法时先把原件留成 `<账本>.corrupt-<内容摘要>`，不再被下一次成功
  写入顶掉；同内容按摘要去重；
- 留档一律「尽力而为」：备份失败绝不影响账本写入本身。

### 「缺失 / 丢过 / 损坏」分开，可证明的丢失拦在写入之前

- 用同目录痕迹（journal / archive / lock）区分「全新安装」与「以前同步过」：预览给出不同
  措辞的提醒但不阻断 —— 第一次上传失败也会留下 journal，痕迹不等于丢过；
- journal 里 `verified` 记录的锚点在账本里查不到 → **可证明**的丢失，预览与上传以
  `local_ledger_lost` 失败关闭，一个格子都不写。判据是「覆盖」而非「相等」：账本里的值
  更大是正常的（后来又加过餐）。

### 账本锚点重建（`app/wps/rebuild.py` + Bridge `wps_ledger_rebuild`）

- 两段式：不带 `confirm` 只返回**只读**提案（逐行判定），带 `confirm="rebuild"` 才写本地
  账本；提案指纹不一致拒绝写入；
- 判定方向永远**宁漏勿重**：云端没有这个人 → 留空（否则新客户永远建不出来）、目标日期格
  已有值 → 记已入账、格子空 → 留空；整表被拒绝写入的表不猜；
- 复用执行器同一套 `_ledger_entries` 记账，锚点口径与真实上传完全一致；写前留档原件，
  写完重新读盘证明（`verify_rebuild`）。

### 账本抢救（`salvage_payload` / `salvage_ledger` + Bridge `wps_ledger_salvage`）

- 结构受损但仍能解析时**逐层丢弃**：整天 / 整表 / 单条坏了只丢那一层，好的原样留下；
- 判据与严格校验**同源**（`_entry_problem`），写前自查，救完读不回来就一个字节都不写；
- 清单写明丢的是**谁**（姓名 / 电话 / 哪一天 / 哪张表 / 为什么），最多列 64 条、总数照实报；
- 纯本地修复：不读云端、不写云端，也不看 `wps_enabled`（关着也能修）；与 `apply_plan`
  共用 `<账本>.oplock` —— 上传正在写账本时明确拒绝，绝不覆盖刚写下的锚点。

### 账本损坏时恢复入口仍然可用（`app/wps/recovery.py`、`app/api/bridge.py`）

- `_wps_recovery_snapshot()` 改为按路径直接读意图日志，恢复面板照常显示待处置任务；
- `retire_guarded` / `keep` 不需要账本，账本不可用时仍可执行；`cloud_verified` /
  `cloud_untouched` 明确要求先修账本（它们的结论必须并进账本）；
- 恢复 / 预览 / 状态三个入口统一带出 `ledger_state` 与 `ledger_lost`。

### 界面与验证

- 云文档页新增「账本兜底」卡片（只在账本确实有问题时出现，全新安装不打扰）与两个逐字
  确认弹窗（`rebuild` / `salvage`）；失败一律保留阻断，绝不承诺「已写云端」；
- 文案改指向真实入口：损坏时不再只说「先修复本地日志/账本」（那指的是一个打不开的入口）；
- 新增用例：后端 87 条、Node 17 条、浏览器场景 15 项断言；
- 验证：后端全量 1618 passed；ruff 全绿；前端 tsc -b / lint / 变异锚点 19/19 / 构建通过；
  浏览器交互检查 287 PASS / 0 FAIL、页面意外报错 0 条。

同步面：`docs/BRIDGE-WPS-CONTRACT-R6.md` §12/§13、`docs/WPS-SYNC-RULES.md` §2/§6、
`README.md`、`docs/ARCHITECTURE.md`、`design/WPS-账本丢失与损坏的兜底.md`（第 7.1 节：
已实现，且**永远不做自动抢救**）。

### 发布与验证

- 提交 `c30caaa`（功能）+ `205cee7`（版本），标签 `v3.6.24`；
- CI 三条工作流全部 success：`Android APK`（tag v3.6.24，出包并发布 Release）、
  `Android APK`（main 分支出包）、`Tests`（main，Python 3.11 / 3.13 矩阵）；
- Release `v3.6.24` 非草稿、非预发布；产物 `yikou-light-food-3.6.24-arm64.apk`
  （19,859,401 字节）与对应 `.apk.sha256`（124 字节）都已上传；
- 应用内更新检查（GitHub `/releases/latest`）已能看到 v3.6.24 与上述两个附件，
  文件名符合更新器的 APK / sha256 选取规则；
- 提交前的本地验证：后端全量 1618 passed、ruff 全绿；前端 `tsc -b` / lint / 变异锚点
  19/19 / 构建通过；浏览器交互检查 287 PASS / 0 FAIL、页面意外报错 0 条。

### 发布产物实下载复核

- 从 Release 直接下载 `yikou-light-food-3.6.24-arm64.apk`：19,859,401 字节，与附件
  登记的大小一致；
- `sha256sum` 为 `07aed038392c2b5dfff64e6840a3df729b976cfed5ee15a8d221b7e3d785d952`，
  与附件 `.apk.sha256` 逐字一致 —— 应用内更新的校验路径拿到的就是这份值；
- `file` 识别为 Android package；包内抽查到 `classes.dex`、`lib/arm64-v8a/`（含随包
  分发的 `libkdocs_cli.so`）与 Chaquopy 运行时，不是截断或空壳包。

## 3.6.23

一次「与桌面端核心修复对齐」的版本：把平行维护的桌面端在 2026-10-12/13（v3.6.6–v3.6.10）
落地的核心业务修复与需求移植进本项目 —— WPS 云同步实现「值原样上传 + 表间独立上传」需求、
核心业务缺陷 D01–D11 修复、闪时送地址门牌数字边界修复与接口模式平台驳回自动重试。
桌面端的浏览器（Playwright）模式相关改动不适用，本项目没有该链路。

### WPS 值原样上传（写进去、读回来、显示出来是同一个值）

- 读单元格优先取 `originalCellValue`（`app/wps/cli.py` `_cell_text`）：显示成科学计数
  `1.59679E+11` 也不丢值，`cellText` 只作老响应兜底 —— 2026-10-12 医学院中餐
  「排序后定位不到这些人：mer」事故的同款回归已锁定；
- 新客户电话列按文本写（`text_cell_formula`，纯数字前置单引号）：12 位号码的显示与
  回读都是客户填的原样；带空格 / 连字符 / `+86` / 前导 0 一律原样保留；
- 人键只丢符号留数字，明确不做位数校验、不截断、不清洗（与需求稿 §3.5 一致）。

### WPS 表间独立上传（一张表失败不牵连别的表）

- 防重复闸门改为按「目标日期 + 云表」设限（`journal.blocking_operations`）：某张表留有
  未核清的写入记录时只堵这一张，其它表（含其它日期批次）照常上传；
- 删除「前一张表结果不确定 → 后续表 blocked」（`stop_after_uncertain`）；
- 执行中未预期异常由 `_abort_sheet` 兜底：只把该表记成「结果未知」，后续表继续真实写入；
- 恢复流程自动核清历史操作时，保持原「本次未写入，请重新预览」口径不变。

### 核心业务缺陷 D01–D11（对齐桌面端 `核心业务缺陷修复记录-2026-10-13`）

- **D01** 排序后身份：计划时记云端地址原文（`Change.address_in_sheet`），排序后逐行核对，
  不符即整表停写并提示重传；
- **D02/D03/D04** 账本：槽位新增订单号 `orders` 与物理位置 `positions`，补单行序变化按
  订单身份配对；`max_slot` 改 1-based；槽位锚点改为「账本旧值 + 本次实际写入增量」——
  重复加餐、缺行丢锚点、先减后恢复重复入账三类问题修复；
- **D05** 恢复合并新增「这一位等于本操作写出的值」判据：云端已核对成功后能正常补账并
  解除同表阻断；
- **D08** 读取完整性：新增 `scan_region` / `read_grid_chunked` 分块读全整张表；used
  range 超上限（400 行）时写侧整表阻断、闪时送读名单侧拒单，不再拿截断快照当整表；
- **D06** 闪时送地址匹配加门牌数字边界（站内 B10 不再顶替 B1 任务，防漏下单）+ 同栋
  房号 / 单元 / 楼层写法收紧；
- **D09** 跨轮对账新增「已消费站内记录」账目：一条站内记录只能确认一条任务；
- **D07 / D10 / D11** 本项目本已具备（任务标识含表名、重登不补发结果未知单、分页不按
  请求页大小判结束），本次补回归锁锁定。

### 闪时送：接口模式平台驳回自动重试

- 平台内部异常快速驳回（HTTP 200 + `IndexOutOfBoundsException` 等，**确定未建单**）在
  **同一单内**按提交节流自动重试，最多 3 次尝试；每次尝试各占一个 `send_seq` /
  `attempt_id` / 诊断记录；
- 红线不变：超时 / 断连 / 缺 `success` 字段的「结果未知」绝不自动重发；业务类拒绝
  （“地址无效”等）不重试；重试等待被停止 / 401 / 余额拦下时不误记「未发送」；
- 与桌面端的一处**刻意不同**：重试用尽后仍按「技术异常 / 待对账」收尾（桌面端记
  「提交失败」），与既有 journal 记录、统计卡片与「核对并补单」入口相容，偏保守一侧；
- 界面卡片标签同步为「技术异常 · 结果未知（同单已重试）」。

### 文档

- `docs/WPS-同步-值原样上传与表间独立上传.md`（需求稿）状态改为已实现；
- 新增 `docs/桌面端对齐-落地说明-2026-10-14.md`（逐项落点、刻意取舍、验证方式）；
- 同步 `README.md`、`docs/WPS-SYNC-RULES.md`、`docs/SSS-下单失败与重试排查.md`。

### 发布补记：CI 验证、出包与发布结果

- PR #1（`feat/desktop-parity-port`）全部门禁通过后以 rebase 合入 main：python 3.11/3.13、
  Android APK、前端（lint / 测试 237 / 锚点）、headless Chrome 浏览器门禁 **276/276**、
  变异门禁 **14/14**（56 分钟）、Workspace hygiene。期间修了两处**测试门禁自身**的问题
  （`af29eeb` 浏览器门禁同步卡片新标签；`24e9730` 变异场景把 uncertain 两格移入 mustFail
  ——3.6.21 起该说明文案变长，390px 下注入 truncate 必然裁切，它们本就是敏感格）。
- main 推送（`fc52d74`）后 CI 全绿：Tests（run 38557321081）**1626 passed**（Python 3.11
  与 3.13 各一遍，含 `ruff check app tests scripts`、前端构建 / lint / 测试 / 锚点与
  headless Chrome 浏览器门禁、Workspace hygiene）；Android APK（main，run 38557321004）
  出包成功。
- tag `v3.6.23` 触发的发布流水线（run 38560061491）成功：**Release v3.6.23 已发布**
  （https://github.com/zimu5683/yikou-light-food-server/releases/tag/v3.6.23），
  APK `yikou-light-food-3.6.23-arm64.apk` **19,857,581 字节**，sha256
  `e1a8374a…9468ec4a`（资产内 `.sha256`、出包日志与本地实下载重算 sha256 三者一致；
  实下载包内 AndroidManifest `versionName=3.6.23`，流水线使用正式 release keystore 构建）。

### 验证

- 本机：`python -m pytest -q` **1626 passed**（基线 1590）；`ruff check app tests scripts`
  通过；前端 `pnpm test`（237）/ `pnpm build` 通过；
- CI（PR #1）：python 3.11/3.13、APK 出包、前端 lint/测试/锚点、浏览器门禁 **276/276**、
  变异门禁 **14/14**、卫生检查全部通过；
- 关键修复做过**反证**（把修复还原成缺陷版，用例必须失败）：D02 / D03 / D04 / D05 /
  D09 五项均已实测按预期失败；
- **未做真机验证**：未登录真实平台、未写正式或测试云表、未创建真实订单。现场观察点：
  日志出现「平台驳回（第 N/3 次）」与「重试生效」；云端电话列显示为完整原文；
  某张表「结果未知」时其它表仍报 ok。

## 3.6.22

一次「提交节奏归因纠偏 + 精确统计与补单入口」的版本：闪时送不再因平台内部异常自动
放宽发送间隔；批次结束给出逐项精确计数（提交前已有 / 本轮提交与尝试 / 成功响应 /
技术异常 / 未发送 / 本轮新增站内确认 / 最终确认）；界面把「还有未确认单」明确为
「核对并补单」（先对账、只补仍缺失项），并新增可逐单对照的派发诊断。
**本版不改成功率**——平台批量驳回的根因仍在平台侧，需要平台堆栈定位。

### 提交节奏：间隔只来自配置

- 删除「平台快速驳回特征（HTTP 200 内部异常、耗时 ≤1.5 秒）→ 间隔 ×1.5 自动放宽
  （上限 10 秒）」及 `_SUBMIT_INTERVAL_PENALTY_*` 常量：2026-10-09 晚实测已证明放宽
  间隔不改变失败比例，内部异常既不是受理超速的证据，也不能当成“没有落单”。提交
  最小间隔只来自 `sss_submit_min_interval_s`（出厂 2.5 秒，0 = 关闭），运行期固定。
- 本地准备（报文摘要 / attempt_id）失败与节流等待期间停止一律记为「未发送」：不占
  派发序号、不计 POST 次数、不写诊断；准备放到节流等待之前，准备阻塞不会把相邻两次
  发送的起点挤在一起；诊断构造 / 元数据异常不改变已取得的响应分类，也不触发重发。

### 精确提交统计（`summary.submission`）

- 结果新增结构化计数：目标单数、提交前已有站内确认、本轮实际提交（不同任务）、
  POST 调用次数（含重登 / 人工重试）、成功响应、技术异常（结果未知）、明确拒绝、
  未发送、本轮新增站内确认、最终确认 / 目标、未确认。
- 口径：计数只来自真实调用与站内对账集合，不从进度里程碑推算；响应次数是历史，
  站内对账确认**不会**清除；站内数量没读取到一律显示「待核对/未知」，绝不写成 0；
  `created` 是站内确认总数（含提交前已有），所有新文案不再把它说成“本轮新建”。
- 结束日志、Bridge 消息与界面卡片共用同一份计数；runner 的每个早退出分支
  （无单 / 干跑 / 预检 / 余额闸门 / 并发锁 / 对账失败）都带诚实计数。

### 逐请求派发诊断

- 每条真实 POST 增加 `send_seq`（**本地派发起点**序号，不代表完成顺序、也不代表
  服务端到达顺序；未派发与准备失败不占序号）、`round_no`（批次内提交轮次）、
  `attempt_id`（每次调用的独立随机 ID）、`actual_interval_s`（同轮相邻起点实测间隔，
  首条为 `null`）。
- 若响应带追踪 / 节点标识，仅从白名单头（`X-Request-ID` / `X-Correlation-ID` /
  `X-Trace-ID`、`X-Backend-ID` / `X-Node-ID`）按长度与字符严格校验后记录为
  `server_request_id` / `server_node_id`；其余响应头、Cookie、token、正文一律不读不存。

### 界面：本轮统计卡片与「核对并补单」

- 闪时送页新增「本轮提交与站内确认」卡片，逐项区分提交前已有 / 本轮提交与尝试 /
  响应成功 / 技术异常 / 明确拒绝 / 未发送 / 本轮新增站内确认 / 最终确认 / 未确认；
  缺字段、对账失败或计数矛盾（如 `confirmed+unconfirmed` 与目标不符）时按
  「待核对/未知」展示，绝不给成功口径。
- 最近一次正式运行仍有未确认项时，主动作变为「核对并补单」：确认页写明按当前账号、
  送达日期与当前名单先做站内对账、只补仍缺失的订单，可能产生费用；平台列表延迟可能
  造成重复，**不保证绝对零重复**，且不在后台自动补单。
- 断线 / 正在核对权威状态 / 有互斥任务时，发送闸门实际阻止提交（不只是换文案），
  确认弹窗在断线前打开也发不出去；同步双击只发出一次 `start_sss`。
- 模拟 / 预检 / 余额闸门 / 无单不提供补单；`operationStatus` 与任务提示条对
  「成功但仍有未确认 / 计数矛盾」降级为「待核对」，不弹绿色成功。

### 回归与门禁

- 新增 `tests/test_sss_submission_stats.py`（派发序号 / 固定间隔 / 统计边界）与
  `tests/test_sss_runner_summary.py`（真实 runner + Bridge 端到端接线）。
- 浏览器门禁新增「批3」26 条断言：主样例 99/26/73/25/48/25/51/48 逐项数值、确认页
  文案与勾选前不可提交、取消 / 双击只提交一次、对账失败待核对、模拟 / 预检不提供补单、
  断线被闸门拦住、390x844 窄屏不溢出；新增变异场景 `sss-submission-card-removed`
  证明这批卡片断言不是空转。

### 验证

- `python -m pytest -q`：**1590 passed**；`ruff check app tests scripts` 通过；
  `git diff --check` 与工作区卫生检查通过。
- 前端：`pnpm build` / `pnpm lint`（0 警告）/ `pnpm test`（237）/
  `pnpm check:anchors`（19/19）；headless Chrome 浏览器门禁 **276/276**；
  变异检查 `sss-submission-card-removed`（11 条断言转 FAIL、控制组保持 PASS）与
  `uncertain-operation-as-success` 均按预期通过。
- 未发送真实订单，不承诺平台成功率变化。

### 发布补记：CI 验证、出包与发布结果

- main 首次推送（`c0ad0a6`）后 CI 失败：Tests 与 Android APK 各 3 条断言红，全部集中在
  本次新增的 `tests/test_sss_runner_summary.py`——站内记录用本机时间写 `created_at`，
  而对账按平台口径（UTC+8）解析无时区时间，CI（UTC 机器）上记录被算成 8 小时前、被
  收尾对账的批次时间窗整批排除（本机 +08 复现不出来）。修复 `cea0689`（显式北京时间；
  另验证 `TZ=UTC` / `Asia/Shanghai` / `America/New_York` 三档）后重推。
- main 推送（`cea0689`）后 CI 全绿：Tests（run 38018173005）**1590 passed**
  （Python 3.11 与 3.13 各一遍，含 `ruff check app tests scripts`、前端构建 / lint /
  测试 / 锚点与 headless Chrome 浏览器门禁（批 3 断言全绿、R8 unexpected=0）、
  Workspace hygiene）；Android APK（main，run 38018172964）出包成功。
- tag `v3.6.22` 触发的发布流水线（run 38018760395）成功：**Release v3.6.22 已发布**
  （https://github.com/zimu5683/yikou-light-food-server/releases/tag/v3.6.22），
  APK `yikou-light-food-3.6.22-arm64.apk` **19,833,401 字节**，sha256
  `43af4f48…dcf27c`（资产内 `.sha256` 与出包日志一致）。

## 3.6.21

一次「诊断日志导出补完 + 收尾文案收口」的版本：安卓端新增系统「另存为」（可自选
文件夹）与「分享」；批次结束后的「不要重试或重跑本批」旧文案全部改为「可直接再运行
一次补单」。

### 闪时送诊断日志：保存到文件夹 / 分享（Android）

- 「更多 → 闪时送诊断日志」的保存按钮在手机上原本是哑按钮（Android WebView 不会
  保存网页发起的下载，点击后静默无反应）。现在改为原生导出：
  - **保存到文件夹…**：打开系统「另存为」对话框，可自己浏览/选择任意文件夹、改文件名，
    无需任何存储权限（SAF / ACTION_CREATE_DOCUMENT）；
  - **分享**：打开系统分享面板（FileProvider + ACTION_SEND），可直接发微信；
  - 两种方式导出磁盘上的**完整文件**（不受预览截断影响）；系统 Toast 与弹窗内提示
    同步显示结果；电脑浏览器保留网页下载兜底，原生桥缺失时自动回退。
- 限制不变：只允许导出 `sss-diagnostics` 目录内的 `.jsonl`（文件名白名单 + 规范路径校验）。
- 前端新增 `resolveExportBridge` 探测与单测；界面说明明确「保存到文件夹 / 分享」的行为。

### 收尾文案修正（3.6.19 漏项）

- 日志与界面不再出现「不要重试或重跑本批」「严禁重跑或补发」「请勿手动重复提交」：
  `app/api/bridge.py` 的任务收尾消息（未确认/失败/停止/对账失败）与前端
  `operationStatus` / `taskOutcome` 的「结果不确定」「被阻断」文案统一改为「可直接再
  运行一次补单（重跑前会先做站内对账，已存在的订单不会重复提交）」；「被阻断」不再
  指向已删除的「未决记录」面板。
- 保留：断线提醒里的「不要重跑」与并发锁的「严禁并行重跑」（断线/并发时确实应先
  恢复状态再跑）。
- 同步更新浏览器门禁 FE-1 断言、变异锚点（find 字符串与 mustFail 名单）与相关单测。

### 验证

- `python -m pytest -q`：**1547 passed**；`ruff check app tests scripts` 通过；
  `python -m compileall -q app` 与 `git diff --check` 通过。
- 前端：`pnpm build` / `pnpm lint`（0 警告）/ `pnpm test`（211）/
  `pnpm check:anchors`（18/18）；headless Chrome 浏览器门禁（含新文案的 FE-1 断言）
  本机通过。
- 安卓 Kotlin 改动由 CI 编译出包验证（本机无 Android SDK）。

### 发布补记：CI 验证、出包与发布结果

- main 推送（`dd576eb`）后 CI 全绿：Tests **1547 passed**（Python 3.11 与 3.13 各一遍，
  含 `ruff check app tests scripts`「All checks passed!」、前端构建/lint/测试/锚点与
  headless Chrome 浏览器门禁、Workspace hygiene），Android APK（main）出包成功
  （Kotlin 原生导出改动编译通过）。相关 run：Tests 38009082288、Android APK（main）
  38009082204。
- tag `v3.6.21` 触发的发布流水线（run 38010905291）成功：**Release v3.6.21 已发布**
  （https://github.com/zimu5683/yikou-light-food-server/releases/tag/v3.6.21），
  APK `yikou-light-food-3.6.21-arm64.apk` **19,818,005 字节**，sha256
  `afcb8b10…daa299`（资产内 `.sha256` 与出包日志一致）。
- 本机网络对 `github.com:443` 继续间歇性握手失败：`git push` 在重试内完成
  （main 第 1 次、tag 第 11 次成功）。仅影响推送通道，不改动仓库内容。

## 3.6.20

一次「出厂并发回落到串行 + 诊断日志放开管理员门槛」的版本；未改提交/对账逻辑本身。

### 闪时送：出厂并发改为 1 路（串行）

- `sss_max_workers` 出厂默认 4 → **1**（`DEFAULTS_REVISION` 2 → 3）。迁移改为**逐代**
  执行：v1 出厂值 8 → 4 → 1、v2 出厂值 4 → 1；用户显式改过的其它取值（2、6、12、20…）
  原样保留。旧配置缺键（无 revision）的同样按新默认生效。
- 依据：2026-10-09 早/晚两批实测成功率都约 1/4-1/3，且晚批把提交最小间隔自动放宽到
  10 秒后失败比例**不变**——平台的批量驳回与提交节奏无关（见 3.6.19 的「已知问题」）。
  既然并发不解决问题，就取最简单、日志最干净的形态：串行提交，快速失败不再在多条
  车道之间互相穿插。95 单串行约 12-15 分钟；赶时间可把 `sss_max_workers` 调成 2-4。
- 文档同步：README、`design/SSS-对账提速与并发.md`（新增 §3.8；修正 §2/§6 中已被
  推翻的「受理上限约 1 单 / 2.1 秒」表述）、`docs/SSS-下单失败与重试排查.md`（增补
  2026-10-09 晚修正说明）。

### 闪时送诊断日志：不再要求管理员

- `sss_diagnostics_files` / `sss_diagnostics_read` 从「仅管理员」放开为任何登录会话
  可用（项目不再按管理员区分功能）；前端闪时送页「更多」菜单对所有会话显示
  （清除密码 / 检查更新仍按既有角色门槛）。该改动此前已在 main 单独提交
  （`3849363`），随本版出包。
- 测试同步：网页角色测试（`test_web_roles.py`，2026-10-15 随账号体系整体删除）
  的诊断用例改为非管理员可读并锁定该行为。

### 验证

- `python -m pytest -q`：**1547 passed**；`ruff check app tests scripts` 通过；
  `python -m compileall -q app` 与 `git diff --check` 通过。
- 前端（对应 main 上的管理员门槛改动）：`pnpm build` / `pnpm lint`（0 警告）/
  `pnpm test`（210）/ `pnpm check:anchors`（18/18）与 headless Chrome 浏览器门禁通过。

### 发布补记：CI 验证、出包与发布结果

- main 推送（`381a9c7`）后 CI 全绿：Tests **1547 passed**（Python 3.11 与 3.13 各一遍，
  含 `ruff check app tests scripts`「All checks passed!」、前端构建/lint/测试/锚点与
  headless Chrome 浏览器门禁、Workspace hygiene），Android APK（main）出包成功。
  相关 run：Tests 37967824471、Android APK（main）37967824456。
- tag `v3.6.20` 触发的发布流水线（run 37969652382）成功：**Release v3.6.20 已发布**
  （https://github.com/zimu5683/yikou-light-food-server/releases/tag/v3.6.20），
  APK `yikou-light-food-3.6.20-arm64.apk` **19,815,633 字节**，sha256
  `60b41add…eff950`（资产内 `.sha256` 与出包日志一致）。
- 本机网络对 `github.com:443` 继续间歇性握手失败：`git push` 在重试内完成
  （main 第 1 次、tag 第 4 次成功）。仅影响推送通道，不改动仓库内容。

## 3.6.19

一次「回退跨运行阻断 + 补上诊断日志导出」的版本：移除 3.6.17 引入的「人工核对 +
打确认字才能重跑」流程（重跑现在直接可用，提交前仍会站内对账去重），并新增应用内的
闪时送诊断日志查看/复制/保存。

### 闪时送：移除跨运行阻断与人工核对流程

- **不再阻断**：存在历史「已发送未知」记录、跨作用域无法归属的记录、权威位置登记
  冲突，或 journal/登记文件损坏、不可读时，新的运行**照常提交**（日志里只打印
  「提示：…本批继续提交 / 不阻断本批」）。运行开始时的只读对账保留：站内已出现的
  记录仍会自动标记 resolved 并清理；查不到的记录原样保留（仅作排查账本），旧的
  迁移/镜像来源文件不被改写、删除。
- **删除接口与界面**：`sss_uncertain_records` / `sss_uncertain_resolve` /
  `start_sss_review` 三个管理员接口、只读核对 worker（`run_sss_review_job`）与界面
  「未决记录」面板（勾选 + 备注 + 逐字确认 + 二次确认）全部移除；未决记录相关前端
  库与契约测试同步删除。
- **文案**：批次结束后的下一步统一改为「可直接再运行一次补单：重跑前会先做站内
  对账，已存在的订单不会重复提交；本批不会自动重发」，不再出现「禁止重试或重跑」；
  “订单未确认”逐单提示同步改写。
- **保留的保护**：同一权威 journal + 同一批次的跨进程提交锁（并发第二个进程
  `blocked_concurrent`、不产生 POST）；提交前只读对账；运行内绝不自动重发。

### 新增：闪时送诊断日志查看/导出

- 新增只读接口 `sss_diagnostics_files`（列出 `sss-diagnostics/*.jsonl`）与
  `sss_diagnostics_read`（按文件名读取；仅允许该目录内的 .jsonl，单次最多 1 MiB，
  超出只返回尾部并对齐行边界）。仅管理员可用（与「更多工具」整组同权限）。
- 界面入口：闪时送页「更多 → 闪时送诊断日志」：文件列表（日期 + 大小）、内容查看、
  「复制全部」（WebView 里最稳）与「保存 .jsonl」（浏览器/桌面下载能力；不可用时
  提示改用复制）。
- 新增前端纯函数库 `frontend/src/lib/sssDiagnostics.ts`（文件名校验与后端同口径、
  大小格式化、截断提示）+ node:test 单测。

### 测试与文档

- 守卫与反例体系按新契约重写：位置切换 / 跨作用域 / 损坏文件不再阻断（改为锁定
  「照常提交 + 旧文件字节不变 + 记录保留」），批次锁仍拦住同批次并发双发，站内可见
  时提交前对账保证恰好一次；探针 21 个场景全部 SAFE，变异门禁 5/5（重新锚定到新可
  观测量），独立反例子进程用例同步改写。
- 删除核对功能相关测试（`test_sss_uncertain_review*.py`、前端契约测试）；
  `docs/SSS-不确定记录处置.md` 改写为「已下线」现状速查；README 与
  `docs/SSS-下单失败与重试排查.md` 同步更新。

### 验证

- `python -m pytest -q`：**1549 passed**；`ruff check app tests scripts` 通过；
  `python -m compileall -q app` 与 `git diff --check` 通过。
- 前端：`pnpm build` / `pnpm lint`（0 警告）/ `pnpm test`（210）/
  `pnpm check:anchors`（18/18）与 headless Chrome 浏览器门禁（本机）全部通过。
- 未改动闪时送提交节流与对账参数。

### 已知问题（如实记录，本版未改）

- 3.6.18 新增的提交最小间隔节流在 2026-10-09 晚的实测批次中**未能消除批量驳回**：
  间隔自动放宽到上限 10 秒后，平台仍对约 3/4 的请求返回
  `java.lang.IndexOutOfBoundsException`（当晚 99 单成功 26）。该现象与发送间隔无关
  （放宽间隔不改变失败比例），根因与后续处置另行排查。

### 发布补记：CI 验证、出包与发布结果

- main 推送（`7f963d7`）后 CI 全绿：Tests **1549 passed**（Python 3.11 与 3.13 各一遍，
  含 `ruff check app tests scripts`「All checks passed!」、前端构建/lint/测试/锚点与
  headless Chrome 浏览器门禁、Workspace hygiene），Android APK（main）出包成功。
  相关 run：Tests 37957402565、Android APK（main）37957402559。
- tag `v3.6.19` 触发的发布流水线（run 37958520290）成功：**Release v3.6.19 已发布**
  （https://github.com/zimu5683/yikou-light-food-server/releases/tag/v3.6.19），
  APK `yikou-light-food-3.6.19-arm64.apk` **19,815,209 字节**，sha256
  `624366df…e954901`（资产内 `.sha256` 与出包日志一致）。
- 本机网络对 `github.com:443` 继续间歇性握手失败：`git push` 在重试内完成
  （main 第 6 次、tag 第 1 次成功）。仅影响推送通道，不改动仓库内容。

## 3.6.18

一次「把建单发送节奏压回平台受理上限之内」的版本：定位并修复 2026-10-09
「每 3 单成功 1 单、失败单烧平台序列号」的批量驳回，新增提交最小间隔节流与
平台超速特征的自适应放宽。现场数据见
[docs/SSS-下单失败与重试排查.md](docs/SSS-下单失败与重试排查.md) 的 2026-10-09 章。

### 闪时送：提交最小间隔节流（新增配置）

- **根因（2026-10-09 现场）**：平台对同一账号的建单受理上限约 **1 单 / 2.1 秒**。
  4 路滚动补位下，被驳回的请求 0.36 秒即回、车道立刻补发，实际发送节奏被推到约
  1.37 单/秒 ≈ 3 倍超速；超速请求被平台以快速内部异常驳回（HTTP 200 + code=500 +
  `java.lang.IndexOutOfBoundsException: Index: 0, Size: 0`，约 0.3-1 秒返回），且
  **仍消耗一个平台订单序列号**——实测实际订单不到 100 单而序列号到 200 多
  （五轮合计 238 次请求 ≈ 238 个序列号），失败单成为不可见、不扣费的「幽灵订单」。
  逐单着色统计：单轮 95 单成功 33、后续四轮成功率恒约 1/3，成功位置严格
  「每 3 单 1 单」；33 个成功 × 约 2.1 秒 ≈ 本轮 69.2 秒耗时，成功几乎严格按平台
  节奏铺满全程；同一订单首轮失败、次轮成功（payload 相同），证明与订单内容无关，
  只与发送节奏有关（也与 10-08「网页手动失败、单单重试成功」的现场一致）。
- **修复**：新增配置 `sss_submit_min_interval_s`（秒，出厂 **2.5**，0 = 关闭节流；
  无界面入口，改 config.json 生效）。提交器在每次 POST 前经 `_SubmitPacer` 统一
  排队，相邻两次 POST 的起点至少间隔该值；并发路数不变（4 路 + 2.5 秒间隔最多约
  3 个请求在途，低于平台上限）。95 单预计约 4 分钟跑完。
- **自适应放宽**：命中平台超速特征（HTTP 200 内部异常且含 `IndexOutOfBounds`、
  耗时 ≤1.5 秒）时间隔 ×1.5（上限 10 秒）并打印一行提示；平台若再收紧，程序会
  自己慢下来。只影响节奏，不改变任何结果分类与「不自动重发」语义。
- **未发送语义**：节流等待期间出现停止/401/余额不足的任务记为「未发送」（请求确实
  没有发出），重登后仍按未发送语义允许补发。
- **可观测**：`开始下单：…，提交最小间隔 2.5s`；本轮汇总行追加 `；提交最小间隔
  X 秒`；每条诊断新增 `min_interval_s` 字段（该请求发出时生效的间隔）。
- **回退**：把 `sss_submit_min_interval_s` 配成 0 即完全关闭节流（恢复旧行为）。

### 测试与文档

- 新增回归：最小间隔拉开 POST 起点、0 = 关闭节流保持旧行为、平台快速驳回自动放宽、
  `_SubmitPacer` 上限与停止中止、超速特征不误伤显式失败、诊断字段、配置夹紧/NaN/
  旧配置加载默认值/显式 0 往返保留、`resolve_submit_min_interval_s` 兜底解析。
- `design/SSS-对账提速与并发.md` 修正旧结论：4 路实测的 0.44-0.48 单/秒正是平台
  受理上限（当时贴着上限未越线），且 4/8/16/32 路压测只压了「校验失败」分支，
  不能代表真实建单路径。

### 验证

- `python -m pytest -q`：**1608 passed / 1 xpassed**（含本版新增用例）。
- 独立反例探针 `tests/independent_final_counterexample_probe.py` 全部场景 BLOCKED
  （预期）；`python -m compileall -q app` 与 `git diff --check` 通过。
- 未改动前端；干跑/预检路径不受节流影响（不产生 POST）。

### 发布补记：CI 验证、出包与发布结果

- main 推送（`2639a66`）后 CI 全绿：Tests **1608 passed / 1 xpassed**（Python 3.11 与
  3.13 各一遍，含 `ruff check app tests scripts`「All checks passed!」、前端构建/lint、
  锚点唯一性与 headless Chrome 浏览器门禁、Workspace hygiene；`mutation` 作业按设计
  只在 PR/手动触发时运行，本次跳过），Android APK（main）出包成功。相关 run：
  Tests 37882785144、Android APK（main）37882785058。
- tag `v3.6.18` 触发的发布流水线（run 37883489473）成功：**Release v3.6.18 已发布**
  （https://github.com/zimu5683/yikou-light-food-server/releases/tag/v3.6.18），
  APK `yikou-light-food-3.6.18-arm64.apk` **19,836,741 字节**，sha256
  `99d5ad4c…cce6dab8`（资产内 `.sha256` 与出包日志一致）。
- 本机网络对 `github.com:443` 继续间歇性握手失败：`git push` 均在数次重试内完成
  （main 第 2 次、tag `v3.6.18` 第 1 次成功），未使用 API 镜像。仅影响推送通道，
  不改动仓库内容。

## 3.6.17

一次「落单证据收紧 + 可取证」的版本：闪时送下单失败不再凭错误文字认定事务已回滚，
提交诊断改为脱敏 JSONL，并修复跨餐任务标识与工作线程登录上下文两处缺陷。
现场事实、离线复现与报文核对见 [docs/SSS-下单失败与重试排查.md](docs/SSS-下单失败与重试排查.md)。

### 闪时送：失败分类收紧（技术异常不再可重发）

- **内部异常不算“明确拒绝”**：响应体里带 Java 异常/堆栈（`exception` 字段或 message
  含 `…Exception`/`…Error`/`系统异常` 等）一律保持“已发送未知”，只做只读对账，
  不再进入“可以直接补发”的人工重试决策；仅有错误码、或 `success=false` 带泛化
  文案（如“参数错误”“系统繁忙”）同样不确定。
- **服务端错误码不算业务失败**：`success=false` 且 `code`/`errorCode` 在 500–599，
  以及 POST 收到 HTTP 429 与**全部 5xx**（原先是固定集合 429/500/502/503/504）
  都归类为不确定，保留前置记录。
- **显式拒绝改为白名单**：只有可识别的参数校验拒绝（地址无效 / 地址必填 / 手机号
  无效 / 姓名、门牌号、商品等必填缺失）才判“明确未落单”，对账后可单单重试；
  余额不足（`余额不足` / `欠费` / `insufficient balance`）单独识别为余额类。
- **内部异常不再误判为登录失效**：`token` 字样出现在 Java 异常文本里时不再触发
  重登路径（401 恢复只认真正的登录态失效报文），测试里的同类用例同步改为 401。

### 闪时送：跨餐任务标识冲突

- 任务标识从「第 N 行 姓名」改为含子表名（`午餐第 63 行 姓名`）。原先午餐、晚餐
  同行同名共用一个标识，会共用 `task_by_id` 与状态集合，可能把另一餐的成功当作
  本餐确认、或清掉另一餐的未决记录；客户端 `client_request_id` 生成材料未变，
  历史 journal 仍按原 UUID 核对。

### 闪时送：工作线程补登录上下文与请求头

- `fork()` 除 token 外现在复制登录 Session 的请求头与 Cookie，每个 worker 仍有独立
  Session/CookieJar（不跨线程共享可变会话）；建单请求补 `terminal: web` 头，与网页端
  请求拦截器一致（它是 HTTP header，不是 JSON 字段）。
- 恢复已确认/重试成功后清除该单的失败计数与错误文案，不再同时报“已确认”和旧失败；
  重登后对账确认的订单一并计入最终 confirmed。

### 新增：脱敏提交诊断

- 每次真实提交写一条 JSONL 到用户数据目录 `sss-diagnostics/YYYY-MM-DD.jsonl`（目录
  0700、文件 0600、`O_NOFOLLOW`）：批次/本地请求标识、餐次与行号、开始时间、耗时、
  并发路数、分类、HTTP 状态、响应 `success`/`code`、技术异常类名，以及请求 payload
  与实际发出 HTTP body 的 sha256 前 16 位摘要。
- **不保存**凭据、姓名、手机号、地址、原始请求体或响应正文；token 与 Cookie 只记录
  用进程内随机密钥生成的 HMAC 上下文摘要（仅用于同一进程内比较是否变化）。
- 失败诊断同时写入界面运行日志（`提交诊断：{…}`），本轮有提交时日志末尾给出诊断文件
  路径；写诊断失败只给警告，不改变订单结果——防重复仍由前置 journal 与只读对账负责。

### 测试与文档

- 新增 `tests/test_sss_submission_regressions.py`（内部异常不重发、未决记录跨运行保留、
  跨餐同名同行不互相确认、恢复后清理失败状态、Cookie 独立复制、全部 5xx、诊断脱敏
  与写失败不改变结果）。
- `tools/r7-acceptance/mutation_check_r6_4.py` 的 m6 变异锚点随 `_post_one` 新结构更新；
  `tests/test_independent_final_counterexamples.py` 的 2xx 分类用例改为“泛化文案仍
  不确定、可识别校验拒绝才显式”，与新行为一致。
- 新增 [docs/SSS-下单失败与重试排查.md](docs/SSS-下单失败与重试排查.md)（现场事实、
  离线复现的问题、网页报文核对、诊断字段与取证方法），README 增加指引。

### 验证

- `python -m pytest -q`：**1582 passed / 1 xpassed**。本机另有 5 项环境性失败
  （4 项 WPS 多进程信号量 `PermissionError`、1 项缺 `cryptography` 模块），在未改动的
  `HEAD` 基线上同样失败，与本版无关；CI（ubuntu）不受影响。
- 变异门禁 `test_r6_4_mutations_force_probe_defect_before_injected_restored` 与反例探针
  全绿：m6 锚点随 `_post_one` 新结构更新后，注入仍被判 DEFECT、恢复后通过。
- `python -m compileall -q app tests scripts tools` 通过；`pyflakes` 对改动文件无告警
  （本机 Android 运行时装不了 ruff 的 wheel，ruff 门禁以 CI 结果为准）。
- 未改动前端；`git diff --check` 无空白错误。

### 发布补记：CI 验证与出包结果

- main 推送后 CI 全绿：Tests **1587 passed / 1 xpassed**（Python 3.11 与 3.13 各一遍，
  含 `ruff check app tests scripts`「All checks passed!」、前端构建/lint/浏览器门禁与
  Workspace hygiene），Android APK（main）出包成功。
- tag `v3.6.17` 触发的发布流水线（run 37723744276）成功：**Release v3.6.17 已发布**，
  APK `yikou-light-food-3.6.17-arm64.apk` **19,832,197 字节**，sha256
  `3901b71d…68f610`（资产内 `.sha256` 与出包日志一致）。相关 run：Tests 37723655053、
  Android APK（main）37723654958。
- 本机网络对 `github.com:443` 超时（`git push` 不可用），本次提交与标签改走
  `api.github.com` 的 Git Data API 镜像：按本地对象逐个建 blob/tree/commit/tag，
  每一步都比对 SHA，远端 `refs/heads/main` = `1fd9cfe`、tag 对象 `edcea13f`
  与本地逐字一致。仅影响推送通道，不改动仓库内容。

## 3.6.16

一次「与桌面版（`yikou-light-food-desktop` v3.6.1）对齐」的版本：补齐杭电信工校区，
闪时送创建订单并发出厂回到 4 路，并回移两处桌面版更严的安全/报告行为。

### 杭电信工（来自桌面版 v3.6.1）

- **校区判定**认中文全称与英文全称（`杭电信工` / `杭电` / `杭州电子科技大学` /
  `信息工程学院` / `hangzhou dianzi` / `information engineering`），并且**商品规格
  （加料）里出现「杭电信工」时直接判杭电** —— 杭电客户的取餐点就是在商品选项里选的，
  地址写法很不稳定（实测有英文全称的写法）。
- **取餐点只有 `北门` 与 `东1门`**：规格里选的门优先（`杭电信工（北门外卖架）` /
  `杭电信工（东1门）`），规格没写门名时回退看地址原文；两边都认不出就**降级为待确认**
  （界面弹窗让人工填一次，没填的以原始地址追加到表尾，不丢单）。
- **规格指向杭电信工、收货地址却明显在别的校区** → 交人工确认，不照着任一边写
  （杭电两条选项都是 ¥0，客户选错校区时写哪边都是错的）。
- **子表名与「类型」列**：两张表按用户口径叫「杭电午餐/杭电晚餐」，类型列写「午餐/晚餐」
  （其余校区仍是「中餐/晚餐」，与协作者云端表已有行一致）；排单模板 13 → 15 张表，
  「清空旧数据」与「地址排序」同步覆盖（北门 → 东1门，认不出排表尾）。
- **云同步**登记《杭电午餐9月.xlsx》（杭电晚餐店家还没开放，本地子表暂时不上传）；
  地址顺序默认 `北门、东1门`；界面「地址排序」同步列出 8 张子表。
- **衣锦规格兼容新文案**：`联建门口外面柜` 也判「外卖柜」（原来只认 `联建门口外卖柜`，
  平台选项改版后会把外卖柜单误判成校门口）。

### 闪时送：创建订单并发出厂 8 路 → 4 路

- 出厂默认 `sss_max_workers` 8 → **4**（`DEFAULTS_REVISION` 1 → 2）；迁移规则不变：
  仅当取值仍等于上一代出厂默认（8）时搬到 4，用户显式改过的其它取值
  （1 = 串行回退、2、6、12、20…）一律保留，`sss_read_timeout_s` 30 秒不变。
- 取值改为统一走 `resolve_create_workers()`：夹到 `[1, 20]`；配置对象缺字段或取值
  不可解析时按**串行 1 路**保守回退（拿不准并发语义时不并发发非幂等 POST）。
- 依据是桌面版同一套口径（吞吐 = 并发 ÷ 每单耗时；4 路已在这条线性区），
  取舍见 [design/SSS-对账提速与并发.md](design/SSS-对账提速与并发.md) §3.7。

### 云同步：回滚删除前先证明区间身份（来自桌面版 R10）

- 插入新客户行之后若后续步骤失败，回滚是**按行号区间删行**；协作者在这期间插行/重排过，
  直接删就会删掉别人的数据。现在删除前先只读核对两件事（区间里的非空姓名必须都属于
  本次新增的人；本次新增的人不得出现在区间之外），核对不过**不删**并提示人工核对。
- 拿不到姓名列信息、或只读核对本身失败 → 同样按不通过处理（宁可残留空行，不删错行）。

### 云同步：计划摘要补上「被拒绝的表数」

- `planned_summary.rows.blocked` = 被批次日期闸门整表拒绝的子表数（与 `summarize_plan`
  的 `blocked` 同口径），避免「整表被拒绝」在摘要里显示成「没有变更」。

### 验证

- `python -m pytest -q`：**1557 passed / 0 failed**（另有 1 xpassed）。
- `ruff check`（CI 规则集）与 `compileall` 通过。
- `pnpm test` 219 passed；`pnpm lint` 0 warning；`pnpm build` 与 `pnpm check:anchors`（18/18）通过。
- 浏览器门禁（headless Chrome + CDP）：**250/250 PASS**，未预期页面异常 0（预期内 6 条见门禁白名单）。

### 发布补记：Termux 运行时包轮转与 APK 出包结果

- 首次出包（run 37661179771）在「下载并校验 Termux 运行时包」这一步 404 失败：Termux 轮转包版本
  时把 `proot 5.1.107.95` 与 `libtalloc 2.4.3` 从 pool 移除（两个 URL 均已 404）。按官方索引
  `dists/stable/main/binary-aarch64/Packages` 重新冻结：proot → `5.1.107.96`、
  libtalloc → `2.5.0`（deb 内成员随 soname 变成 `libtalloc.so.2.5.0`，打进 APK 仍是 `libtalloc.so`），
  `libandroid-shmem 0.7` 未变；两个新 sha256 与「本机独立下载 deb 后计算的值」逐字一致，
  并用脚本自身的解包函数确认三个包的成员路径都还能取出。curl.se 的 CA bundle 冻结值本次复核仍匹配
  （`a41b5d35…0505`，188900 字节），未改动。
- pin 修好后 run 37662427326 出包成功：**Release v3.6.16 已发布**
  （APK 19,824,521 字节，sha256 `995c114a…af48`，内嵌 versionName 3.6.16）。

## 3.6.15

一次以「提速」为主的版本：闪时送对账不再翻全量历史、下单并发翻倍；云同步预览去掉两类非风险提示。

### 闪时送：对账提速（单次 69 秒 → 约 2-6 秒）

- **空壳按空页处理**：服务端对「时间窗内确实没有订单」返回的是 `success:true` + `total:0` 的空壳
  （没有 `records` 字段）。旧代码把它当结构异常，于是每次「空窗」都被判成查询失败。
- **删掉「无过滤全量扫描复核」**：提交前站内本就没有本批订单（0 匹配是常态），旧逻辑因此每次运行
  都把账号全部历史订单翻一遍（2026-09-26 生产实测 **69 秒/次**：30+ 页 × 每页约 2 秒）。
- **新增只读「时间窗自检」**：账号有订单、而「按构造必然包含它的时间窗」却查不到 → 判定服务端不再
  接受 `startTime/endTime`，本次对账 fail-closed 停止提交（结论按进程缓存 10 分钟，不重复探测）。
  `YIKOU_SSS_SERVER_PREFILTER=0` 仍可退回旧的「无过滤扫描」行为。
- **窗口查询一页取完**（预筛页大小 300；窗口内通常 100-140 条）；「只读核对未决记录」的 ±3 天
  宽窗复核也改走服务端时间窗（原先同样是全量扫描）。
- 对账复查 3 次 × 0.5 秒 → 4 次 × 2 秒（扫描变便宜后重估；全程只读，绝不重发 POST）。

### 闪时送：下单并发 4 → 8 路

- 出厂默认 `sss_max_workers` 4 → **8**、`sss_read_timeout_s` 20 → **30 秒**（并发翻倍后若平台在
  建单上排队，超时会被归类「已发送未知」并要求人工只读核对，所以留出余量）。
- 这两个字段界面上从来没有入口，旧配置里保存的只可能是旧出厂默认；因此新增一次性迁移
  `defaults_revision`：仅当取值仍等于旧出厂默认（4 / 20.0）时搬到新默认，用户显式改过的其它取值
  （1 = 串行回退、2、6、12…）一律保留。
- 每轮提交后新增一行实测汇总：`本轮提交 N 单，耗时 X 秒，每单平均 Y 秒（吞吐 Z 单/秒）`；
  均时接近读取超时 60% 时会附一句「把并发调低 / 把读取超时调高」。
- 依据：生产实测 4 路吞吐 0.44-0.48 单/秒 ≈ 4 ÷ 每单 8.4-9.2 秒（吞吐随并发线性，平台没有按账号
  串行建单）；4/8/16/32 路压测无排队、无限流、无 429。真实建单路径的收益按汇总行的每单均时复核。

### 云同步预览：两类提示不再算风险

- 「已忽略日期区间外的日期样式格 …（协作者标记列）」不再出现在风险警告里；标记列的识别逻辑不变，
  「云端表里没有当天列」这条**真风险**仍会带上「备注右侧那些格子是协作者标记列」的提示。
- 「地址「…」不在排序清单里，将排到表格最后面」不再逐条上报：**排序行为不变**（清单外地址照旧排到
  表尾，每行落到第几行在变更列表里能看到），前 5 个仍保留为结构化数据 `sort.unknown_addresses`。

### CI

- Termux 再次轮转 proot 包：旧 pin `proot_5.1.107.94` 从 pool 移除，APK 构建在
  「Fetch kdocs-cli and Android runtime」步骤 404（run 36295518213）。按官方
  `dists/stable/main/binary-aarch64/Packages` 升到 **5.1.107.95** 并重新冻结 SHA256；
  另外两个 Termux 包（libtalloc 2.4.3、libandroid-shmem 0.7）未变。
- curl.se 的 Mozilla CA bundle 同一天也更新了：冻结的 `CA_SHA256` 不再匹配
  （run 36296682990）。按「本机下载 curl.se/ca/cacert.pem 后计算的 sha256」重新冻结为
  `a41b5d35…0505`（121 张证书 / 188900 字节）。
- 两处 pin 修好后 run 36297150256 出包成功：**Release v3.6.15 已发布**
  （APK 19,804,177 字节，sha256 `3661e14f…9efa`，内嵌 versionName 3.6.15）。

### 验证

- `python -m pytest -q`：**1536 passed / 1 failed / 1 xpassed**。唯一失败是文档引用门禁在本地两份
  **未入库**的复查稿里发现的死引用（与代码无关，全新 checkout / CI 不受影响）。
- `ruff check`（CI 规则集）与 `compileall` 通过。

## 3.6.14

一次以「精简」为主的重构，**不改变三个任务模式的业务行为**。

### 文档

- 删除 WPS 云同步的交接文档（564 行）；README 436 → 158 行，云同步长规则移入
  `docs/WPS-SYNC-RULES.md`，README 只保留「是什么 / 快速开始 / 要点 / 开发 / 已知限制」。
- `design/` 历史资料与 `tools/` 一次性探针归档到 `design/archive/`；
  `design/` 只保留仍被代码注释引用的方案文档（APK 计划、云同步方案、网页版设计等）。
- 新增门禁 `tests/test_doc_references.py`：文档里的相对路径必须真实存在，
  且已删除/已归档的文档不许在旧路径复活。

### 前端

- 三个页签的流程条改为**只在「任务在跑 / 待核对 / 失败」时渲染**，闲置态不再占屏幕。
- 云同步页删除 5 处冗余 chrome：重复的「当前写入」状态项、与上方重复的设置提示、
  原始预览全文转储、调试性的「预览编号」、无预览时的占位提示；9 处长句文案压到一句。
- **安全闸门一个都没动**：预览 → 确认 → 上传、真实下单二次确认、未决记录处置、
  WPS 恢复处置、上传单飞闸门、地址排序与凭据开关。
- 新增门禁 `pnpm check:anchors`（`frontend/scripts/check-mutation-anchors.mjs`）：
  变异检查的 18 个精确源码锚点必须在目标文件里唯一命中。

### 后端

- 删除无消费者的桥接通道 `echo_test` / `frontend_report` / `pop_reports`
  （含 HTTP 白名单项与 50 条上限的快照缓存）。
- 删除桌面版更新提示轨道（`DESKTOP_REPOSITORY` 与 `desktop_update:available` 事件），
  版本检查收敛为单轨道。
- 删除 legacy_一口轻食.py（旧版脚本，非运行入口）。

### CI

- **浏览器门禁接入流水线**：`frontend` job 每次 push / PR 跑
  `browser-interaction-check.mjs`（真实 headless Chrome + CDP，202 条界面断言）。
- 新增 `mutation` job（PR 与手动触发）：注入已知缺陷，要求指定断言必须变 FAIL，
  证明上面那些断言不是空转。
- 新增 `workflow_dispatch`，可在 Actions 页手动触发。

### 验证

- `pytest -q`：**1515 passed / 0 failed**（另有 1 xpassed）。
- `pnpm test` 219 passed；`pnpm build` 与 `pnpm check:anchors`（18/18）通过。
- 独立审计 7/7 PASS（锚点唯一性、门禁一致性、变异语义、安全语义、门禁非空转、
  前后端契约、文档死引用）。
- 说明：浏览器门禁与变异门禁在本版**第一次接入 CI**，此前只在本机手动跑；
  本机无 Chrome/Chromium，故这两项的实跑结论以 CI 为准。

### 发布后修正（CI 首次接入暴露；只动测试与 CI，不影响 APK 内容）

- 文档门禁曾把 `frontend/dist` 判成坏引用 —— 它是 gitignore 的构建产物，全新 checkout
  里本就不存在，而 APK 流水线的 pytest 跑在 `pnpm build` 之前，直接挡住了出包。
  改为用 `git check-ignore` 判定：被 ignore 的路径不算仓库内容。
- 浏览器门禁：W3 恢复弹窗断言不再要求「内容必须溢出」（CI 上内容刚好放得下是更好的结果，
  却被判失败）；CDP 连接等待 15s → 90s，Chrome 进程退出时立刻报退出码。
- 变异门禁：`batch2-header-detail-truncated` 的 uncertain 两格改为控制组 ——
  批2 矩阵在 390px 取样，该状态 33 字的说明本来就放得下，注入 `truncate` 不产生可见裁切。
- `mutation` job 超时 60 → 120 分钟（13 个场景实测约 46 分钟）。
- CI 实测：浏览器门禁 **250 PASS / 0 FAIL**；变异门禁 **13/13 场景通过**。
- Windows runner 上 python 用例的 43 个失败（子进程中文编码 + POSIX 语义，与 3.6.13
  记录的同一批）**不再修**：产品只在 Android / Termux 上跑，Windows 与 macOS 不是交付目标。
  CI 的 python 矩阵从「Windows + Ubuntu + macOS × 3.11/3.13」收敛为
  **只跑 Ubuntu × 3.11/3.13**，并关掉 `fail-fast` —— 原来 Windows 一红会把
  ubuntu/macOS 一起取消，连最接近 Termux 的 Linux 信号都拿不到。
  历史记录见 `design/archive/迭代进展.md`。
- **删除 Windows / macOS 支持代码**（桌面三平台由另一个项目负责）：`app/core/config.py`
  的 `%APPDATA%` / `Application Support` 数据目录与目录 fsync 跳过、`app/wps/atomicio.py`
  与 `app/ordering/uncertain.py` 的 `msvcrt` 锁分支与 `LOCALAPPDATA` / `darwin` 状态目录、
  `app/wps/cli.py` 的 `kdocs-cli.exe` 查找、`app/web/server.py` 的 `gethostbyname_ex` 兜底、
  `scripts/fetch_kdocs_cli.py` 的 windows/darwin 平台条目。Android / Termux / Linux
  行为逐字未变；全量测试 `1516 passed / 0 failed`。

## 3.6.13

此前版本的记录见 `design/archive/迭代进展.md`（2026-09-23 条目起）。
