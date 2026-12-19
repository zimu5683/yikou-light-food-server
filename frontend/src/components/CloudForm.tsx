/**
 * 云文档同步工作台：准备 → 校验/预览 → 确认 → 执行 → 结果。
 *
 * 接入约束：
 * - wps_preview() 返回 preview_id / created_at / expires_at / tables / stats / blocked / warnings /
 *   target_date / target_tables；
 * - wps_upload(preview_id) 必须传令牌，前端在无有效 token、未授权、预览缺失/过期/本地变化时禁用上传；
 * - 统计只来自结构化字段，不解析 text、不前端自造时间；
 * - 后端上传前复核仍是最终闸门，前端变化检测只是提前作废。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ChevronDown, ChevronRight, Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import { Field, TextInput } from '@/components/fields'
import {
  AdvancedSection,
  Callout,
  ConfirmActionDialog,
  FlowStrip,
  StatusPill,
  SummaryTile,
} from '@/components/WorkspaceUI'
import { useApp } from '@/hooks/appContext'
import { useConfigSave } from '@/hooks/useConfigSave'
import {
  api,
  isApiReady,
  isWebTransport,
  type WpsPreviewResult,
  type WpsSearchItem,
  type WpsStatus,
  type WpsTableTarget,
  type WpsUploadResult,
} from '@/lib/bridge'
import {
  blockedItems,
  previewCounts,
  previewFreshness,
  previewLocalKey,
  previewWarnings,
  uploadGate,
  uploadNextAction,
  type PreviewHandle,
} from '@/lib/preview'
import {
  UNKNOWN_TEXT,
  previewPlanText,
  uploadCountLines,
  uploadCountView,
  uploadHeadline,
  uploadResultStep,
} from '@/lib/resultCounts'
import { SingleFlightGate } from '@/lib/singleFlight'
import {
  previewFailureView,
  uploadFailureView,
  type FailureView,
} from '@/lib/wpsFailure'
import { classifyRequestError } from '@/lib/requestError'
import { splitAddressLines } from '@/lib/format'
import { saveStateView } from '@/lib/saveState'
import type { LogReveal } from '@/lib/useLogReveal'
import { ReuploadPanel } from '@/components/ReuploadPanel'
import { cn } from '@/lib/utils'

/** 地址排序涉及的 8 张子表（顺序与后端 DEFAULT_ADDRESS_ORDER 一致）。 */
const ADDRESS_SHEETS = [
  '东湖中餐',
  '衣锦中餐',
  '医学院中餐',
  '杭电午餐',
  '东湖晚餐',
  '衣锦晚餐',
  '医学院晚餐',
  '杭电晚餐',
] as const

const ADDRESS_PLACEHOLDER = '一行一个地址，从上到下就是排列顺序；留空 = 按地址升序排列'

/** 云端表格映射只接受本地排单表的固定 8 个子表（顺序与后端 WPS_LOCAL_SHEETS 一致）。 */
const LOCAL_SHEETS = ADDRESS_SHEETS

function tableMapFromConfig(
  raw: Record<string, WpsTableTarget> | undefined,
): Record<string, WpsTableTarget> {
  const result: Record<string, WpsTableTarget> = {}
  if (!raw) return result
  for (const sheet of LOCAL_SHEETS) {
    const item = raw[sheet]
    if (!item || (!item.name && !item.file_id)) continue
    result[sheet] = {
      name: item.name || '',
      file_id: item.file_id || '',
      ...(item.drive_id ? { drive_id: item.drive_id } : {}),
    }
  }
  return result
}

function mappingPayload(tables: Record<string, WpsTableTarget>): Record<string, WpsTableTarget | null> {
  const payload: Record<string, WpsTableTarget | null> = {}
  for (const sheet of LOCAL_SHEETS) {
    const item = tables[sheet]
    payload[sheet] = item && item.name && item.file_id ? { ...item } : null
  }
  return payload
}

const addressTextareaClass = cn(
  'mt-1 w-full resize-y rounded-[6px] border border-transparent bg-secondary px-2.5 py-1.5',
  'font-mono text-xs leading-relaxed transition-colors outline-none',
  'placeholder:text-ink-faint focus-visible:border-ring focus-visible:bg-card',
  'focus-visible:ring-[3px] focus-visible:ring-ring/50',
)

type Tone = 'info' | 'success' | 'warning' | 'danger' | 'neutral'

interface Message {
  tone: Tone
  text: string
}

type FlowSteps = Parameters<typeof FlowStrip>[0]['steps']

/**
 * 云同步流程条：闲置态不渲染（与订单/闪时送页签一致），只在真正在跑、
 * 或有待核对/失败需要看进度时才占屏幕。
 *
 * workerAlive / operationView 在这个子组件里取，而不是加进 CloudForm 的解构：
 * 上面那行解构被变异锚点（batch2-duplicate-status-restored）逐字锁定，
 * 在父组件里再声明一次 operationView 会让该变异注入变成重复声明。
 */
function CloudFlowStrip({ steps }: { steps: FlowSteps }) {
  const { workerAlive, operationActive, operationView } = useApp()
  const visible = workerAlive || operationActive || operationView.needsReview || operationView.key === 'error'
  if (!visible) return null
  return <FlowStrip steps={steps} label="云同步流程" />
}

export function CloudForm({ logReveal }: { logReveal?: LogReveal }) {
  const {
    config, hasValidToken, authError, operationActive, reconnect,
  } = useApp()

  const [status, setStatus] = useState<WpsStatus | null>(null)
  const [previewHandle, setPreviewHandle] = useState<PreviewHandle | null>(null)
  const [previewError, setPreviewError] = useState('')
  const [previewFailure, setPreviewFailure] = useState<FailureView | null>(null)
  const [uploadResult, setUploadResult] = useState<WpsUploadResult | null>(null)
  const [networkUnknown, setNetworkUnknown] = useState(false)
  const [message, setMessage] = useState<Message | null>(null)
  const [busy, setBusy] = useState<'' | 'preview' | 'upload' | 'auth' | 'refresh' | 'search'>('')
  const uploadGateRef = useRef(new SingleFlightGate())
  const previewGateRef = useRef(new SingleFlightGate())
  const [enabled, setEnabled] = useState(config?.wps_enabled ?? false)
  const [tables, setTables] = useState<Record<string, WpsTableTarget>>(
    () => tableMapFromConfig(config?.wps_tables),
  )
  const [mappingSearchSheet, setMappingSearchSheet] = useState('')
  const [mappingKeyword, setMappingKeyword] = useState('')
  const [mappingResults, setMappingResults] = useState<WpsSearchItem[]>([])
  const [mappingSearchError, setMappingSearchError] = useState('')
  const [mappingSearched, setMappingSearched] = useState(false)
  const [cliPath, setCliPath] = useState(config?.wps_cli_path ?? '')
  const [marker, setMarker] = useState(config?.wps_marker_enabled ?? true)
  const [sortEnabled, setSortEnabled] = useState(true)
  const [missingDateTables, setMissingDateTables] = useState<string[]>(
    config?.wps_missing_date_fill_tables ?? [...ADDRESS_SHEETS],
  )
  const [addressOrder, setAddressOrder] = useState<Record<string, string[]>>({})
  const [orderDraft, setOrderDraft] = useState<Record<string, string>>({})
  const [advancedOverride, setAdvancedOverride] = useState<boolean | null>(null)
  const [addressOpen, setAddressOpen] = useState(false)
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [detailOpen, setDetailOpen] = useState(false)
  const orderDirty = useRef(false)
  const loaded = useRef(false)

  // 草稿指纹：保存队列和刷新都只认当前草稿版本，刷新回填不能覆盖请求发出后的编辑。
  const draftSignature = useMemo(() => previewLocalKey({
    enabled, cliPath, marker, sortEnabled, addressOrder, missingDateTables, tables,
  }), [addressOrder, cliPath, enabled, marker, missingDateTables, sortEnabled, tables])
  const draftSignatureRef = useRef(draftSignature)
  useEffect(() => {
    draftSignatureRef.current = draftSignature
  }, [draftSignature])
  const hydratedSignatureRef = useRef(draftSignature)

  const saveGetDraftRevisionRef = useRef<() => number>(() => 0)
  const saveGetSavedRevisionRef = useRef<() => number>(() => 0)
  const saveHasUnsavedRef = useRef<() => boolean>(() => false)

  const needSetupNotice = useMemo(() => {
    if (!status) return '正在读取组件与授权状态'
    if (!status.cli_found) return '未找到云同步组件，请展开高级设置检查组件路径'
    if (!status.authenticated) return '尚未完成 WPS 授权，上传被禁用'
    if (!status.excel_path) return '尚未选择本地排单表，请先到「订单处理」选择'
    if (!status.tables.length) return '尚未配置云端表格对应关系，请在下方搜索选择目标表格'
    return ''
  }, [status])

  const refresh = useCallback(async (): Promise<void> => {
    if (!isWebTransport() || !isApiReady()) return
    const startSignature = draftSignatureRef.current
    const startDraftRevision = saveGetDraftRevisionRef.current()
    const startSavedRevision = saveGetSavedRevisionRef.current()
    setBusy((prev) => (prev === '' ? 'refresh' : prev))
    // 只读刷新：wps_status 不触发上传、不解除阻断、不自动重试。
    try {
      const next = await api().wps_status()
      setStatus(next)
      setNetworkUnknown(false)
      // 服务端值只在“没有未落盘草稿、刷新期间没有新编辑、也没有保存刚完成”时回填。
      const canApplyServerValues = draftSignatureRef.current === startSignature
        && !saveHasUnsavedRef.current()
        && saveGetDraftRevisionRef.current() === startDraftRevision
        && saveGetSavedRevisionRef.current() === startSavedRevision
      if (canApplyServerValues) {
        const nextOrder = next.address_order ?? {}
        const nextTables = tableMapFromConfig(Object.fromEntries(
          (next.tables ?? []).map((item) => [item.sheet, {
            name: item.name ?? '',
            file_id: item.file_id,
            ...(item.drive_id ? { drive_id: item.drive_id } : {}),
          }]),
        ))
        const nextSignature = previewLocalKey({
          enabled: next.enabled,
          cliPath: next.cli_path,
          marker: next.marker_enabled,
          sortEnabled: next.sort_enabled,
          addressOrder: nextOrder,
          missingDateTables: next.missing_date_fill_tables ?? [...ADDRESS_SHEETS],
          tables: nextTables,
        })
        hydratedSignatureRef.current = nextSignature
        setSortEnabled(next.sort_enabled)
        setMissingDateTables(next.missing_date_fill_tables ?? [...ADDRESS_SHEETS])
        if (!orderDirty.current) {
          setAddressOrder((prev) => (
            previewLocalKey(prev) === previewLocalKey(nextOrder) ? prev : nextOrder
          ))
        }
        setTables((prev) => (
          previewLocalKey(prev) === previewLocalKey(nextTables) ? prev : nextTables
        ))
        setEnabled(next.enabled)
        setCliPath(next.cli_path)
        setMarker(next.marker_enabled)
      }
    } catch (error) {
      setMessage({ tone: 'danger', text: `状态刷新失败：${classifyRequestError(error).detail}` })
    } finally {
      setBusy((prev) => (prev === 'refresh' ? '' : prev))
    }
  }, [])

  const save = useCallback(async () => {
    if (!isWebTransport() || !isApiReady()) {
      return { ok: false, reason: '后端未连接，配置尚未保存' }
    }
    const result = await api().save_wps_config({
      enabled,
      cli_path: cliPath,
      drive_id: config?.wps_drive_id ?? '',
      marker_enabled: marker,
      sort_enabled: sortEnabled,
      missing_date_fill_tables: missingDateTables,
      address_order: addressOrder,
      tables: mappingPayload(tables),
    })
    // 保存成功后不再自动 refresh：旧刷新可能把此刻之后的新编辑覆盖掉。
    // 状态由本地草稿/保存队列和随后的显式只读刷新负责。
    return result?.ok === false
      ? { ok: false, reason: result.reason || '配置保存失败' }
      : { ok: true }
  }, [enabled, cliPath, marker, sortEnabled, missingDateTables, addressOrder, tables, config])

  const configSave = useConfigSave(save)
  const {
    state: saveState, schedule: scheduleSave, submit: submitSave, retry,
  } = configSave
  useEffect(() => {
    saveGetDraftRevisionRef.current = configSave.getDraftRevision
    saveGetSavedRevisionRef.current = configSave.getSavedRevision
    saveHasUnsavedRef.current = configSave.hasUnsaved
  }, [configSave.getDraftRevision, configSave.getSavedRevision, configSave.hasUnsaved])
  const firstSave = useRef(true)
  useEffect(() => {
    if (firstSave.current) {
      firstSave.current = false
      hydratedSignatureRef.current = draftSignature
      return
    }
    // 服务端刷新回填后的 draftSignature 等于 hydratedSignature，跳过无意义的自动保存。
    if (draftSignature === hydratedSignatureRef.current) return
    scheduleSave()
  }, [draftSignature, scheduleSave])

  useEffect(() => {
    if (loaded.current || !config) return
    loaded.current = true
    setEnabled(config.wps_enabled)
    setTables(tableMapFromConfig(config.wps_tables))
    setCliPath(config.wps_cli_path)
    setMarker(config.wps_marker_enabled)
    setMissingDateTables(config.wps_missing_date_fill_tables ?? [...ADDRESS_SHEETS])
    void refresh()
  }, [config, refresh])

  const currentLocalKey = useMemo(() => previewLocalKey({
    enabled,
    cliPath,
    marker,
    sortEnabled,
    addressOrder,
    missingDateTables,
    targetDate: status?.target_date ?? '',
    // 写入目标/时间窗/驱动等任何配置变化都让预览立即作废（含尚未落盘的映射编辑）。
    targetTables: tables,
    driveId: config?.wps_drive_id ?? '',
    targetHourStart: config?.wps_target_hour_start,
    targetHourEnd: config?.wps_target_hour_end,
    sortDefaults: status?.address_order_defaults ?? {},
  }), [enabled, cliPath, marker, sortEnabled, addressOrder, missingDateTables, tables,
    status?.target_date, status?.address_order_defaults,
    config?.wps_drive_id, config?.wps_target_hour_start, config?.wps_target_hour_end])

  const freshness = previewFreshness(previewHandle, currentLocalKey)
  const preview = previewHandle?.preview ?? null
  const counts = previewCounts(preview)
  const blocked = blockedItems(preview)
  const warnings = previewWarnings(preview)

  const gate = uploadGate({
    hasValidToken,
    wpsEnabled: enabled,
    cliFound: Boolean(status?.cli_found),
    authenticated: Boolean(status?.authenticated),
    busy: busy !== '' || operationActive || networkUnknown,
    handle: previewHandle,
    currentLocalKey,
  })

  const previewDisabled = !enabled || !status?.cli_found || !status?.authenticated
    || operationActive || busy !== ''

  async function onPreview() {
    if (previewDisabled) {
      setPreviewError(!enabled
        ? '云文档同步未启用'
        : !status?.cli_found
          ? '未找到云同步组件，请检查高级设置'
          : !status?.authenticated
            ? '尚未授权云文档，请先完成授权'
            : '已有操作进行中，请等待结束')
      return
    }
    // 单飞：连点「重新预览」时只允许一个预览请求在途，避免第二个请求撞上
    // 服务端的只读互斥占位后 operation_conflict，把刚生成的有效预览覆盖成失败提示。
    const token = previewGateRef.current.begin()
    if (token === null) return
    setBusy('preview')
    setPreviewError('')
    setPreviewFailure(null)
    setUploadResult(null)
    setNetworkUnknown(false)
    setMessage(null)
    try {
      const result: WpsPreviewResult = await api().wps_preview()
      if (!previewGateRef.current.isCurrent(token)) return
      if (result.ok && result.preview_id) {
        // 生成成功后整份替换：旧预览令牌不再使用（服务端留到 TTL 自然过期）。
        setPreviewHandle({ preview: result, localKey: currentLocalKey })
        setMessage({ tone: 'success', text: `预览已生成（${previewPlanText(result)}），请在有效期内核对后确认上传；需要刷新可点「重新预览」` })
      } else {
        // 失败不清掉手上仍有效的旧预览：预览是只读入口，失败不代表旧令牌失效，
        // 让用户还能按上一次的预览继续确认上传。
        const failure = previewFailureView(result)
        setPreviewFailure(failure)
        setPreviewError('')
        setMessage(null)
      }
    } catch (error) {
      // 网络未知：预览是只读入口，结果未知不等于写入；提示重试而不是猜测。
      setPreviewFailure(null)
      setPreviewError(`${classifyRequestError(error).detail}（预览是只读入口，失败不代表写入了任何内容；可重试。）`)
    } finally {
      previewGateRef.current.finish(token)
      setBusy('')
    }
  }

  function requestUpload() {
    if (!gate.ok) {
      setMessage({ tone: 'warning', text: gate.reason })
      return
    }
    setConfirmOpen(true)
  }

  async function performUpload() {
    if (!previewHandle?.preview.preview_id || !gate.ok) return
    // 上传用一次性令牌：连点会在 React 重新渲染（disabled 生效）之前重复进入这里，
    // 必须用单飞闸门挡住，否则第 2/3 次会带着已消费的令牌返回 preview_consumed，
    // 把"已经成功"的结果卡片覆盖成"被拒绝（未写入）"。
    const token = uploadGateRef.current.begin()
    if (token === null) return
    // wps_upload 是同步阻塞接口（长则几分钟）：确认后立刻收起确认弹窗并展开日志，
    // 不把界面锁在 busy 的确认弹窗上。与订单/闪时送任务启动后切到日志的行为一致。
    setConfirmOpen(false)
    logReveal?.openFrom(null)
    setBusy('upload')
    setMessage(null)
    setUploadResult(null)
    try {
      const result = await api().wps_upload(previewHandle.preview.preview_id)
      if (!uploadGateRef.current.isCurrent(token)) return
      setUploadResult(result)
      if (result.code !== 'operation_conflict') setPreviewHandle(null)
      setNetworkUnknown(false)
      // W6：只有明确 success 且行数可核实才允许成功文案；uncertain/partial/blocked/noop 一律按待核对或无需写入展示。
      const headline = uploadHeadline(result)
      if (headline.impliesComplete && headline.tone === 'success') {
        setMessage({ tone: 'success', text: `上传完成（目标日期 ${result.target_date ?? preview?.target_date ?? ''}）` })
      } else {
        const failure = uploadFailureView(result)
        setMessage({
          tone: headline.tone === 'danger' ? 'danger' : 'warning',
          text: failure?.nextStep || headline.nextStep || headline.title,
        })
      }
      await refresh()
    } catch (error) {
      if (!uploadGateRef.current.isCurrent(token)) return
      // 网络未知：不当作失败/成功；保留预览句柄，提示先查权威状态。
      setNetworkUnknown(true)
      setMessage({
        tone: 'warning',
        // 警告只说事实与安全动作：再次上传前服务端会先自动只读核对上次记录，
        // 证明不了「上次未写入」就不会写，所以不需要长兜底流程。
        text: `上传请求结果未知：${classifyRequestError(error).detail}。请先查询权威状态；再次上传前服务端会先只读核对上次记录，证明不了上次未写入就不会写。`,
      })
      void refresh()
    } finally {
      uploadGateRef.current.finish(token)
      setBusy('')
      setConfirmOpen(false)
    }
  }

  function openMappingSearch(sheet: string) {
    const current = tables[sheet]
    setMappingSearchSheet(sheet)
    setMappingKeyword((current?.name || '').replace(/\.[^.]+$/, ''))
    setMappingResults([])
    setMappingSearchError('')
    setMappingSearched(false)
  }

  function closeMappingSearch() {
    setMappingSearchSheet('')
    setMappingKeyword('')
    setMappingResults([])
    setMappingSearchError('')
    setMappingSearched(false)
  }

  async function onSearchMapping() {
    const keyword = mappingKeyword.trim()
    if (!mappingSearchSheet || !keyword || busy !== '' || operationActive) return
    setBusy('search')
    setMappingSearchError('')
    setMappingSearched(false)
    setMappingResults([])
    try {
      const result = await api().wps_search_tables(keyword)
      if (!result.ok) {
        setMappingSearchError(result.reason || '云端表格搜索失败')
      } else {
        setMappingResults(result.items ?? [])
      }
      setMappingSearched(true)
    } catch (error) {
      setMappingSearchError(classifyRequestError(error).detail)
      setMappingSearched(true)
    } finally {
      setBusy('')
    }
  }

  function selectMapping(sheet: string, item: WpsSearchItem) {
    if (!item.name || !item.file_id) return
    setTables((prev) => ({
      ...prev,
      [sheet]: {
        name: item.name,
        file_id: item.file_id,
        ...(item.drive_id ? { drive_id: item.drive_id } : {}),
      },
    }))
    closeMappingSearch()
  }

  function clearMapping(sheet: string) {
    setTables((prev) => {
      const next = { ...prev }
      delete next[sheet]
      return next
    })
    if (mappingSearchSheet === sheet) closeMappingSearch()
  }

  async function onAuthorize() {
    if (busy !== '' || operationActive) return
    setBusy('auth')
    setMessage(null)
    try {
      const result = await api().wps_authorize()
      setMessage({
        tone: result.ok ? 'info' : 'danger',
        text: result.ok ? (result.hint || '已启动授权，请在浏览器中完成确认') : (result.reason || '授权启动失败'),
      })
      await refresh()
    } catch (error) {
      setMessage({ tone: 'danger', text: classifyRequestError(error).detail })
    } finally {
      setBusy('')
    }
  }

  async function onLogout() {
    if (busy !== '' || operationActive) return
    setBusy('auth')
    setMessage(null)
    try {
      const result = await api().wps_logout()
      setMessage({
        tone: result.ok ? 'info' : 'danger',
        text: result.ok ? '已退出 WPS 授权' : (result.reason || '退出授权失败'),
      })
      await refresh()
    } catch (error) {
      setMessage({ tone: 'danger', text: classifyRequestError(error).detail })
    } finally {
      setBusy('')
    }
  }

  function onRestoreOrderDefaults() {
    const next: Record<string, string[]> = {}
    for (const sheet of ADDRESS_SHEETS) {
      const fallback = status?.address_order_defaults?.[sheet] ?? addressOrder[sheet] ?? []
      next[sheet] = [...fallback]
    }
    setAddressOrder(next)
    setOrderDraft({})
    orderDirty.current = true
  }

  const advancedConfigured = Boolean(status?.cli_found && status?.authenticated
    && (status?.tables.length ?? 0) > 0 && status?.excel_path)
  const advancedOpen = advancedOverride ?? !advancedConfigured
  async function refreshAuthority() {
    await reconnect()
    await refresh()
  }

  const primaryLabel = networkUnknown
    ? (operationActive ? '查询操作状态' : '重新确认状态')
    : gate.ok
      ? '确认上传'
      : preview && !freshness.fresh
        ? '重新预览'
        : '生成只读预览'
  const primaryDisabled = networkUnknown ? false : gate.ok ? false : previewDisabled
  const primaryOnClick = networkUnknown || !gate.ok ? () => { void (networkUnknown ? refreshAuthority() : onPreview()) } : requestUpload

  const resultAction = uploadResult ? uploadNextAction(uploadResult) : null

  return (
    <div className="flex min-w-0 min-h-0 flex-1 flex-col">
      <div className="scroll-contain min-h-0 flex-1 overflow-y-auto px-3 pb-4 pt-3 sm:px-5">
        <CloudFlowStrip
          steps={[
            { key: 'prepare', label: '准备', state: 'done' },
            { key: 'preview', label: '预览', state: preview ? 'done' : 'active' },
            { key: 'confirm', label: '确认', state: confirmOpen ? 'active' : gate.ok ? 'todo' : 'todo' },
            { key: 'run', label: '执行', state: busy === 'upload' || operationActive ? 'active' : uploadResult ? 'done' : 'todo' },
            {
              key: 'result',
              label: '结果',
              state: uploadResultStep(uploadResult),
            },
          ]}
        />

        {!hasValidToken && (
          <Callout tone="danger" title="登录令牌无效，云上传已禁用">
            {authError || '请用带有效 ?token= 的完整网址重新打开页面，否则前端与后端都会拒绝上传。'}
          </Callout>
        )}

        {needSetupNotice && (
          <Callout tone="warning" title="先完成云同步准备">
            {needSetupNotice}
            <button type="button" className="mt-1.5 block font-medium text-primary underline" onClick={() => setAdvancedOverride(true)}>
              展开高级设置检查
            </button>
          </Callout>
        )}

        {message && (
          <Callout tone={message.tone} title={message.tone === 'danger' ? '操作未完成' : message.tone === 'warning' ? '需要核对' : undefined}>
            {message.text}
          </Callout>
        )}
        {previewFailure && (
          <FailureCallout view={previewFailure} fallbackTitle="预览失败" />
        )}
        {previewError && !message && <Callout tone="danger" title="预览失败">{previewError}</Callout>}

        <div className="mb-3.5 flex items-center justify-between gap-3 rounded-lg border bg-card px-3 py-2.5">
          <div className="min-w-0">
            <p className="text-[13px] font-medium">启用云文档同步</p>
            <p className="text-[11px] text-muted-foreground">关闭时预览与上传都会被拒绝</p>
          </div>
          <Switch
            checked={enabled}
            // 关/开云同步会让服务端立刻作废所有未使用的预览令牌；这里同步清掉手上那份，
            // 避免开关回到原值后界面误以为旧预览仍然有效。
            onCheckedChange={(next) => {
              if (next !== enabled) setPreviewHandle(null)
              setEnabled(next)
            }}
            disabled={busy !== '' || operationActive}
            aria-label="启用云文档同步"
          />
        </div>

        <div className="mb-3.5 flex flex-wrap items-center gap-2 text-[11px]">
          <StatusPill label={!status ? '状态未知' : !status.cli_found ? '未找到组件' : status.authenticated ? '已授权' : '未授权'} tone={status?.authenticated ? 'success' : 'warning'} />
          <span className="text-muted-foreground">目标日期：<b className="tabular text-foreground">{status?.target_date || '—'}</b></span>
        </div>

        <section className="mb-3.5 rounded-lg border bg-card px-3 py-2.5" aria-label="上传表格对应关系">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-[13px] font-medium">上传表格对应关系</p>
            <span className="text-[11px] text-muted-foreground">
              已设置 {LOCAL_SHEETS.filter((sheet) => Boolean(tables[sheet]?.name && tables[sheet]?.file_id)).length}/{LOCAL_SHEETS.length} 张
            </span>
          </div>
          <p className="mt-0.5 text-[11px] text-muted-foreground">
            本地表格 → WPS 表格：按关键词搜索云端文件并选择；留空表示该本地子表不上传。预览/上传前会核对云端当前名称与 file_id 是否仍一致。
          </p>
          {status?.mapping_error && (
            <p className="mt-1.5 text-[11px] text-destructive">{status.mapping_error}</p>
          )}
          <div className="mt-2 space-y-1.5">
            {LOCAL_SHEETS.map((sheet) => {
              const item = tables[sheet]
              const searching = mappingSearchSheet === sheet
              return (
                <div key={sheet} className="rounded-md border px-2.5 py-1.5" data-wps-mapping={sheet}>
                  <div className="flex min-w-0 flex-wrap items-center gap-2 text-[11px]">
                    <span className="w-20 shrink-0 font-medium text-foreground">{sheet}</span>
                    <span className="shrink-0 text-muted-foreground">→</span>
                    <span className="min-w-0 flex-1 truncate">
                      {item?.name && item?.file_id ? (
                        <>
                          <span className="font-medium text-foreground">{item.name}</span>
                          <span className="ml-1.5 font-mono text-[10px] text-muted-foreground">{item.file_id}</span>
                        </>
                      ) : item?.file_id ? (
                        <span className="text-warning">待重新选择（云端表格名称缺失）</span>
                      ) : (
                        <span className="text-muted-foreground">未选择（不上传）</span>
                      )}
                    </span>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={busy !== '' || operationActive}
                      onClick={() => (searching ? closeMappingSearch() : openMappingSearch(sheet))}
                    >
                      {item ? '更换' : '搜索选择'}
                    </Button>
                    {item && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        disabled={busy !== '' || operationActive}
                        onClick={() => clearMapping(sheet)}
                      >
                        清除
                      </Button>
                    )}
                  </div>
                  {searching && (
                    <div className="mt-2 border-t pt-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <div className="min-w-[180px] flex-1">
                          <TextInput
                            id={`wps-mapping-search-${sheet}`}
                            value={mappingKeyword}
                            onChange={(e) => setMappingKeyword(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter') {
                                e.preventDefault()
                                void onSearchMapping()
                              }
                            }}
                            placeholder="输入云端表格名称关键词，如 东湖午餐"
                            disabled={busy !== '' || operationActive}
                          />
                        </div>
                        <Button
                          type="button"
                          size="sm"
                          disabled={busy !== '' || operationActive || !mappingKeyword.trim()}
                          onClick={() => void onSearchMapping()}
                        >
                          {busy === 'search' ? <Loader2 className="mr-1 size-3.5 animate-spin" /> : null}
                          {busy === 'search' ? '搜索中…' : '搜索'}
                        </Button>
                        <Button type="button" variant="outline" size="sm" onClick={closeMappingSearch}>
                          取消
                        </Button>
                      </div>
                      {mappingSearchError && (
                        <p className="mt-1.5 text-[11px] text-destructive">{mappingSearchError}</p>
                      )}
                      {mappingSearched && !mappingSearchError && mappingResults.length === 0 && (
                        <p className="mt-1.5 text-[11px] text-muted-foreground">没有找到匹配的云端表格，请换个关键词。</p>
                      )}
                      {mappingResults.length > 0 && (
                        <div className="mt-1.5 max-h-48 space-y-1 overflow-auto" role="listbox" aria-label={`${sheet} 可选云端表格`}>
                          {mappingResults.map((result) => (
                            <button
                              key={result.file_id}
                              type="button"
                              className="flex w-full min-w-0 items-center justify-between gap-2 rounded-md border bg-secondary/30 px-2 py-1.5 text-left text-[11px] hover:bg-secondary"
                              onClick={() => selectMapping(sheet, result)}
                            >
                              <span className="min-w-0 truncate font-medium text-foreground">{result.name}</span>
                              <span className="shrink-0 font-mono text-[10px] text-muted-foreground">{result.file_id}</span>
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        </section>

        <AdvancedSection
          id="cloud-advanced"
          title="高级设置与写入目标"
          summary={needSetupNotice || `组件：${status?.cli_path || '自动查找'}；子表：${status?.tables.length ?? 0} 张`}
          open={advancedOpen}
          onOpenChange={setAdvancedOverride}
        >
          <Field label="云同步组件路径" htmlFor="wps-cli-path" helper="留空则自动查找内置组件">
            <TextInput id="wps-cli-path" value={cliPath} onChange={(e) => setCliPath(e.target.value)} placeholder="自动查找" />
          </Field>
          <div className="mb-3.5 flex items-center gap-2 text-[12px] text-muted-foreground">
            <Switch checked={marker} onCheckedChange={setMarker} aria-label="写入协作者通讯记号" disabled={busy !== '' || operationActive} />
            <span>写入协作者通讯记号</span>
          </div>

          <div className="mb-3.5 rounded-lg border px-3 py-2.5">
            <div className="flex items-center justify-between gap-3">
              <div>
                <p className="text-[13px] font-medium">地址排序{sortEnabled ? '（已开启）' : ''}</p>
                <p className="text-[11px] text-muted-foreground">按下方顺序重排云端表；关闭后只增量写入</p>
              </div>
              <Switch checked={sortEnabled} onCheckedChange={setSortEnabled} disabled={busy !== '' || operationActive} aria-label="开启地址排序" />
            </div>
            <button type="button" className="mt-2 flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground" onClick={() => setAddressOpen((v) => !v)}>
              {addressOpen ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
              {addressOpen ? '收起地址顺序' : `展开地址顺序（已指定 ${ADDRESS_SHEETS.filter((s) => (addressOrder[s] ?? []).length > 0).length}/${ADDRESS_SHEETS.length} 张）`}
            </button>
            {addressOpen && (
              <div className="mt-2.5">
                {ADDRESS_SHEETS.map((sheet) => {
                  const items = addressOrder[sheet] ?? []
                  return (
                    <div key={sheet} className="mb-2.5 last:mb-0">
                      <label className="block text-[11px] font-medium" htmlFor={`wps-order-${sheet}`}>
                        {sheet}
                        <span className="ml-1 font-normal text-muted-foreground">{items.length > 0 ? `${items.length} 个地址` : '留空 = 按地址升序'}</span>
                      </label>
                      <textarea
                        id={`wps-order-${sheet}`}
                        rows={3}
                        spellCheck={false}
                        placeholder={ADDRESS_PLACEHOLDER}
                        className={addressTextareaClass}
                        value={orderDraft[sheet] ?? items.join('\n')}
                        onChange={(e) => {
                          const raw = e.target.value
                          setOrderDraft((prev) => ({ ...prev, [sheet]: raw }))
                          setAddressOrder((prev) => ({ ...prev, [sheet]: splitAddressLines(raw) }))
                          orderDirty.current = true
                        }}
                        onBlur={() => setOrderDraft((prev) => {
                          if (!(sheet in prev)) return prev
                          const next = { ...prev }
                          delete next[sheet]
                          return next
                        })}
                      />
                    </div>
                  )
                })}
                <div className="mt-2.5 flex flex-wrap gap-2">
                  <Button variant="outline" size="sm" onClick={onRestoreOrderDefaults}>恢复默认</Button>
                  <Button
                    size="sm"
                    disabled={saveState.phase === 'saving' || saveState.pending}
                    onClick={() => void submitSave()}
                  >
                    立即保存
                  </Button>
                </div>
              </div>
            )}
          </div>

          <div className="mb-3.5 rounded-lg border px-3 py-2.5">
            <p className="text-[13px] font-medium">缺少目标日期列时仍补齐资料</p>
            <p className="mt-0.5 text-[11px] text-muted-foreground">
              云端表没有目标日期列时，勾选的子表仍补齐姓名、地址、电话、类型、餐种、总餐次与公式（已出餐/剩余餐按其它日期列计算），但不写日期 1、也不新建日期列；如需当天送餐，请协作者先在云端补上日期列并标 1。
            </p>
            <div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-4">
              {ADDRESS_SHEETS.map((sheet) => (
                <label key={sheet} className="flex items-center gap-1.5 text-[11px]">
                  <input
                    type="checkbox"
                    checked={missingDateTables.includes(sheet)}
                    disabled={busy !== '' || operationActive}
                    onChange={(e) => {
                      const checked = e.target.checked
                      setMissingDateTables((prev) => {
                        const next = new Set(prev)
                        if (checked) next.add(sheet)
                        else next.delete(sheet)
                        return ADDRESS_SHEETS.filter((name) => next.has(name))
                      })
                    }}
                  />
                  {sheet}
                </label>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" disabled={busy !== '' || operationActive} onClick={() => void refresh()} title="只读刷新：不会上传、不会解除阻断、不会自动重试">
              {busy === 'refresh' ? '刷新中…' : '刷新状态（只读）'}
            </Button>
            <Button variant="outline" size="sm" disabled={busy !== '' || operationActive} onClick={() => void onAuthorize()}>
              {busy === 'auth' ? '处理中…' : '去授权'}
            </Button>
            {status?.authenticated && (
              <Button variant="outline" size="sm" disabled={busy !== '' || operationActive} onClick={() => void onLogout()}>退出授权</Button>
            )}
          </div>
        </AdvancedSection>


        {preview && (
          <StructuredPreview
            preview={preview}
            freshness={freshness}
            counts={counts}
            blocked={blocked}
            warnings={warnings}
            detailOpen={detailOpen}
            onToggleDetail={() => setDetailOpen((v) => !v)}
          />
        )}

        {uploadResult && (
          <ResultCard result={uploadResult} action={resultAction} onAction={() => {
            // 失败后的唯一动作是只读复核：重新预览（不直接重传）。
            if (resultAction?.label === '重新预览') void onPreview()
            else void refreshAuthority()
          }} />
        )}

        {enabled && status?.cli_found && status?.authenticated && (
          <ReuploadPanel disabled={busy !== ''} logReveal={logReveal} />
        )}

      </div>

      <div
        className="shrink-0 border-t bg-background/95 px-3 pt-2.5 backdrop-blur sm:px-5"
        style={{ paddingBottom: 'calc(0.75rem + var(--safe-bottom) + var(--keyboard-inset, 0px))' }}
      >
        <div className="mb-2 flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-[11px]">
          <SaveIndicator state={saveState} onRetry={retry} onSaveNow={() => void submitSave()} />
          {networkUnknown && <span className="font-medium text-warning">上传结果未知，请先查询权威状态</span>}
        </div>
        <div className="flex gap-2">
          {/* 只在主按钮是「确认上传」时提供副动作；预览过期时主按钮本身就是「重新预览」，不再重复。 */}
          {preview && freshness.fresh && (
            <Button
              variant="outline"
              className="h-10 shrink-0 rounded-[8px] text-sm"
              disabled={previewDisabled}
              onClick={() => void onPreview()}
            >
              {busy === 'preview' ? <Loader2 className="mr-1 size-4 animate-spin" /> : null}
              {busy === 'preview' ? '预览中…' : '重新预览'}
            </Button>
          )}
          <Button
            className="btn-serif-primary h-10 flex-1 rounded-[8px] text-sm"
            disabled={primaryDisabled || busy !== ''}
            onClick={primaryOnClick}
          >
            {busy === 'upload' ? <Loader2 className="mr-1 size-4 animate-spin" /> : null}
            {busy === 'upload' ? '上传中…' : primaryLabel}
          </Button>
        </div>
      </div>

      <ConfirmActionDialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        title="确认上传云文档"
        description="服务端会再次只读复核本地文件、目标表与计划指纹；任何变化都会拒绝上传且一个格子都不写。"
        details={preview ? (
          <div className="space-y-2">
            <PreviewHeader preview={preview} />
            <PreviewCounts counts={counts} blocked={blocked} compact />
            {preview.missing_date_fill && (
              <p className="rounded-md border border-warning/40 bg-warning/10 px-2.5 py-2 text-[11px] text-warning">
                {preview.missing_date_fill.message}
              </p>
            )}
          </div>
        ) : null}
        acknowledge="我确认按此次预览结果写入云端，并已核对目标表格与统计"
        confirmLabel="确认上传"
        busy={busy === 'upload'}
        danger
        onConfirm={performUpload}
      />

    </div>
  )
}

function FailureCallout({ view, fallbackTitle }: { view: FailureView; fallbackTitle: string }) {
  return (
    <Callout tone={view.tone} title={view.title || fallbackTitle}>
      <p>{view.detail}</p>
      <p className="mt-1 font-medium text-foreground">下一步：{view.nextStep}</p>
      {view.provenNoWrite && <p className="mt-1 text-muted-foreground">本次没有写入任何云端内容。</p>}
      {view.blockingRetained && <p className="mt-1 text-muted-foreground">本次不会自动重试；在核对清楚之前，程序也不会再写这批云端数据。</p>}
    </Callout>
  )
}

function SaveIndicator({ state, onRetry, onSaveNow }: {
  state: ReturnType<typeof useConfigSave>['state']
  onRetry: () => void
  onSaveNow: () => void
}) {
  const view = saveStateView(state)
  return (
    <span className="inline-flex min-w-0 items-center gap-1">
      <span className={cn(
        'truncate',
        view.tone === 'warn' && 'text-warning',
        view.tone === 'success' && 'text-success',
        view.tone === 'progress' && 'text-primary',
        view.tone === 'muted' && 'text-muted-foreground',
      )}>{view.label}</span>
      {view.canRetry && <button type="button" className="font-medium text-primary underline" onClick={onRetry}>重试保存</button>}
      {!view.canRetry && state.phase === 'dirty' && <button type="button" className="font-medium text-primary underline" onClick={onSaveNow}>立即保存</button>}
    </span>
  )
}

function PreviewHeader({ preview }: { preview: WpsPreviewResult }) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border bg-secondary/40 px-2.5 py-1.5 text-[11px]">
      <span>目标日期：<b className="tabular text-foreground">{preview.target_date || '—'}</b></span>
      <span>写入目标：<b className="text-warning">云端表格</b></span>
      <span>创建于：<b className="tabular">{preview.created_at || '—'}</b></span>
      <span>过期于：<b className="tabular">{preview.expires_at || '—'}</b></span>
    </div>
  )
}

function PreviewCounts({ counts, blocked, compact = false }: {
  counts: ReturnType<typeof previewCounts>
  blocked: ReturnType<typeof blockedItems>
  compact?: boolean
}) {
  if (!counts) return null
  // W6：预览阶段只有**计划**口径，标签必须写“计划”，不能写成“已更新/已完成”。
  const cells = [
    { label: '计划更新', value: counts.update, tone: 'progress' as const },
    { label: '计划新增', value: counts.append, tone: 'success' as const },
    { label: '计划跳过', value: counts.skipped, tone: 'warning' as const },
    { label: '计划不变', value: counts.unchanged, tone: 'neutral' as const },
    { label: '计划阻断', value: counts.blocked, tone: 'danger' as const },
    { label: '计划警告', value: counts.warned, tone: 'warning' as const },
  ]
  return (
    <div>
      <p className="mb-1 text-[11px] text-muted-foreground">
        以下全部是「计划」口径（还没执行）：实际写入行数只在执行后由服务端逐格回读证明，无法证明时显示“{UNKNOWN_TEXT}”。
      </p>
      <div className={cn('grid gap-1.5', compact ? 'grid-cols-3' : 'grid-cols-3 sm:grid-cols-6')}>
        {cells.map((cell) => <SummaryTile key={cell.label} label={cell.label} value={cell.value} tone={cell.tone} />)}
      </div>
      {blocked.length > 0 && (
        <p className="mt-1.5 text-[11px] text-destructive">
          阻断：{blocked.map((item) => `${item.sheet}${item.reason ? `（${item.reason}）` : ''}`).join('；')}
        </p>
      )}
    </div>
  )
}

function StructuredPreview({
  preview, freshness, counts, blocked, warnings, detailOpen, onToggleDetail,
}: {
  preview: WpsPreviewResult
  freshness: ReturnType<typeof previewFreshness>
  counts: ReturnType<typeof previewCounts>
  blocked: ReturnType<typeof blockedItems>
  warnings: string[]
  detailOpen: boolean
  onToggleDetail: () => void
}) {
  return (
    <section className="mb-3.5 rounded-lg border bg-card p-3" aria-label="结构化预览">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-[13px] font-semibold">结构化预览</h3>
        <StatusPill label={freshness.fresh ? '有效' : '已失效'} tone={freshness.fresh ? 'success' : 'warning'} />
      </div>
      <p className="mt-1 text-[11px] text-muted-foreground">{freshness.reason || '预览有效，可确认上传'}</p>
      <div className="mt-2">
        <PreviewHeader preview={preview} />
      </div>
      <div className="mt-2"><PreviewCounts counts={counts} blocked={blocked} /></div>

      {warnings.length > 0 && (
        <details className="mt-2 rounded-md border border-warning/40 bg-warning/10 px-2.5 py-2 text-[11px]" open={false}>
          <summary className="cursor-pointer font-medium text-warning">风险警告 {warnings.length} 条（点击展开，全部保留）</summary>
          <ul className="mt-1.5 list-disc space-y-0.5 pl-4 text-foreground">
            {warnings.map((warning, index) => <li key={`${warning}-${index}`}>{warning}</li>)}
          </ul>
        </details>
      )}

      <div className="mt-2 grid gap-1.5 sm:grid-cols-2">
        {preview.tables.map((table) => (
          <details key={table.sheet} className="rounded-md border bg-secondary/20 px-2.5 py-2 text-[11px]">
            <summary className="cursor-pointer font-medium text-foreground">
              {table.sheet}
              <span className="ml-2 font-normal text-muted-foreground">
                计划更新 {table.counts?.to_update ?? UNKNOWN_TEXT} · 计划新增 {table.counts?.to_append ?? UNKNOWN_TEXT} · 计划跳过 {table.counts?.skipped ?? UNKNOWN_TEXT} · 计划不变 {table.counts?.unchanged ?? UNKNOWN_TEXT}
              </span>
            </summary>
            {table.blocked_reason && <p className="mt-1.5 text-destructive">阻断：{table.blocked_reason}</p>}
            {table.target_missing && (
              <p className="mt-1.5 text-warning">云端无目标日期列：只补齐资料，不写日期 1</p>
            )}
            {table.target_header && (
              <p className="mt-1.5 text-muted-foreground">目标列：{table.target_header}（第 {table.target_col} 列）</p>
            )}
            {table.sort?.enabled && <p className="mt-1 text-muted-foreground">排序：{table.sort.sort_range || '按配置'}，键列 {table.sort.sort_key_col}</p>}
            {table.warnings?.length > 0 && (
              <ul className="mt-1 list-disc space-y-0.5 pl-4 text-warning">
                {table.warnings.map((warning, index) => <li key={`${warning}-${index}`}>{warning}</li>)}
              </ul>
            )}
            {table.changes?.length > 0 && (
              <ul className="mt-1 max-h-44 space-y-0.5 overflow-auto text-muted-foreground">
                {table.changes.map((change, index) => (
                  <li key={`${change.name}-${change.row}-${index}`} className="break-words">
                    {change.kind === 'new' ? '新增' : change.needs_write ? '更新' : '不变'} {change.name || '—'}
                    {change.phone ? `（${change.phone}）` : ''}
                    {change.detail ? `：${change.detail}` : ''}
                    {change.target_missing ? '（无目标日期列：不写日期 1）' : ''}
                  </li>
                ))}
              </ul>
            )}
            {!table.changes?.length && <p className="mt-1 text-muted-foreground">无结构化变更行</p>}
          </details>
        ))}
      </div>

      <button type="button" className="mt-2 text-[11px] font-medium text-primary underline" onClick={onToggleDetail}>
        {detailOpen ? '收起后端全文' : '查看后端全文（默认折叠）'}
      </button>
      {detailOpen && preview.text && (
        <pre className="mt-1.5 max-h-60 overflow-auto whitespace-pre-wrap break-all rounded-md border bg-muted/40 p-2 text-[11px]">{preview.text}</pre>
      )}
    </section>
  )
}

function ResultCard({
  result, action, onAction,
}: {
  result: WpsUploadResult
  action: ReturnType<typeof uploadNextAction> | null
  onAction: () => void
}) {
  // W6：标题/语气只由 uploadHeadline 决定；只有 ok && success 才可能出现“已完成”。
  const headline = uploadHeadline(result)
  const failure = uploadFailureView(result)
  const lines = uploadCountLines(result)
  const counts = uploadCountView(result)
  const tone: Tone = headline.tone === 'success' ? 'success' : headline.tone === 'danger' ? 'danger' : 'neutral'
  // 机器可读的结果语义：浏览器检查直接断言这些属性，不依赖中文措辞是否被别的卡片遮住。
  return (
    <div
      data-wps-result="upload"
      data-result-status={String(result.status || '')}
      data-result-complete={headline.impliesComplete ? 'true' : 'false'}
      data-rows-unknown={counts.rowsUnknown ? 'true' : 'false'}
      data-verified-rows={counts.verifiedRows === null ? 'unknown' : String(counts.verifiedRows)}
      data-proven-no-write={counts.provenNoWrite ? 'true' : 'false'}
    >
    <Callout tone={tone} title={failure?.title || headline.title}>
      <p>{failure?.detail || result.reason || (headline.impliesComplete ? '云端写入完成' : headline.nextStep)}</p>
      {counts.provenNoWrite && (
        <p className="mt-1 text-muted-foreground">本次未写入任何内容（服务端已证明零云端写入）。</p>
      )}
      {!headline.impliesComplete && !counts.provenNoWrite && (
        <p className="mt-1 rounded-md border border-warning/40 bg-warning/10 px-2 py-1.5 text-warning">
          这不是“已完成”：结果没有拿到可核实的成功证据，请不要当作成功展示或据此重传。
        </p>
      )}
      <ul className="mt-1 space-y-0.5 text-muted-foreground">
        {lines.map((line) => (
          <li key={line.label} className={cn('break-words', line.tone === 'warning' && 'text-warning', line.tone === 'success' && 'text-foreground')}>
            <span className="font-medium text-foreground">{line.label}：</span>{line.value}
          </li>
        ))}
      </ul>
      {failure && <p className="mt-1 font-medium text-foreground">下一步：{failure.nextStep}</p>}
      {result.missing_date_fill?.message && (
        <p className="mt-1 rounded-md border border-warning/40 bg-warning/10 px-2 py-1.5 text-[11px] text-warning">
          {result.missing_date_fill.message}
        </p>
      )}
      {failure?.blockingRetained && (
        <p className="mt-1 text-muted-foreground">阻断保持：修复/核对完成前不要重新上传，也不要删除账本或直接重传。</p>
      )}
      {result.failed_sheets?.length ? <p className="mt-1 text-destructive">失败表：{result.failed_sheets.join('、')}</p> : null}
      {action && (
        <button type="button" className="mt-1.5 font-medium text-primary underline" onClick={onAction}>
          {action.label}
        </button>
      )}
    </Callout>
    </div>
  )
}
