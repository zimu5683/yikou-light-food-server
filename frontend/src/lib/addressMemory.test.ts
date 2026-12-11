/**
 * `lib/addressMemory.ts` 的回归锁。
 *
 * 这些函数写错**不会报错**：存柜方式会显示成英文枚举、更新时间会变成
 * “Invalid Date”、摘要会显示 NaN，界面上不一定看得出来，所以用纯函数 + node:test
 * 直接钉住输入输出，不需要 jsdom 或任何新依赖。
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  formatUpdatedAt,
  memorySummary,
  modeLabel,
  recordLine,
} from './addressMemory.ts'
import type { AddressMemoryRecord } from './bridge.ts'

function makeRecord(overrides: Partial<AddressMemoryRecord> = {}): AddressMemoryRecord {
  return {
    person: '13800000000',
    person_label: '138****0000',
    mode: '存柜',
    mode_label: '存柜',
    raw_address: '浙江农林大学东湖校区 学三',
    point: '学三',
    campus: '东湖',
    updated_at: '2026-12-11T08:59:42',
    hits: 2,
    ...overrides,
  }
}

// ----------------------------------------------------------------------
// modeLabel：存柜方式的中文文案
// ----------------------------------------------------------------------
test('modeLabel 把后端枚举翻译成界面文案', () => {
  assert.equal(modeLabel('存柜'), '存柜')
  assert.equal(modeLabel('楼下'), '寝室楼下')
})

test('modeLabel 对空值/未知值给出可读兜底，不显示 undefined', () => {
  assert.equal(modeLabel(''), '—')
  assert.equal(modeLabel('   '), '—')
  assert.equal(modeLabel(undefined as unknown as string), '—')
  // 后端以后新增方式时原样展示，比显示空白更容易排查。
  assert.equal(modeLabel('外卖柜'), '外卖柜')
  assert.equal(modeLabel(' 存柜 '), '存柜', '两端空白要忽略')
})

// ----------------------------------------------------------------------
// formatUpdatedAt：把 ISO 秒截成窄屏可读的「MM-DD HH:mm」
// ----------------------------------------------------------------------
test('formatUpdatedAt 截取月日时分', () => {
  assert.equal(formatUpdatedAt('2026-12-11T08:59:42'), '12-11 08:59')
  assert.equal(formatUpdatedAt('2026-01-02 03:04:05'), '01-02 03:04', '空格分隔也认')
})

test('formatUpdatedAt 对空值与无法识别的格式不编造时间', () => {
  assert.equal(formatUpdatedAt(''), '')
  assert.equal(formatUpdatedAt('   '), '')
  assert.equal(formatUpdatedAt(undefined as unknown as string), '')
  assert.equal(formatUpdatedAt('昨天'), '昨天', '认不出来就原样返回，不显示 Invalid Date')
  assert.equal(formatUpdatedAt('2026-12-11'), '2026-12-11', '缺时分时原样返回')
})

// ----------------------------------------------------------------------
// memorySummary：列表摘要
// ----------------------------------------------------------------------
test('memorySummary 返回「共 N 条」', () => {
  assert.equal(memorySummary([]), '共 0 条')
  assert.equal(memorySummary([makeRecord()]), '共 1 条')
  assert.equal(memorySummary([makeRecord(), makeRecord({ person: 'name:张三' })]), '共 2 条')
})

test('memorySummary 对缺失数据按 0 条处理，不显示 NaN', () => {
  assert.equal(memorySummary(null), '共 0 条')
  assert.equal(memorySummary(undefined), '共 0 条')
})

// ----------------------------------------------------------------------
// recordLine：列表行与删除确认共用的单行描述
// ----------------------------------------------------------------------
test('recordLine 串起人、存柜方式、原文与点位', () => {
  assert.equal(
    recordLine(makeRecord()),
    '138****0000 · 存柜 · 浙江农林大学东湖校区 学三 → 学三',
  )
})

test('recordLine 缺少展示名时退回身份键，缺失字段用占位符', () => {
  assert.equal(
    recordLine(makeRecord({ person_label: '', person: 'name:张三', mode: '', raw_address: '', point: '' })),
    'name:张三 · — · — → —',
  )
})
