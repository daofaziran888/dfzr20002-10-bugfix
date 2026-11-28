<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>展位执行链</h2>
        <p class="page-desc">输入展位编号（如 BOOT-A01）查看从规划到交场的完整执行历史</p>
      </div>
    </header>

    <form class="filter-bar" @submit.prevent="queryHistory">
      <label class="filter-item">
        <span>展位编号</span>
        <input
          v-model="boothNo"
          placeholder="输入展位编号，如 BOOT-A01"
          data-testid="booth-input"
        />
      </label>
      <button class="btn primary" data-testid="query-history" type="submit">查询执行历史</button>
    </form>

    <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>

    <div v-if="history" class="history-view">
      <h3>展位：{{ history.booth_no }}</h3>

      <!-- 基本信息 -->
      <section class="info-card">
        <h4>基本信息</h4>
        <dl v-if="history.booth">
          <div v-for="(value, key) in basicInfo" :key="key">
            <dt>{{ key }}</dt>
            <dd>{{ value }}</dd>
          </div>
        </dl>
      </section>

      <!-- 设计方案 -->
      <section v-if="history.design" class="info-card">
        <h4>设计方案</h4>
        <p>设计风格：{{ history.design['设计风格'] }} | 用电负荷：{{ history.design['用电负荷'] }}kW</p>
      </section>

      <!-- 安全巡检 -->
      <section class="info-card">
        <h4>安全巡检状态</h4>
        <p :class="history.current_safety.ok ? 'text-success' : 'text-danger'">
          {{ history.current_safety.ok ? '全部通过' : '存在未通过项' }}
        </p>
        <p v-if="!history.current_safety.ok">
          未通过巡检 {{ history.current_safety.failed_inspections?.length || 0 }} 条
        </p>
      </section>

      <!-- 用电配额 -->
      <section class="info-card">
        <h4>用电配额</h4>
        <p v-if="history.current_electrical?.quota">
          设计负荷 {{ history.current_electrical.quota.design_load }}kW
          | 回路总功率 {{ history.current_electrical.quota.total_circuit_power }}kW
          <span v-if="history.current_electrical.quota.over_draw > 0" class="text-danger">
            （超载 {{ history.current_electrical.quota.over_draw }}kW）
          </span>
        </p>
      </section>

      <!-- 排期冲突 -->
      <section v-if="history.schedule_conflicts?.length" class="info-card">
        <h4>排期冲突</h4>
        <ul>
          <li v-for="(conflict, idx) in history.schedule_conflicts" :key="idx">
            {{ (conflict as Record<string, string>).conflict }}
          </li>
        </ul>
      </section>

      <!-- 执行事件时间线 -->
      <section class="info-card">
        <h4>执行事件（{{ history.event_count }} 条）</h4>
        <div v-if="history.events?.length" class="event-timeline">
          <article
            v-for="event in history.events"
            :key="event.id"
            class="event-item"
          >
            <span class="event-time">{{ formatTime(event.timestamp) }}</span>
            <span class="event-module">[{{ event.module }}]</span>
            <strong class="event-action">{{ event.action }}</strong>
            <span v-if="event.extra?.booth_no" class="event-detail">
              → {{ event.extra.booth_no }}
            </span>
            <span v-if="event.extra?.node_name" class="event-detail">
              {{ event.extra.node_name }}
            </span>
            <span v-if="event.extra?.redeemed_receipt" class="event-detail">
              核销回执 {{ event.extra.redeemed_receipt }}
            </span>
          </article>
        </div>
        <p v-else class="empty-state">暂无执行事件记录</p>
      </section>
    </div>

    <!-- 签收底联核对：按原登记编号还原当时展位、已通过检查点与核销去向 -->
    <section class="info-card receipt-card">
      <h4>签收底联核对</h4>
      <p class="page-desc">输入原签收票登记编号（如 CHEC-0006），核对当时展位、已通过检查点与核销去向</p>
      <form class="filter-bar" @submit.prevent="lookupReceipt">
        <label class="filter-item">
          <span>回执编号</span>
          <input
            v-model="receiptNo"
            placeholder="输入验收回执登记编号"
            data-testid="receipt-input"
          />
        </label>
        <button class="btn primary" data-testid="receipt-query" type="submit">核对底联</button>
      </form>
      <p v-if="receiptError" class="error-text">{{ receiptError }}</p>
      <dl v-if="receipt" class="receipt-detail">
        <div><dt>回执编号</dt><dd>{{ receipt.register_no }}</dd></div>
        <div><dt>当前所属展位</dt><dd>{{ receipt.booth_no }}</dd></div>
        <div><dt>签收时展位</dt><dd>{{ receipt.booth_no_at_signoff || '无签收凭据' }}</dd></div>
        <div><dt>签收时班组</dt><dd>{{ receipt.team_at_signoff || '—' }}</dd></div>
        <div><dt>当时已通过检查点</dt>
          <dd>
            <span v-if="!receipt.passed_safety_points?.length">无记录</span>
            <span v-for="point in receipt.passed_safety_points" :key="point.id" class="point-tag">
              {{ point.register_no }} {{ point.point }}
            </span>
          </dd>
        </div>
        <div><dt>当前状态</dt><dd>{{ receipt.current_status }}</dd></div>
        <div>
          <dt>核销去向</dt>
          <dd :class="receipt.redeemed ? 'text-danger' : 'text-success'">
            {{ receipt.redeemed ? `已被交场单 ${receipt.redeemed_by_handover} 核销` : '未核销，可用于交场' }}
          </dd>
        </div>
      </dl>
    </section>
  </section>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import {
  fetchBoothHistory,
  issueChangeOrder,
  signoffChecklist,
  confirmHandover,
  verifyReceipt,
} from '@/api/exhibition-client'
import type { ExhibitionHistory, ReceiptAudit } from '@/data/exhibition-types'

const boothNo = ref('BOOT-A01')
const history = ref<ExhibitionHistory | null>(null)
const errorMessage = ref('')
const receiptNo = ref('CHEC-0006')
const receipt = ref<ReceiptAudit | null>(null)
const receiptError = ref('')

const basicInfo = computed(() => {
  const booth = history.value?.booth
  if (!booth) return {}
  const info: Record<string, unknown> = {}
  const showFields = ['展位编号', '面积尺寸', '开口方向', '所属区域', '登记编号', '负责人', 'status']
  for (const f of showFields) {
    if (booth[f as string] !== undefined) info[f] = booth[f as string]
  }
  return info
})

function formatTime(ts: number): string {
  const d = new Date(ts * 1000)
  return d.toLocaleString('zh-CN', { hour12: false })
}

async function queryHistory() {
  errorMessage.value = ''
  try {
    history.value = null
    const result = await fetchBoothHistory(boothNo.value)
    history.value = result
  } catch (e) {
    errorMessage.value = e instanceof Error ? e.message : '查询失败'
  }
}

async function lookupReceipt() {
  receiptError.value = ''
  receipt.value = null
  const registerNo = receiptNo.value.trim()
  if (!registerNo) {
    receiptError.value = '请输入回执登记编号'
    return
  }
  try {
    receipt.value = await verifyReceipt(registerNo)
  } catch (e) {
    receiptError.value = e instanceof Error ? e.message : '回执核对失败'
  }
}
</script>

<style scoped>
.history-view { margin-top: 24px; }
.info-card {
  background: #f8f9fa;
  border-radius: 8px;
  padding: 16px;
  margin-bottom: 16px;
}
.info-card h4 { margin: 0 0 8px; color: #333; }
.info-card dl { margin: 0; }
.info-card dt { font-size: 12px; color: #999; }
.info-card dd { margin: 0 0 4px 0; font-size: 14px; }
.event-timeline { display: flex; flex-direction: column; gap: 8px; }
.event-item {
  display: flex; gap: 12px; align-items: center;
  padding: 8px; background: #fff; border-radius: 4px;
  font-size: 13px;
}
.event-time { color: #999; font-size: 12px; min-width: 140px; }
.event-module { color: #666; font-size: 12px; }
.event-action { color: #1890ff; }
.event-detail { color: #52c41a; }
.text-success { color: #52c41a; }
.text-danger { color: #f5222d; }
.receipt-card { margin-top: 24px; }
.receipt-detail { margin: 12px 0 0; }
.receipt-detail > div {
  display: flex;
  gap: 12px;
  padding: 6px 0;
  border-bottom: 1px solid #eee;
}
.receipt-detail dt { min-width: 130px; color: #666; font-size: 13px; }
.receipt-detail dd { margin: 0; font-size: 13px; }
.point-tag {
  display: inline-block;
  margin-right: 8px;
  padding: 2px 8px;
  background: #e6f7ff;
  border-radius: 4px;
  color: #1890ff;
}
</style>