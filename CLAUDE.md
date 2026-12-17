# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

"一口轻食" is a self-hosted order-processing tool: a Python HTTP backend (`app/`) serving a React 19 + TypeScript + Vite + Tailwind 4 frontend (`frontend/`, built to a single `frontend/dist/index.html`), plus an arm64 Android APK (`android/`) that runs the same Python code via Chaquopy inside a WebView.

Three task modes:
- **订单处理** — login to the admin backend over HTTP, read orders, write a local Excel 排单 sheet.
- **云文档同步** — incremental sync of that Excel sheet to WPS cloud via `kdocs-cli`.
- **闪时送下单** — read the day's roster from Excel or WPS cloud and create booking orders on 闪时送.

Pure HTTP interface mode only. Desktop window (pywebview), Playwright/browser automation, and the old account/password system have been removed. Entry documentation: `README.md`, `docs/ARCHITECTURE.md`, `docs/WPS-SYNC-RULES.md`, `docs/SSS-不确定记录处置.md`. `design/` holds historical plans; paths there may be outdated.

## Commands

Backend (run from repo root; `pytest.ini` sets `pythonpath = .`):

```bash
python -m venv .venv && python -m pip install -r requirements.txt
.venv/bin/python run.py                     # start web server (default 0.0.0.0:8756)
.venv/bin/python run.py --web --port 9000   # --host 127.0.0.1 / --new-token
.venv/bin/python -m pytest -q               # full backend suite
.venv/bin/python -m pytest tests/test_wps_cloud.py -q          # single file
.venv/bin/python -m pytest tests/test_wps_cloud.py -k "batch" -q  # single test/pattern
.venv/bin/python -m ruff check app tests scripts
.venv/bin/python -m compileall -q app tests scripts
.venv/bin/python -m app.main --self-check   # import/encryption smoke test, no network
.venv/bin/python -m app.main --wps-check    # read-only kdocs-cli/auth check
.venv/bin/python -m app.main --sss-import-check  # read-only cloud roster check
```

Frontend (`frontend/README.md` has details):

```bash
cd frontend
pnpm install
pnpm build                  # tsc -b && vite build -> frontend/dist/index.html (required after any frontend change)
pnpm test                   # node --test on src/lib/*.test.ts
pnpm lint                   # oxlint
pnpm check:anchors          # mutation-check.mjs find anchors must match exactly once
node scripts/browser-interaction-check.mjs   # headless Chrome/CDP UI gate; needs pnpm build first
SCENARIO=<name> node scripts/mutation-check.mjs   # one mutation scenario; no SCENARIO = all
```

Android APK (CI: `.github/workflows/android.yml`):

```bash
python scripts/fetch_kdocs_cli.py --platform linux-arm64
python scripts/fetch_android_runtime.py
cd frontend && pnpm build && cd ../android && ./gradlew assembleRelease
```

CI (`tests.yml`) also runs `python scripts/check_workspace_hygiene.py` (tracked files) and `--working-tree`; it rejects tracked `.zcode/*`, `*.xlsx`, `*.jsonl`, `*.log`, `*.bak`, keys, etc. `.pytest_cache`-style dirs are skipped.

## Architecture

Strict downward dependency layers, enforced statically by `tests/test_architecture_boundaries.py` (AST scan — do not add reverse imports):

```
app/web/        HTTP delivery: ThreadingHTTPServer, token auth, gateway 403, routes, static files, host file browser
  -> app/api/   Bridge (frontend's only API surface), event queue, task threads, interaction waits
  -> app/order/ | app/ordering/ | app/wps/   domain packages
  -> app/core/ + app/integrations/           config, credentials, models, HTTP clients (requests)
```

- `app/core/` imports only stdlib/third-party; `app/integrations/` must not import `app.core` or domains; `app/wps/` must not import `app.order`/`app.ordering`/`app.integrations`; domains must not import `api`/`web`; `app/web/` must not import domain packages or `app/integrations/` directly (go through `app.api`).
- `app/main.py` is the CLI entry (`--web`, `--self-check`, `--wps-check`, `--sss-import-check`, `--version`; bare invocation starts the web server). `run.py` delegates to it.
- Frontend calls `POST /api/<method>` (`frontend/src/lib/bridge.ts`); `app/web/server.py` authenticates (token via `X-Yikou-Token` or `?token=`; requests with `CF-Connecting-IP`/`CF-Ray`/`X-Forwarded-*` get 403 except `/healthz`) and dispatches to the same-named public `Bridge` method. Any new publicly callable `Bridge` method becomes an API endpoint automatically; leading-underscore/`attach`-style methods are not exposed.
- Event channel: `Bridge` writes log/status/task/interaction events to a queue; the frontend polls `drain_events(last_sequence, ack_sequence)` with cursor + `event_id` dedupe, and `events:dropped` warns on overflow. Order/闪时送 starts (`start_order` / `start_sss`) spawn worker threads and return immediately; WPS preview/upload/reupload (`wps_preview` / `wps_upload` / `wps_reupload_*`), authorization, and updates execute synchronously in the HTTP request thread while holding an `OperationCoordinator` reservation. Long synchronous uploads still stream log/status events; the phone UI closes the confirm dialog and expands the log sheet before awaiting the upload.
- Config/credentials: `AppConfig` in `app/core/config.py` (atomic persistence, user config dir, `web_token`); passwords use `keyring` on Linux/Termux or Android Keystore (`app/core/credentials.py`).
- Android: `android/` contains the thin Kotlin layer; Gradle stages the root `app/` sources rather than forking them. `app/wps/android_runtime.py` is the sole Python ↔ Kotlin `WpsRuntime` bridge (only active under `YIKOU_APP_MODE=android`). `app/wps/cli.py` swaps `subprocess.run` for `android_runtime.run_cli`/`run_cli_batch`; domain code is unaware of runtime form. `KdocsCli.batch()` runs a batch of kdocs-cli commands in one proot process, with automatic per-command fallback when batch support is absent; a mid-batch failure must never auto-replay.

## Domain invariants you must preserve

- **WPS sync** (`app/wps/`): incremental writes, never whole-sheet overwrite; preview is read-only and repeatable; local ledger `wps_sync_state.json` is the idempotency anchor keyed by person + order + slot, with backups/archival; pre-write read-only verification refuses writes when it cannot prove the previous attempt did not write. Data flow is split into `planner` (reads), `executor` (writes/verification), `reupload` (post-upload missing-cell check), `ledger`, `journal` (intent log), `recovery`/`rebuild`. Values are uploaded verbatim (original cell values, phone as text); date-cell gate refuses the whole sheet on mismatch; per-sheet independence (an uncertain sheet blocks only itself). Test mode substitutes `测试-` copy tables and is off by default. UI recovery/rebuild entries were removed, though `wps_ledger_rebuild` / `wps_ledger_salvage` Bridge methods remain callable.
- **闪时送 ordering** (`app/ordering/`): every run (including dry-run/preflight) reads the day's cloud roster first (after 20:00 targets the next day); incomplete roster data refuses the run. Submit is at-least-once with pre-submit reconciliation; timeouts/disconnects are "result unknown" and must never auto-resend; fast platform rejections may retry in-order within the same order (up to 3 attempts). Re-running after partial failures is the intended recovery path (pre-submit reconciliation skips existing orders). Login requires a manual captcha entry. Address 大西/小 are skipped.
- **Order processing** (`app/order/`): address resolution (`delivery.py`), aliases, and address memory (`address_memory.py`, `address_memory.json`, keyed by person + storage mode + raw address; hit applies the same write path as manual fill; deleting the entry restores the prompt).
- **Frontend contract**: Python bridge return shapes and TS types are cross-checked by `tests/test_frontend_contract.py`. Field renames must update both sides. Frontend behavior assertions live in `frontend/scripts/browser-interaction-check.mjs`; `frontend/scripts/mutation-check.mjs` injects regressions by exact source-text replacement, so every `find:` anchor must keep matching exactly once (`pnpm check:anchors`). Phone layout renders logs as a full-screen `PhoneLogSheet` driven by `frontend/src/lib/useLogReveal.ts` (auto-opens on task start, WPS upload/reupload confirm, and pending address input); tablet/desktop keep logs permanently split.
- **Docs**: `tests/test_doc_references.py` validates Markdown links and backticked repo paths (`docs/`, `design/`, `frontend/`, `scripts/`, `app/`, `tests/`). `design/` is historical; backticked paths there are exempt except its index. Only published versions belong in `CHANGELOG.md`.
- **Version**: keep `app/__init__.py` `__version__` and `android/version.properties` (`versionName`, `versionCode = major*1000000 + minor*10000 + patch*100 + build`) in sync.

## Working conventions

- Files must stay single-responsibility: domain rules in domain packages, not in `app/api/` or `app/web/`; `Bridge` handles protocol/orchestration only.
- External side effects (cloud writes, order submission) must be previewable, read-back verified, and return explicit result states; uncertain outcomes are surfaced for manual reconciliation, never silently retried or treated as success.
- After any frontend change run `pnpm build` so the server serves the new `dist/index.html`; before finishing run the full backend suite (`python -m pytest -q`), ruff, and frontend build/lint/test/check:anchors (plus the browser gate when Chrome is available). `tests/test_doc_references.py` validates Markdown/code path references across tracked and untracked repo files, so keep backticked paths real. `docs/ARCHITECTURE.md` notes known large files (`app/api/bridge.py`, `app/web/server.py`) planned for further split — keep public APIs and tests green when refactoring.
- Never commit real Excel sheets, logs, credentials, or tokens; CI hygiene rejects them.
