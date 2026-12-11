/**
 * 地址记忆的纯展示函数（不依赖 React / DOM，可直接 `node --test`）。
 *
 * 数据来自 `app.order.address_memory.records_for_api()`：同一人 + 相同存柜方式
 * + 相同原始地址再次下单时，订单流程按记忆自动写表、不再弹「地址待确认」。
 * 这些函数只负责把后端字段翻译成界面文字，删除/清空等动作在弹窗组件里调用 API。
 */
import type { AddressMemoryRecord } from './bridge.ts'

/**
 * 存柜方式 → 界面文案。
 *
 * 正常路径直接用后端给的 `mode_label`（与这里的结果一致）；只是当记录缺字段、
 * 或以后后端新增方式时，界面仍然有可读文字，不会显示 `undefined`。
 */
export function modeLabel(mode: string): string {
  const raw = String(mode ?? '').trim()
  if (!raw) return '—'
  if (raw === '存柜') return '存柜'
  if (raw === '楼下') return '寝室楼下'
  return raw
}

/**
 * ISO 时间 → 手机窄屏可读的「MM-DD HH:mm」。
 *
 * 后端写的是本地时间 ISO 秒（如 `2026-12-11T08:59:42`），这里只截取展示需要的
 * 月日时分，不转时区、不做本地化猜测；格式不认识就原样返回，避免显示成
 * “Invalid Date”。空值返回空串（由调用方决定显示占位符）。
 */
export function formatUpdatedAt(iso: string): string {
  const raw = String(iso ?? '').trim()
  if (!raw) return ''
  const matched = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(raw)
  if (!matched) return raw
  return `${matched[2]}-${matched[3]} ${matched[4]}:${matched[5]}`
}

/** 列表摘要，例如「共 3 条」；非数组/空值按 0 条，避免界面显示 NaN。 */
export function memorySummary(records: readonly AddressMemoryRecord[] | null | undefined): string {
  const count = Array.isArray(records) ? records.length : 0
  return `共 ${count} 条`
}

/**
 * 一条记忆的单行描述：「人 · 存柜方式 · 原文 → 点位」。
 *
 * 列表悬停提示与删除二次确认共用，保证两处文案不会漂移。
 */
export function recordLine(
  record: Pick<AddressMemoryRecord, 'person_label' | 'person' | 'mode' | 'raw_address' | 'point'>,
): string {
  const who = String(record.person_label || record.person || '').trim() || '未知'
  const how = modeLabel(record.mode)
  const raw = String(record.raw_address || '').trim() || '—'
  const point = String(record.point || '').trim() || '—'
  return `${who} · ${how} · ${raw} → ${point}`
}
