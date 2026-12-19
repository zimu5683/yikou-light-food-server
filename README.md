# 一口轻食（网页版 / Android APK）

这是一个订单处理服务：Python 提供 HTTP 接口 + React/TypeScript/Tailwind 前端。
既可以在手机（Termux）上当服务器、其他设备用浏览器访问，也支持打成
**一个自带最小 kdocs-cli 运行环境的 arm64 APK**，无需安装 Termux。

- 固定**纯接口模式**：直接调用平台 HTTP 接口完成登录、读单和下单，不启动任何浏览器（桌面原生窗口版与 Playwright 备用模式已全部移除）。
- 账号密码不会写入源码；Android 上用 Android Keystore + AES-GCM 保存，Termux/Linux 用系统
  密钥环（`keyring` → SecretService），没有可用密钥环时退化为每次运行手动输入。
- 自用项目，功能不完善；当前代码结构见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 三个任务模式

- **订单处理**：登录管理后台，读取最新订单并写入排单 Excel（每次写入前先清空各校区子表与
  本次要写的周表第 3 行起的旧数据，标题与表头保留，其它周表不动）。识别不出的地址会弹
  「待确认地址」让你手工填；**填过一次就记住**：同一人 + 相同存柜方式 + 相同原始地址再次
  出现时直接按记忆写表、不再弹窗（记忆可在「订单处理更多工具 → 地址记忆」查看/删除，删掉
  即恢复弹窗；文件是用户数据目录里的 `address_memory.json`）；
- **云文档同步**：把本地排单表的内容增量写入 WPS 云端的排单表（见
  [docs/WPS-SYNC-RULES.md](docs/WPS-SYNC-RULES.md)）；
- **闪时送下单**：从《闪时送.xlsx》或云端当天名单读取订单，在闪时送平台逐单创建预约单。

## 快速开始

### 网页版（手机 / 服务器当主机）

```bash
python run.py --web                  # 默认监听 0.0.0.0:8756（同一 WiFi 下其它设备可访问）
python run.py --web --port 9000      # 换端口；--host 127.0.0.1 只允许本机；--new-token 轮换令牌
```

启动后终端会列出可直接点开的网址（含 `?token=`），把「其它设备访问」那条在电脑/平板上
打开即可。页面由 `app/web/server.py` 提供（静态前端 + `POST /api/<方法名>`），业务逻辑全在
`app/api/bridge.py`；事件是「Python 追加 + 前端按 cursor 轮询」，不需要 WebSocket。
「选择 Excel 文件」用的是**主机上**的文件浏览器（任务与 Excel 都在主机上）。

### 访问令牌

网页版等于把这台机器的完整操作权限交给「能连上端口的人」，所以有一道**访问令牌**：
除 `/healthz` 外，所有路径（含首页与静态资源）都要带令牌，否则 401。

- 令牌由服务首次启动时生成，落在用户配置目录的 `web_token`（手机上是
  `~/.config/yikou-light-food/`）；启动时终端会打印可直接点开的带 `?token=` 网址。
- 客户端可以带 `?token=<令牌>`（APK 的 WebView 就是这么加载的，前端会把它存下来并
  在后续 API 调用上换成 `X-Yikou-Token` 请求头），也可以直接发 `X-Yikou-Token`。
- 轮换：`python run.py --web --new-token`；轮换后所有旧网址立即失效。
- **账号体系（注册 / 登录 / 管理员审批 / 会话 Cookie）已于 2026-10-15 整体删除**：
  项目是自用工具，没有第二个人需要区分权限。`/login`、`/logout`、`/admin` 与
  `--create-admin` / `--list-users` / `--reset-admin-password` 都不再存在。

### Android APK（arm64 独立安装）

WebView 加载现有前端，Chaquopy 在 App 进程内跑现有 `app/` 业务代码，Kotlin `WpsRuntime`
负责 `proot + kdocs-cli`、DNS/CA 适配与 Custom Tabs 授权。完整方案、接口与验收矩阵见
[design/APK-PLAN.md](design/APK-PLAN.md) 与 [design/APK-STATUS.md](design/APK-STATUS.md)。

```bash
python scripts/fetch_kdocs_cli.py --platform linux-arm64
python scripts/fetch_android_runtime.py    # 下载 proot/依赖 + NDK 编译 xdg shim
cd frontend && pnpm install --frozen-lockfile && pnpm build && cd ../android && ./gradlew assembleRelease
```

CI 工作流 [.github/workflows/android.yml](.github/workflows/android.yml) 用 x86_64 runner 下载
linux-arm64 kdocs-cli、Termux proot 依赖与 Mozilla CA，patchelf 改 RUNPATH 后打包。正式分发必须在
GitHub Secrets 配置 `YIKOU_KEYSTORE_FILE` / `YIKOU_KEYSTORE_PASSWORD` / `YIKOU_KEY_ALIAS` /
`YIKOU_KEY_PASSWORD`；缺失时退化为 debug 签名，只能做 M0/M1 验证。

**应用内更新**：App 打开后自动检查 GitHub Release，点「下载并安装」后会选择 arm64 APK 与
`.sha256`，校验完整性、SHA-256、包名、签名和 `versionCode`，通过后拉起系统安装器。
普通 Android App 无法静默安装；新旧 APK 必须使用同一把签名证书。该功能从 **v3.6.5** 起存在。

## 云同步与闪时送要点

**云文档同步**把本地《排单.xlsx》**增量写入** WPS 云端排单表，不整表覆盖，因此云端的公式、
自定义排序、字体和列宽都不会被破坏。要点：

- 先核对批次日期：整张表的日期标记与目标日期不符 → **拒绝写入整张表**（唯一的重复加餐防线）；
- 旧客户**总餐次 = 云端现有 + 本次增量**；目标日期格已有协作者写的值（如 `0`）**只读不写**；
- 云端没有目标日期列时，可在设置里按子表勾选「缺少目标日期列时仍补齐资料」（默认 8 张子表全选）：
  勾选的表仍补齐姓名/地址/电话/类型/餐种/总餐次与公式，但**不写日期 1、不新建日期列**，
  未勾选的表只提示、不写入；上传前后都有明确说明；
- 新客户统一插到第 3/4 行之间，再按列B 地址顺序重排整张表；
- **值原样上传**：客户怎么填就怎么存 —— 读单元格取**原值**（显示成科学计数也不丢值），
  电话列按文本写（12 位号码原样显示，不截断、不清洗）；
- **表间独立上传**：一张表失败/结果不确定**只堵这一张**（核清前它自己不许重写），
  其它表照常执行、各自记账；
- **上传后「核对并补传」**：上传结束后可在「云文档同步」里选表，先**只读核对**最近一次
  上传在云端缺哪些订单（缺整行 / 缺日期格 / 总餐次不足），确认后**只补缺失的格子** ——
  已入账的餐不会重复加，协作者写进日期格的 `0` 不会覆盖；核对之后云端或上传记录有任何
  变化都会零写入并要求重新核对（规则见 `docs/WPS-SYNC-RULES.md` 第 9 节）；
- 幂等靠本地账本 `wps_sync_state.json`（按【人 + 订单号 + 槽位】记账）；
  上传前先「预览」，同一批重复上传不会翻倍；预览是只读的、可反复「重新预览」，
  重新预览不放开任何写入。账本每次落盘前留备份（`.bak` 三代 + 每日快照），损坏时
  原件会被留档。**备份/留档/自动恢复保留**：每次上传前会自动只读核对上次记录，
  证明不了「上次未写入」就拒绝写入；无法判定时界面只给一条警告（可能已写入，先去
  WPS 云端核对）。**界面上的账本重建/抢救入口已移除**，对应 API
  （`wps_ledger_rebuild` / `wps_ledger_salvage`）仍可人工调用；
- 读取按**整张表**分块读全：used range 超过可读上限时整表拒绝写入，绝不拿截断快照当整表；
- **批量执行（v3.6.31 起）**：APK 里一次 `proot + kdocs-cli` 进程可以顺序跑一批命令，
  建计划从「每表各起几次进程」变成「子表信息 / 整表 / 参考格式各一次」，写入阶段的
  多处只读复核也合并成一批。日志同时报「云端调用 N 次（进程 M 次）」：调用次数是平台
  往返（额度/延迟），进程次数才是 App 里每次往返起进程的固定开销。批量能力不可用
  （老 APK / Termux / 测试替身）时自动退回逐条调用，行为与旧版一致；批量中途失败绝不
  自动重放，已发出过的命令按「结果不确定」交人工核对；
- **上传表格对应关系**：「云文档同步」页签里的设置卡片按固定 8 个本地子表逐行搜索
  云端表格并选择，保存「云端表格名称 + file_id」（留空 = 该子表不上传）。上传/预览/补传
  与「闪时送下单」的云端名单读取共用这份映射；每次使用前都会按 `file_id` 核对云端当前
  名称仍与保存名称一致，改名/删除/找不到就拒绝并提示重新搜索选择，不会猜测换表；多个
  本地子表不能指向同一个云端表格。测试模式与测试副本已移除。

完整规则（地址排序表、目标日期口径、首次使用、安全边界、Termux 上的 kdocs-cli 依赖）见
[docs/WPS-SYNC-RULES.md](docs/WPS-SYNC-RULES.md)；总体方案与实施史见
[design/WPS-CLOUD-SYNC-PLAN.md](design/WPS-CLOUD-SYNC-PLAN.md)；
本轮「桌面端对齐」（值原样上传 / 表间独立上传 / D01–D11 修复逐项落点）见
[docs/桌面端对齐-落地说明-2026-10-14.md](docs/桌面端对齐-落地说明-2026-10-14.md)。

**闪时送下单**默认每次「开始下单」（含干跑/预检）前从云端取当天名单（20:00 之后识别次日），
地址是「大西」「小」的人不下单；名单会留档进《闪时送.xlsx》；云端读不到或要下单的人数据
不完整 → **拒绝下单**并点名是哪个单元格。日期口径、地址过滤与拒绝语义见
[design/SSS-云端名单导入.md](design/SSS-云端名单导入.md)。批量下单结束后若有未确认/失败的单，
**直接再运行一次即可补单**（提交前会先做站内对账，已存在的订单不会重复提交；早期版本的
「未决记录阻断 + 管理员解除」已在 3.6.19 下线，历史说明与现状速查见
[docs/SSS-不确定记录处置.md](docs/SSS-不确定记录处置.md)）。只读自检：
`python -m app.main --sss-import-check`。闪时送登录有图形验证码，必须人工输入一次。

对账只用服务端时间窗（目标送达日 ±1 天，1-2 页），不再翻全量历史；下单**出厂 4 路
并发**、读取超时 30 秒、**提交最小间隔 0（关闭节流）**（配置字段 `sss_max_workers` /
`sss_read_timeout_s` / `sss_submit_min_interval_s`，界面暂无入口；需要串行或另行节流时
把 `sss_max_workers` 配成 1、`sss_submit_min_interval_s` 配成非 0 秒，上限分别 20 / 60）。
代价是失败请求兜圈更快，且每次尝试仍消耗一个平台序列号。每轮提交后会打一行「本轮提交 N 单…每单
平均 Y 秒（吞吐 Z 单/秒）；提交最小间隔 X 秒」用于判断平台侧行为。
取舍与实测见 [design/SSS-对账提速与并发.md](design/SSS-对账提速与并发.md)。
部分下单失败、单单重试成功的排查与脱敏诊断说明见
[docs/SSS-下单失败与重试排查.md](docs/SSS-下单失败与重试排查.md)；诊断日志可在应用内
「闪时送更多工具 → 闪时送诊断日志」查看/复制/保存；平台快速驳回（Java 内部异常）
确定未建单，会在**同一单内**按提交节流自动重试（最多 3 次尝试），用尽后仍按
「结果待对账」处理；超时/断连等**结果未知绝不自动重发**。

## 项目结构

```
app/          Python 后端：main.py CLI 入口；core/ 配置与凭据；integrations/ 平台 HTTP 客户端；
              order/ 订单处理；ordering/ 闪时送下单与云端名单；wps/ 云同步；api/ Bridge；web/ HTTP 服务
frontend/     React + TypeScript 前端（构建产物在 frontend/dist/）
android/      Android APK 工程（Chaquopy + WpsRuntime 兼容层）
tests/        pytest 与前端契约测试      scripts/ 运维/构建脚本
docs/         架构说明、契约与处置手册    design/ 历史方案与验证资料（见 design/README.md）
CHANGELOG.md  已发布版本的更新记录
```

依赖方向：`web → api → 领域包（order / ordering / wps）→ core / integrations`，
由 `tests/test_architecture_boundaries.py` 静态约束。

## 开发与测试

```bash
python -m venv .venv && python -m pip install -r requirements.txt
cd frontend && pnpm install && pnpm build && cd ..   # 构建产物在 frontend/dist/
python run.py                                        # 无参数即启动网页服务
.venv/bin/python -m pytest -q                        # 后端全量测试
cd frontend && pnpm test && pnpm lint && pnpm build  # 前端测试/lint/构建
```

前端改动后必须重新 `pnpm build`，否则服务仍在提供旧的构建产物。前端细节（浏览器交互检查、
变异检查、目录说明）见 [frontend/README.md](frontend/README.md)。Termux（Android）上开发不需要
GTK/WebKitGTK，也不需要任何浏览器：

```bash
pkg install python nodejs-lts git proot python-cryptography
python -m venv --system-site-packages .venv && .venv/bin/pip install openpyxl keyring requests
cd frontend && pnpm install && pnpm build
.venv/bin/python run.py
```

## 部署与访问范围

**本服务只接受本机与局域网直连**：手机/主机与访问设备在同一网络里，浏览器直接打开
`http://<主机IP>:8756/?token=<令牌>` 即可。服务用 runit 托管（崩溃自动拉起、开机自动启动），
开机自启依赖 **Termux:Boot**。

- **公网入口已关闭（2026-10-15）**：服务端一旦看到 `CF-Connecting-IP` / `CF-Ray` /
  `X-Forwarded-For` / `X-Forwarded-Proto` 任一请求头，就直接 403 `remote_denied`
  （`/healthz` 除外，探活仍可用），令牌在那里也不生效。原先给公网准备的
  Cloudflare Tunnel 与 Cloudflare Access 因此都成了死路，**隧道可以停掉**
  （`sv down cloudflared` 之类），历史方案见
  [design/公网访问现状与域名阻断.md](design/公网访问现状与域名阻断.md)。
- 纯局域网 HTTP 理论上可被同网段嗅探，令牌可能被旁路；只剩你自己用的场景下这是可接受的。

## 已知限制

- **令牌只对本地/局域网直连有效**：请求经网关（带 `CF-Connecting-IP` / `X-Forwarded-*`）
  进来时一律 403，`?token=` 在那里不会生效；服务自身只提供 HTTP，
- Termux 上云文档同步/闪时送云端名单**硬依赖 `pkg install proot`**：静态链接的 kdocs-cli
  读不到 `/etc/resolv.conf` 与 CA，Android seccomp 还会拦 `faccessat2`；
- `ruff==0.15.22` 在 Android 上没有可安装的包，可用 `pkg install ruff` 代替，
  但版本不同、默认规则集比 CI 更严，以 CI 结果为准；
- 闪时送登录有图形验证码，必须人工输入一次；被阻断的不确定记录不能靠重跑解决。

## 数据与安全

配置、失败快照保存在用户配置目录（Android：App 私有目录；Termux/Linux：`$XDG_CONFIG_HOME`
下的 `yikou-light-food`），Excel 只在用户选择的位置读写（**不再自动创建 `backups/`
副本**：写表走原子替换，中止/失败时不落地任何修改，原文件保持未修改）。请不要把真实
Excel、日志、密码或浏览器缓存提交到 Git。
