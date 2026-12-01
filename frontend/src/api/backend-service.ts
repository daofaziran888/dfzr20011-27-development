import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

export type GapVessel = {
  vessel_id: number
  船艇编号: string
  船艇类型: string
  负责人: string
  出航状态: string
  reason?: string
}

export type GapReceipt = {
  id: number
  receipt_no: string
  dispatch_id: number
  station: string
  window_text: string
  window_display: string
  window_start: string | null
  window_end: string | null
  state: string
  reason: string
  vessel_id: number | null
  vessel_no: string
  accepted_window_start: string | null
  accepted_window_end: string | null
  operator: string
  shift: string
  attempt_count: number
  still_waiting: boolean
  still_current_shift: boolean | null
  window_changed: boolean | null
  dispatch_window_text?: string
  dispatch_window_display?: string
}

export type GapAvailability = {
  state: string
  reason: string
  window_text: string
  window_display: string
  candidates: GapVessel[]
  unavailable: GapVessel[]
  checked_at: string
}

export type GapCommitment = {
  id: number
  dispatch_id: number
  vessel_id: number | null
  vessel_no: string
  commit_type: string
  window_display: string
  original_window: string
  note: string
}

export type DispatchGapDetail = {
  dispatch: EntryRow
  current_window_text: string
  current_window_display: string
  current_window_changed: boolean
  current_shift: string | null
  receipts: (GapReceipt & { availability: GapAvailability; gap_still_open: boolean; dispatch?: EntryRow })[]
  commitments: GapCommitment[]
  still_waiting: boolean
  accepted_vessel_no: string
  accepted_vessels: {
    vessel_no: string
    window_start: string | null
    window_end: string | null
    receipt_no: string
    window_changed: boolean | null
  }[]
}

async function readGapResponse(response: Response): Promise<any> {
  const payload = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = payload?.detail ?? payload?.message ?? '船艇缺口回执读取失败'
    throw new Error(String(detail))
  }
  return payload
}

export async function createVesselGap(
  dispatchId: number,
  params: { station?: string; window?: string; operator?: string; shift?: string } = {},
): Promise<ActionResult & { entry: GapReceipt | null }> {
  const query = new URLSearchParams()
  if (params.station) query.set('station', params.station)
  if (params.window) query.set('window', params.window)
  if (params.operator) query.set('operator', params.operator)
  if (params.shift) query.set('shift', params.shift)
  const response = await request(`/api/dispatch/${dispatchId}/vessel-gap?${query}`, {
    method: 'POST',
  })
  return await readGapResponse(response)
}

export async function fetchDispatchGap(
  dispatchId: number,
  shift?: string,
): Promise<DispatchGapDetail> {
  const query = new URLSearchParams()
  if (shift) query.set('shift', shift)
  const response = await request(`/api/dispatch/${dispatchId}/vessel-gap?${query}`)
  return await readGapResponse(response)
}

export async function fetchVesselAvailability(
  dispatchId: number,
  window?: string,
  station = '',
): Promise<GapAvailability> {
  const query = new URLSearchParams()
  if (window) query.set('window', window)
  if (station) query.set('station', station)
  const response = await request(`/api/dispatch/${dispatchId}/vessel-availability?${query}`)
  return await readGapResponse(response)
}

export async function fetchGapQueue(
  shift?: string,
  station?: string,
  onlyShift = false,
): Promise<{ items: (GapReceipt & { dispatch?: EntryRow })[]; total: number }> {
  const query = new URLSearchParams()
  if (shift) query.set('shift', shift)
  if (station) query.set('station', station)
  if (onlyShift) query.set('only_shift', 'true')
  const response = await request(`/api/vessel-gap/queue?${query}`)
  return await readGapResponse(response)
}

export async function checkVesselGap(
  receiptId: number,
): Promise<ActionResult & { entry: GapReceipt | null }> {
  const response = await request(`/api/vessel-gap/${receiptId}/check`, { method: 'POST' })
  return await readGapResponse(response)
}

export async function assignVesselGap(
  receiptId: number,
  payload: { vessel_id?: number; vessel_no?: string; operator?: string; shift?: string },
): Promise<ActionResult & { entry: GapReceipt | null }> {
  const response = await request(`/api/vessel-gap/${receiptId}/assign`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  return await readGapResponse(response)
}
