/**
 * 地址记忆管理弹窗（订单处理页「更多 → 地址记忆」）。
 *
 * 背景：同一人 + 相同存柜方式 + 相同原始地址第二次出现时，订单流程不再弹
 * 「地址待确认」，而是按记忆直接写表，省掉每次手填。记忆命中会自动写表；
 * 删掉记录即恢复弹窗。这里只做查看 / 删除 / 清空，命中判定与文件落盘都在
 * `app/order/address_memory.py`。
 *
 * 删除与清空都是改本机 JSON 的写操作：任务运行中后端会以互斥拒绝并返回可读
 * 原因；界面把该原因原样展示，不吞掉、也不自己猜。
 */
import { useCallback, useEffect, useId, useState } from 'react'

import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  api,
  isApiReady,
  type AddressMemoryRecord,
} from '@/lib/bridge'
import { formatUpdatedAt, memorySummary, modeLabel, recordLine } from '@/lib/addressMemory'
import { classifyRequestError } from '@/lib/requestError'

/** 把后端 `ok: false` 的业务结果拼成一句可执行提示（互斥冲突也走这里）。 */
function resultMessage(result: { message?: string; reason?: string; next_action?: string }): string {
  const detail = String(result.message || result.reason || '').trim()
  const next = String(result.next_action || '').trim()
  if (detail && next && !detail.includes(next)) return `${detail}；${next}`
  return detail || next || '操作未完成，请稍后重试'
}

/** 同一条记忆的唯一键：人与方式相同、原始地址相同才算同一条。 */
function sameRecord(left: AddressMemoryRecord, right: AddressMemoryRecord): boolean {
  return left.person === right.person
    && left.mode === right.mode
    && left.raw_address === right.raw_address
}

export function AddressMemoryDialog({ open, onOpenChange }: {
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const [records, setRecords] = useState<AddressMemoryRecord[]>([])
  const [loading, setLoading] = useState(false)
  const [acting, setActing] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  // 二次确认：先点删除 / 清空，再显示确认条，确认后才真的改文件。
  const [pendingDelete, setPendingDelete] = useState<AddressMemoryRecord | null>(null)
  const [clearConfirming, setClearConfirming] = useState(false)
  const confirmId = useId()
  const busy = loading || acting

  const load = useCallback(async () => {
    setPendingDelete(null)
    setClearConfirming(false)
    setError('')
    setNotice('')
    if (!isApiReady()) {
      setError('后端 API 尚未就绪，请稍后重试')
      return
    }
    setLoading(true)
    try {
      const result = await api().address_memory_list()
      if (!result.ok) throw new Error(resultMessage(result))
      setRecords(Array.isArray(result.records) ? result.records : [])
    } catch (err) {
      setError(classifyRequestError(err).detail || '读取地址记忆失败')
      setRecords([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (!open) return
    // 延到下一拍再加载：不在 effect 体内同步 setState（React Compiler 门禁），
    // 也让弹窗先渲染出来再进入读取态；关闭时取消未开始的加载。
    const timer = window.setTimeout(() => { void load() }, 0)
    return () => window.clearTimeout(timer)
  }, [open, load])

  async function deleteOne() {
    const target = pendingDelete
    if (!target) return
    setActing(true)
    setError('')
    setNotice('')
    try {
      const result = await api().address_memory_delete(target.person, target.mode, target.raw_address)
      if (!result.ok) {
        setError(resultMessage(result))
        return
      }
      // 无论后端是否真的删到（可能已被别处删掉），本地都移除这一行，避免继续展示。
      setPendingDelete(null)
      setRecords((prev) => prev.filter((item) => !sameRecord(item, target)))
      setNotice(result.deleted === false
        ? '这条记忆已不存在，列表已更新'
        : '已删除这条记忆，该人下次下单会重新确认地址')
    } catch (err) {
      setError(classifyRequestError(err).detail || '删除地址记忆失败')
    } finally {
      setActing(false)
    }
  }

  async function clearAll() {
    setActing(true)
    setError('')
    setNotice('')
    try {
      const result = await api().address_memory_clear()
      if (!result.ok) {
        setError(resultMessage(result))
        return
      }
      const cleared = Number(result.cleared) || 0
      setClearConfirming(false)
      setRecords([])
      setNotice(cleared > 0
        ? `已清空 ${cleared} 条地址记忆，所有地址都会恢复弹窗确认`
        : '地址记忆已经是空的')
    } catch (err) {
      setError(classifyRequestError(err).detail || '清空地址记忆失败')
    } finally {
      setActing(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!busy) onOpenChange(next) }}>
      <DialogContent className="sm:max-w-lg rounded-lg">
        <DialogHeader>
          <DialogTitle className="font-serif">地址记忆</DialogTitle>
          <DialogDescription>
            同一人、同一存柜方式、同一原始地址再次下单时，会按记忆自动写表、不再弹窗确认。
            记忆命中会自动写表；删掉记录即恢复弹窗。
          </DialogDescription>
        </DialogHeader>

        {error && (
          <p role="alert" className="break-words rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-xs text-destructive">
            {error}
          </p>
        )}

        <p className="text-[11px] text-muted-foreground">
          {memorySummary(records)}
          {loading ? ' · 读取中…' : ' · 只存在本机，不上传云端'}
        </p>

        {loading && records.length === 0 && (
          <p role="status" className="text-xs text-muted-foreground">读取中…</p>
        )}

        {!loading && !error && records.length === 0 && (
          <p className="text-xs text-muted-foreground">
            暂无地址记忆：下单时手动填写并确认过的地址会自动记下来，
            下次同一人、同一存柜方式直接复用。
          </p>
        )}

        {records.length > 0 && (
          <ul className="max-h-[42vh] space-y-2 overflow-y-auto" aria-label="地址记忆列表">
            {records.map((record) => {
              const key = `${record.person}\u0000${record.mode}\u0000${record.raw_address}`
              return (
                <li key={key} className="rounded-md border bg-card px-3 py-2">
                  <div className="flex items-start gap-2">
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <p className="break-words text-xs font-medium">
                        {record.person_label || record.person}
                        <span className="ml-1 font-normal text-muted-foreground">
                          · {record.mode_label || modeLabel(record.mode)}
                        </span>
                      </p>
                      <p className="break-words text-[11px] text-muted-foreground">
                        <span className="text-foreground/80">{record.raw_address || '—'}</span>
                        <span aria-hidden="true"> → </span>
                        <span className="text-foreground">{record.point || '—'}</span>
                        {record.campus ? <span>（{record.campus}）</span> : null}
                      </p>
                      <p className="text-[11px] text-muted-foreground">
                        更新 {formatUpdatedAt(record.updated_at) || '时间未知'}
                        {Number(record.hits) > 0 ? ` · 命中 ${record.hits} 次` : ''}
                      </p>
                    </div>
                    <Button
                      variant="ghost"
                      size="xs"
                      className="shrink-0 text-[11px] text-destructive hover:bg-destructive/10 hover:text-destructive"
                      disabled={busy}
                      aria-label={`删除 ${recordLine(record)} 这条地址记忆`}
                      onClick={() => {
                        setError('')
                        setNotice('')
                        setClearConfirming(false)
                        setPendingDelete(record)
                      }}
                    >
                      删除
                    </Button>
                  </div>
                </li>
              )
            })}
          </ul>
        )}

        {(pendingDelete || clearConfirming) && (
          <div
            role="alertdialog"
            aria-labelledby={confirmId}
            aria-describedby={`${confirmId}-detail`}
            className="space-y-2 rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2"
          >
            <p id={confirmId} className="break-words text-xs font-medium text-destructive">
              {pendingDelete ? '确认删除这条地址记忆？' : '确认清空全部地址记忆？'}
            </p>
            <p id={`${confirmId}-detail`} className="break-words text-[11px] text-muted-foreground">
              {pendingDelete
                ? `删掉后「${recordLine(pendingDelete)}」不再自动写表，该人下次下单会重新弹窗确认。`
                : `清掉全部 ${records.length} 条后，所有地址都会恢复弹窗确认；此操作不可撤销。`}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                variant="ghost"
                className="h-8 text-xs"
                disabled={acting}
                onClick={() => {
                  setPendingDelete(null)
                  setClearConfirming(false)
                }}
              >
                取消
              </Button>
              <Button
                variant="destructive"
                className="h-8 rounded-[6px] text-xs"
                disabled={acting}
                onClick={() => void (pendingDelete ? deleteOne() : clearAll())}
              >
                {acting ? '处理中…' : (pendingDelete ? '确认删除' : '确认清空')}
              </Button>
            </div>
          </div>
        )}

        {notice && (
          <p role="status" className="break-words text-[11px] text-muted-foreground">{notice}</p>
        )}

        <DialogFooter className="flex-wrap gap-2">
          <Button variant="ghost" className="h-9 text-xs" disabled={busy} onClick={() => void load()}>
            {loading ? '读取中…' : '刷新'}
          </Button>
          <Button
            variant="ghost"
            className="h-9 text-xs text-destructive hover:bg-destructive/10 hover:text-destructive"
            disabled={busy || records.length === 0}
            onClick={() => {
              setError('')
              setNotice('')
              setPendingDelete(null)
              setClearConfirming(true)
            }}
          >
            清空全部
          </Button>
          <Button className="h-9 rounded-[6px] text-xs" disabled={busy} onClick={() => onOpenChange(false)}>
            关闭
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
