<template>
  <section class="gap-board" data-testid="vessel-gap-board" :data-gap-mode="mode">
    <header class="gap-head">
      <div>
        <h3>{{ mode === 'vehicle' ? '待分配船艇缺口回执' : '船艇缺口回执' }}</h3>
        <p class="gap-hint">
          {{ mode === 'vehicle'
            ? '按回执继续办理分配；同一条船在重叠时段只能承诺给一个任务。'
            : '无船巡护先留缺口回执；改班后仍可回查此前的申请和已承诺船号。' }}
        </p>
      </div>
      <div class="gap-filters">
        <label>
          <span>值守班次</span>
          <input v-model="shift" data-testid="gap-shift" placeholder="如：白班" />
        </label>
        <label>
          <span>滩口</span>
          <input v-model="station" data-testid="gap-station" placeholder="按滩口筛选" />
        </label>
        <label class="gap-checkbox">
          <input v-model="onlyShift" type="checkbox" data-testid="gap-only-shift" />
          <span>只看本班</span>
        </label>
        <button class="btn" data-testid="gap-refresh" type="button" @click="refreshQueue">刷新待办</button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text" data-testid="gap-error">{{ errorMessage }}</p>
    <p
      v-if="queueState === 'error'"
      class="gap-muted"
      data-testid="gap-queue-fallback"
    >
      船艇缺口回执暂时读不到，可先点“刷新待办”重试；读取不到不等于没有船。
    </p>
    <p v-if="notice" class="gap-notice" data-testid="gap-notice">{{ notice }}</p>

    <p v-if="queueState === 'loading'" role="status">正在读取船艇缺口回执…</p>
    <p v-else-if="queueState === 'error'" class="error-text" data-testid="gap-queue-error">
      回执读取失败：{{ queueError }}。这不代表该时段没有船。
      <button class="btn" type="button" @click="refreshQueue">重试</button>
    </p>
    <p v-else-if="!queue.length" class="gap-empty" data-testid="gap-queue-empty">
      {{ shift ? `${shift}没有仍等船的任务` : '当前没有仍等船的任务' }}
    </p>

    <div v-else class="gap-list" data-testid="gap-queue">
      <article
        v-for="item in queue"
        :key="item.id"
        class="gap-card"
        :data-testid="`gap-receipt-${item.id}`"
        :data-gap-state="item.state"
      >
        <div class="gap-card-head">
          <strong>{{ item.receipt_no }} · {{ item.dispatch?.任务内容 || `任务 ${item.dispatch_id}` }}</strong>
          <span class="gap-badge" :class="stateClass(item.state)" :data-testid="`gap-state-${item.id}`">
            {{ item.state }}
          </span>
        </div>
        <dl class="gap-meta">
          <div><dt>滩口</dt><dd>{{ item.station || '未填滩口' }}</dd></div>
          <div><dt>申请时段</dt><dd>{{ item.window_display || item.window_text || '—' }}</dd></div>
          <div v-if="item.dispatch?.执行时段"><dt>任务当前时段</dt><dd>{{ item.dispatch.执行时段 }}</dd></div>
          <div><dt>值守班次</dt><dd>{{ item.shift || '未填' }}</dd></div>
          <div><dt>核对次数</dt><dd>{{ item.attempt_count }}</dd></div>
        </dl>
        <p
          v-if="item.window_changed"
          class="gap-warn"
          :data-testid="`gap-changed-${item.id}`"
        >
          任务执行时段已改（现为 {{ item.dispatch_window_display || item.dispatch?.执行时段 }}）；
          这张回执仍按 {{ item.window_display || item.window_text }} 保留申请和船号。
        </p>
        <p class="gap-reason" :data-testid="`gap-reason-${item.id}`">{{ item.reason }}</p>
        <p v-if="item.state === '读取失败'" class="gap-warn" :data-testid="`gap-read-failure-${item.id}`">
          这是船艇数据读取失败，不是该时段无船；请重试核对，不能按空位派船。
        </p>
        <p v-if="item.still_current_shift === false" class="gap-tag" :data-testid="`gap-other-shift-${item.id}`">
          不归当前班次（原为 {{ item.shift || '未填' }}），仍需有人办理
        </p>
        <div class="gap-actions">
          <button class="btn" :data-testid="`gap-check-${item.id}`" type="button" @click="check(item)">
            核对船艇
          </button>
          <button class="btn" :data-testid="`gap-detail-${item.id}`" type="button" @click="openDetail(item.dispatch_id)">
            查看任务回执
          </button>
        </div>
        <div v-if="availability[item.id]" class="gap-availability" :data-testid="`gap-availability-${item.id}`">
          <p class="gap-availability-title">
            核对结果：<strong>{{ availability[item.id].state }}</strong>
            <span class="gap-muted">（{{ availability[item.id].checked_at }}）</span>
          </p>
          <p class="gap-muted">{{ availability[item.id].reason }}</p>
          <div v-if="availability[item.id].candidates.length" class="gap-vessels">
            <button
              v-for="vessel in availability[item.id].candidates"
              :key="vessel.vessel_id"
              class="vessel-chip"
              type="button"
              :data-testid="`gap-assign-${item.id}-${vessel.vessel_id}`"
              @click="assign(item, vessel)"
            >
              承诺 {{ vessel.船艇编号 }} · {{ vessel.船艇类型 }} · {{ vessel.负责人 }}
            </button>
          </div>
          <ul v-if="availability[item.id].unavailable.length" class="gap-vessel-reasons">
            <li v-for="vessel in availability[item.id].unavailable" :key="vessel.vessel_id">
              {{ vessel.船艇编号 }}：{{ vessel.reason }}
            </li>
          </ul>
        </div>
      </article>
    </div>

    <article v-if="detail" class="gap-detail" data-testid="gap-detail">
      <header class="gap-card-head">
        <strong>任务 {{ detail.dispatch.id }}《{{ detail.dispatch.任务内容 }}》</strong>
        <button class="btn ghost" type="button" @click="detail = null">收起</button>
      </header>
      <p class="gap-meta-line">
        任务当前时段：{{ detail.current_window_display || '未填' }}
        <span v-if="detail.current_window_changed" class="gap-badge state-changed" data-testid="gap-window-changed">
          已改班，旧回执保留
        </span>
      </p>
      <p
        v-if="detail.accepted_vessels.length"
        class="gap-accepted"
        data-testid="gap-accepted-vessel"
      >
        已承诺船号：
        <span v-for="vessel in detail.accepted_vessels" :key="vessel.receipt_no" class="gap-accepted-item">
          {{ vessel.vessel_no }}（{{ vessel.window_start }} 至 {{ vessel.window_end }}，
          回执 {{ vessel.receipt_no }}）
        </span>
        本次出发按原承诺时段执行；任务改班后仍可回查。
      </p>
      <p v-else-if="detail.still_waiting" class="gap-warn" data-testid="gap-still-waiting">
        仍在等船，巡护船艇可按缺口回执继续办理。
      </p>

      <h4>此前申请与缺口回执</h4>
      <ul class="gap-history">
        <li
          v-for="receipt in detail.receipts"
          :key="receipt.id"
          :data-testid="`gap-history-${receipt.id}`"
        >
          <div class="gap-history-head">
            <strong>{{ receipt.receipt_no }}</strong>
            <span class="gap-badge" :class="stateClass(receipt.state)">{{ receipt.state }}</span>
            <span v-if="receipt.window_changed" class="gap-tag">申请时段已改</span>
            <span v-if="receipt.still_current_shift === false" class="gap-tag">非当班</span>
          </div>
          <p>申请时段：{{ receipt.window_display || receipt.window_text || '—' }}</p>
          <p>原因：{{ receipt.reason }}</p>
          <p v-if="receipt.vessel_no" class="gap-accepted">
            已承诺 {{ receipt.vessel_no }}，时段
            {{ receipt.accepted_window_start }} 至 {{ receipt.accepted_window_end }}
          </p>
          <p class="gap-muted">
            原缺口现状：{{ receipt.availability.state }} —— {{ receipt.availability.reason }}
          </p>
        </li>
        <li v-if="!detail.receipts.length" class="gap-muted">这条任务还没有申请过船艇缺口回执。</li>
      </ul>

      <h4>已正式承诺的船号</h4>
      <ul class="gap-history" data-testid="gap-commitments">
        <li v-for="commitment in detail.commitments" :key="commitment.id">
          {{ commitment.vessel_no || '船号缺失' }} ·
          承诺时段 {{ commitment.window_display || commitment.original_window || '—' }}
          <span v-if="commitment.original_window" class="gap-muted">（提交时申请：{{ commitment.original_window }}）</span>
        </li>
        <li v-if="!detail.commitments.length" class="gap-muted">尚未正式承诺船号。</li>
      </ul>
    </article>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'

import {
  assignVesselGap,
  checkVesselGap,
  fetchDispatchGap,
  fetchGapQueue,
  fetchVesselAvailability,
  type DispatchGapDetail,
  type GapAvailability,
  type GapReceipt,
  type GapVessel,
} from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

type QueueItem = GapReceipt & { dispatch?: EntryRow }

const props = defineProps<{ mode: 'dispatch' | 'vehicle' }>()
const emit = defineEmits<{ (event: 'refresh'): void }>()

const shift = ref('')
const station = ref('')
const onlyShift = ref(false)
const queue = ref<QueueItem[]>([])
const queueState = ref<'loading' | 'ready' | 'error'>('loading')
const queueError = ref('')
const availability = ref<Record<number, GapAvailability>>({})
const detail = ref<DispatchGapDetail | null>(null)
const errorMessage = ref('')
const notice = ref('')
const busy = ref(false)

const activeShift = computed(() => shift.value.trim())

function stateClass(state: string) {
  return {
    'state-pending': state === '暂时没有结果' || state === '待确认船号',
    'state-failure': state === '读取失败',
    'state-empty': state === '无可用船',
    'state-conflict': state === '船号冲突',
    'state-done': state === '已落实船艇',
    'state-returned': state === '已退回',
    'state-changed': state === '已改班',
  }
}

async function refreshQueue() {
  queueState.value = 'loading'
  queueError.value = ''
  try {
    const result = await fetchGapQueue(
      activeShift.value || undefined,
      station.value.trim() || undefined,
      onlyShift.value,
    )
    queue.value = result.items
    queueState.value = 'ready'
  } catch (error) {
    queueState.value = 'error'
    queueError.value = error instanceof Error ? error.message : '未知错误'
  }
}

async function check(item: QueueItem) {
  if (busy.value) return
  busy.value = true
  errorMessage.value = ''
  notice.value = ''
  try {
    const result = await checkVesselGap(item.id)
    notice.value = result.message
    await loadAvailability(item)
    await refreshQueue()
    emit('refresh')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '核对失败'
  } finally {
    busy.value = false
  }
}

async function loadAvailability(item: QueueItem) {
  try {
    availability.value = {
      ...availability.value,
      [item.id]: await fetchVesselAvailability(item.dispatch_id, item.window_text, item.station),
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '船艇可用性读取失败'
  }
}

async function assign(item: QueueItem, vessel: GapVessel) {
  if (busy.value) return
  busy.value = true
  errorMessage.value = ''
  notice.value = ''
  try {
    const result = await assignVesselGap(item.id, {
      vessel_id: vessel.vessel_id,
      operator: item.operator,
      shift: activeShift.value,
    })
    notice.value = result.message
    if (!result.ok) errorMessage.value = result.message
    await loadAvailability(item)
    await refreshQueue()
    if (detail.value && detail.value.dispatch.id === item.dispatch_id) {
      await openDetail(item.dispatch_id)
    }
    emit('refresh')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '船号承诺失败'
  } finally {
    busy.value = false
  }
}

async function openDetail(dispatchId: number) {
  errorMessage.value = ''
  try {
    detail.value = await fetchDispatchGap(dispatchId, activeShift.value || undefined)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '任务回执读取失败'
  }
}

async function refreshAll() {
  await refreshQueue()
  if (detail.value) await openDetail(detail.value.dispatch.id)
}

watch([activeShift, onlyShift], () => {
  availability.value = {}
  void refreshQueue()
})

onMounted(refreshQueue)

defineExpose({ refreshAll, openDetail })
</script>

<style scoped>
.gap-board {
  margin: 16px 0;
  padding: 16px;
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
}
.gap-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 12px;
  align-items: flex-start;
}
.gap-head h3 {
  margin: 0 0 4px;
  font-size: 17px;
}
.gap-head h4 {
  margin: 14px 0 6px;
  font-size: 14px;
}
.gap-hint,
.gap-muted {
  color: var(--muted);
  font-size: 12px;
  margin: 2px 0;
}
.gap-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: flex-end;
}
.gap-filters label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}
.gap-filters label.gap-checkbox {
  flex-direction: row;
  align-items: center;
  gap: 6px;
  padding-bottom: 9px;
}
.gap-filters input {
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 7px 8px;
  min-width: 110px;
}
.gap-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 12px;
}
.gap-card {
  border: 1px solid var(--border);
  border-left: 4px solid #94a3b8;
  border-radius: 8px;
  padding: 12px;
}
.gap-card[data-gap-state='读取失败'] { border-left-color: #b42318; }
.gap-card[data-gap-state='无可用船'] { border-left-color: #b45309; }
.gap-card[data-gap-state='船号冲突'] { border-left-color: #b45309; }
.gap-card[data-gap-state='已落实船艇'] { border-left-color: #15803d; }
.gap-card-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px;
  align-items: center;
}
.gap-badge {
  display: inline-block;
  border-radius: 999px;
  padding: 2px 10px;
  font-size: 12px;
  background: #e2e8f0;
  color: #334155;
}
.gap-badge.state-pending { background: #fef3c7; color: #92400e; }
.gap-badge.state-failure { background: #fee4e2; color: #b42318; }
.gap-badge.state-empty { background: #ffedd5; color: #9a3412; }
.gap-badge.state-conflict { background: #ffedd5; color: #9a3412; }
.gap-badge.state-done { background: #dcfce7; color: #166534; }
.gap-badge.state-returned { background: #e2e8f0; color: #475569; }
.gap-badge.state-changed { background: #dbeafe; color: #1d4ed8; }
.gap-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 18px;
  margin: 8px 0;
}
.gap-meta div {
  display: flex;
  gap: 6px;
  font-size: 13px;
}
.gap-meta dt { color: var(--muted); }
.gap-meta dd { margin: 0; }
.gap-reason { margin: 6px 0; font-size: 13px; }
.gap-warn {
  margin: 6px 0;
  padding: 8px 10px;
  background: #fff7ed;
  border-radius: 6px;
  color: #9a3412;
  font-size: 13px;
}
.gap-notice {
  margin: 8px 0;
  padding: 8px 10px;
  background: #ecfdf3;
  border-radius: 6px;
  color: #166534;
  font-size: 13px;
}
.gap-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}
.gap-availability {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--border);
}
.gap-availability-title { margin: 0 0 4px; font-size: 13px; }
.gap-vessels {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}
.vessel-chip {
  border: 1px solid #8fae9c;
  background: #f0f7f1;
  border-radius: 999px;
  padding: 8px 12px;
  font-size: 13px;
  cursor: pointer;
}
.vessel-chip:hover { background: #e0efe4; }
.gap-vessel-reasons {
  margin: 8px 0 0;
  padding-left: 18px;
  color: var(--muted);
  font-size: 12px;
}
.gap-detail {
  margin-top: 14px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: #fafbfc;
}
.gap-meta-line { font-size: 13px; margin: 6px 0; }
.gap-accepted { color: #166534; font-size: 13px; margin: 4px 0; }
.gap-accepted-item { display: inline-block; margin-right: 8px; }
.gap-history {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
}
.gap-history li { margin-bottom: 8px; }
.gap-history-head { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.gap-tag {
  font-size: 11px;
  background: #e0e7ff;
  color: #3730a3;
  border-radius: 4px;
  padding: 1px 6px;
}
.gap-empty { color: var(--muted); font-size: 13px; margin-top: 12px; }
@media (max-width: 720px) {
  .gap-board { padding: 12px; }
  .gap-filters { width: 100%; }
  .gap-filters label { flex: 1 1 120px; }
  .gap-filters input { width: 100%; min-width: 0; }
}
</style>
