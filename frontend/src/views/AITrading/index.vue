<template>
  <div class="ai-trading-page">
    <div class="page-header">
      <div>
        <h2>AI 模拟交易追踪</h2>
        <p class="subtitle">
          添加股票后，系统每天 <strong>UTC 01:00</strong> 自动分析并按结论下单；订单次日生效，
          以次日最高/最低价判断是否成交，成交后更新该股票的独立模拟账户。
        </p>
      </div>
      <div class="header-actions">
        <el-button :loading="loading || backtestLoading" @click="loadAll">刷新</el-button>
        <el-button type="primary" @click="openAddDialog">添加追踪股票</el-button>
      </div>
    </div>

    <el-table :data="tracks" v-loading="loading" style="width: 100%" empty-text="暂无追踪，点击右上角添加">
      <el-table-column label="股票" min-width="140">
        <template #default="{ row }">
          <div class="stock-cell">
            <span class="stock-code">{{ row.code }}</span>
            <el-tag size="small" effect="plain">{{ row.market }}</el-tag>
          </div>
          <div class="stock-name">{{ row.name }}</div>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="90">
        <template #default="{ row }">
          <el-tag :type="row.status === 'active' ? 'success' : 'info'" size="small">
            {{ row.status === 'active' ? '运行中' : '已暂停' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="持仓" width="140">
        <template #default="{ row }">
          <span v-if="row.equity && row.equity.position_quantity !== 0">
            {{ row.equity.position_quantity > 0 ? '多仓' : '空仓' }}
            {{ Math.abs(row.equity.position_quantity) }} @ {{ fmt(row.equity.avg_cost) }}
          </span>
          <span v-else class="muted">无持仓</span>
          <el-tag v-if="row.allow_short" size="small" type="warning" effect="plain">可做空</el-tag>
          <el-tag size="small" effect="plain">{{ decisionBiasText(row.decision_bias) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="现金" width="130">
        <template #default="{ row }">{{ fmt(row.equity?.cash) }} {{ row.currency }}</template>
      </el-table-column>
      <el-table-column label="总权益" width="140">
        <template #default="{ row }">
          <div>{{ fmt(row.equity?.equity) }} {{ row.currency }}</div>
          <div :class="['ret', (row.equity?.total_return_pct ?? 0) >= 0 ? 'up' : 'down']">
            {{ (row.equity?.total_return_pct ?? 0) >= 0 ? '+' : '' }}{{ fmt(row.equity?.total_return_pct) }}%
          </div>
        </template>
      </el-table-column>
      <el-table-column label="已实现盈亏" width="130">
        <template #default="{ row }">
          <span :class="['ret', (row.equity?.realized_pnl ?? 0) >= 0 ? 'up' : 'down']">
            {{ fmt(row.equity?.realized_pnl) }}
          </span>
        </template>
      </el-table-column>
      <el-table-column label="最近分析日" width="120">
        <template #default="{ row }">{{ row.last_run_date || '—' }}</template>
      </el-table-column>
      <el-table-column label="操作" width="350" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="openDetail(row)">详情</el-button>
          <el-button size="small" @click="openSettings(row)">策略</el-button>
          <el-button size="small" type="primary" @click="runNow(row)">立即运行</el-button>
          <el-button
            size="small"
            :type="row.status === 'active' ? 'warning' : 'success'"
            @click="toggleStatus(row)"
          >{{ row.status === 'active' ? '暂停' : '启用' }}</el-button>
          <el-button size="small" type="danger" @click="removeTrack(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <div class="section-header">
      <div>
        <h3>历史回测</h3>
        <p>每次回测均为一次性任务；结束日期创建后固定，不会在新的一天继续追加分析。</p>
      </div>
      <el-button type="primary" @click="openBacktestDialog">新建回测</el-button>
    </div>

    <el-table
      :data="backtests"
      v-loading="backtestLoading"
      style="width: 100%"
      empty-text="暂无回测记录"
    >
      <el-table-column prop="code" label="股票" width="110" />
      <el-table-column label="固定区间" min-width="210">
        <template #default="{ row }">
          {{ row.window_start || `结束日前 ${row.days} 天` }} → {{ row.window_end || row.end_date }}
          <el-tag v-if="row.allow_short" size="small" type="warning" effect="plain">可做空</el-tag>
          <el-tag size="small" effect="plain">{{ decisionBiasText(row.decision_bias) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="状态/进度" width="180">
        <template #default="{ row }">
          <el-tag size="small" :type="backtestStatusType(row.status)">
            {{ backtestStatusText(row.status) }}
          </el-tag>
          <span class="progress-text">{{ row.progress || 0 }}/{{ row.total_days || '?' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="最终权益" width="150">
        <template #default="{ row }">
          {{ row.result ? `${fmt(row.result.final_equity)} ${row.currency}` : '—' }}
        </template>
      </el-table-column>
      <el-table-column label="回报" width="110">
        <template #default="{ row }">
          <span
            v-if="row.result"
            :class="['ret', row.result.total_return_pct >= 0 ? 'up' : 'down']"
          >
            {{ row.result.total_return_pct >= 0 ? '+' : '' }}{{ fmt(row.result.total_return_pct) }}%
          </span>
          <span v-else>—</span>
        </template>
      </el-table-column>
      <el-table-column label="结果统计" min-width="230">
        <template #default="{ row }">
          <span v-if="row.result">
            成交 {{ row.result.summary.filled }} · 作废 {{ row.result.summary.expired }}
            · 未下单 {{ row.result.summary.no_order }} · 错误 {{ row.result.summary.errors }}
          </span>
          <span v-else-if="row.error" class="ret down">{{ row.error }}</span>
          <span v-else class="muted">等待完成</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="90" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="openBacktestDetail(row)">详情</el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 添加对话框 -->
    <el-dialog v-model="addVisible" title="添加追踪股票" width="520px">
      <el-form :model="addForm" label-width="120px">
        <el-form-item label="股票代码" required>
          <el-input v-model="addForm.code" placeholder="美股如 AAPL；港股如 0700.HK；A股如 000001" />
        </el-form-item>
        <el-form-item label="允许做空">
          <el-switch v-model="addForm.allow_short" />
          <span class="hint">开启后，AI 的卖出决策可在无多仓时开立空头，买入决策会回补空头</span>
        </el-form-item>
        <el-form-item label="决策倾向">
          <el-select v-model="addForm.decision_bias" style="width: 100%">
            <el-option label="保守（证据不足时偏持有）" value="conservative" />
            <el-option label="均衡（默认）" value="balanced" />
            <el-option label="积极（减少持有、提高交易频率）" value="active" />
            <el-option label="偏多（证据允许时优先买入）" value="bullish" />
            <el-option label="偏空（允许做空时优先卖出）" value="bearish" />
          </el-select>
        </el-form-item>
        <el-form-item label="分析深度">
          <el-select v-model="addForm.research_depth" style="width: 100%">
            <el-option label="快速（推荐，最快）" value="快速" />
            <el-option label="基础" value="基础" />
            <el-option label="标准" value="标准" />
            <el-option label="深度" value="深度" />
            <el-option label="全面" value="全面" />
          </el-select>
        </el-form-item>
        <el-form-item label="下单价格">
          <el-select v-model="addForm.price_mode" style="width: 100%">
            <el-option label="收盘价（分析当日收盘价）" value="close" />
            <el-option label="均价（当日最高最低均值）" value="avg" />
            <el-option label="AI 目标价" value="target" />
          </el-select>
        </el-form-item>
        <el-form-item label="资金/持仓比例">
          <el-slider v-model="addForm.position_pct" :min="0.1" :max="1" :step="0.1" show-stops />
          <span class="hint">每次买入使用 {{ Math.round((addForm.position_pct || 1) * 100) }}% 可用现金；卖出同比例减仓</span>
        </el-form-item>
        <el-form-item label="初始资金">
          <el-input-number v-model="addForm.initial_cash" :min="0" :step="10000" controls-position="right" />
          <span class="hint">留空则按市场默认（美股 10 万美元 / A股·港股 100 万）</span>
        </el-form-item>
        <el-form-item label="初始持仓">
          <el-input-number v-model="addForm.initial_position_qty" :min="0" :step="100" controls-position="right" />
          <span class="hint">初始持有股数，留空为 0（A股按 100 股整手）</span>
        </el-form-item>
        <el-form-item label="持仓成本价">
          <el-input-number v-model="addForm.initial_position_cost" :min="0" :step="1" :precision="2" controls-position="right" />
          <span class="hint">留空则用最近收盘价作为初始成本</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="addVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitAdd">添加</el-button>
      </template>
    </el-dialog>

    <!-- 追踪策略设置 -->
    <el-dialog v-model="settingsVisible" :title="`策略设置 - ${settingsTrack?.code || ''}`" width="480px">
      <el-form :model="settingsForm" label-width="100px">
        <el-form-item label="允许做空">
          <el-switch v-model="settingsForm.allow_short" />
          <span class="hint">SELL 可开空，BUY 可回补</span>
        </el-form-item>
        <el-form-item label="决策倾向">
          <el-select v-model="settingsForm.decision_bias" style="width: 100%">
            <el-option label="保守（证据不足时偏持有）" value="conservative" />
            <el-option label="均衡（默认）" value="balanced" />
            <el-option label="积极（减少持有、提高交易频率）" value="active" />
            <el-option label="偏多（证据允许时优先买入）" value="bullish" />
            <el-option label="偏空（允许做空时优先卖出）" value="bearish" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="settingsVisible = false">取消</el-button>
        <el-button type="primary" :loading="settingsSaving" @click="saveSettings">保存</el-button>
      </template>
    </el-dialog>

    <!-- 新建回测 -->
    <el-dialog v-model="backtestCreateVisible" title="新建一次性回测" width="520px">
      <el-alert
        title="结束日期将在触发时固化；即使任务跨天运行，也不会分析结束日期之后的数据。"
        type="info"
        :closable="false"
        show-icon
        class="dialog-alert"
      />
      <el-form :model="backtestForm" label-width="110px">
        <el-form-item label="股票代码" required>
          <el-input v-model="backtestForm.code" placeholder="如 MSFT、0700.HK、000001" />
        </el-form-item>
        <el-form-item label="回测长度">
          <el-input-number v-model="backtestForm.days" :min="2" :max="365" />
          <span class="hint">结束日期之前的自然日数量（默认 30 天）</span>
        </el-form-item>
        <el-form-item label="结束日期" required>
          <el-date-picker
            v-model="backtestForm.end_date"
            type="date"
            value-format="YYYY-MM-DD"
            :disabled-date="disableFutureDate"
            style="width: 100%"
          />
          <span class="hint">默认触发当天，创建后不可自动延长</span>
        </el-form-item>
        <el-form-item label="分析深度">
          <el-select v-model="backtestForm.research_depth" style="width: 100%">
            <el-option label="快速（推荐）" value="快速" />
            <el-option label="基础" value="基础" />
            <el-option label="标准" value="标准" />
            <el-option label="深度" value="深度" />
            <el-option label="全面" value="全面" />
          </el-select>
        </el-form-item>
        <el-form-item label="允许做空">
          <el-switch v-model="backtestForm.allow_short" />
          <span class="hint">开启后 SELL 可开空，BUY 可回补；默认关闭</span>
        </el-form-item>
        <el-form-item label="决策倾向">
          <el-select v-model="backtestForm.decision_bias" style="width: 100%">
            <el-option label="保守（证据不足时偏持有）" value="conservative" />
            <el-option label="均衡（默认）" value="balanced" />
            <el-option label="积极（减少持有、提高交易频率）" value="active" />
            <el-option label="偏多（证据允许时优先买入）" value="bullish" />
            <el-option label="偏空（允许做空时优先卖出）" value="bearish" />
          </el-select>
          <span class="hint">当前：{{ decisionBiasText(backtestForm.decision_bias) }}</span>
        </el-form-item>
        <el-form-item label="资金/持仓比例">
          <el-slider
            v-model="backtestForm.position_pct"
            :min="0.1"
            :max="1"
            :step="0.1"
            show-stops
          />
          <span class="hint">
            每次买入、卖出或开空最多使用
            {{ Math.round((backtestForm.position_pct || 1) * 100) }}% 的资金/持仓
          </span>
        </el-form-item>
        <el-form-item label="下单价格">
          <el-select v-model="backtestForm.price_mode" style="width: 100%">
            <el-option label="收盘价" value="close" />
            <el-option label="均价" value="avg" />
            <el-option label="AI 目标价" value="target" />
          </el-select>
        </el-form-item>
        <el-form-item label="初始资金">
          <el-input-number
            v-model="backtestForm.initial_cash"
            :min="1"
            :step="10000"
            controls-position="right"
          />
          <span class="hint">留空使用市场默认资金</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="backtestCreateVisible = false">取消</el-button>
        <el-button type="primary" :loading="backtestSubmitting" @click="submitBacktest">
          开始回测
        </el-button>
      </template>
    </el-dialog>

    <!-- 回测详情 -->
    <el-dialog
      v-model="backtestDetailVisible"
      :title="`回测详情 - ${currentBacktest?.code || ''}`"
      width="1080px"
    >
      <div v-if="currentBacktest?.result" class="backtest-summary">
        <el-statistic title="初始资金" :value="currentBacktest.result.initial_cash" />
        <el-statistic title="最终权益" :value="currentBacktest.result.final_equity" />
        <el-statistic
          title="总回报 (%)"
          :value="currentBacktest.result.total_return_pct"
          :value-style="{ color: currentBacktest.result.total_return_pct >= 0 ? '#67c23a' : '#f56c6c' }"
        />
        <el-statistic title="已实现盈亏" :value="currentBacktest.result.realized_pnl" />
      </div>
      <div v-if="currentBacktest?.error" class="err-banner">{{ currentBacktest.error }}</div>
      <el-table
        :data="currentBacktest?.steps || []"
        size="small"
        max-height="520"
        empty-text="任务尚未产生逐日结果"
      >
        <el-table-column prop="seq" label="#" width="45" />
        <el-table-column prop="decision_date" label="分析日" width="105" />
        <el-table-column label="AI结论" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="actionType(row.action)">{{ row.action || '—' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="订单" width="180">
          <template #default="{ row }">
            {{ sideText(row.side) }} {{ row.quantity || 0 }}
            <span v-if="row.order_price != null">@ {{ fmt(row.order_price) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="结果" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="backtestResultType(row.result)">
              {{ backtestResultText(row.result) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="次日区间/成交" min-width="210">
          <template #default="{ row }">
            <span v-if="row.fill_bar_date">
              {{ row.fill_bar_date }}:
              [{{ fmt(row.fill_bar_low) }}, {{ fmt(row.fill_bar_high) }}]
              <span v-if="row.fill_price != null"> → {{ fmt(row.fill_price) }}</span>
            </span>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="账户权益" width="125">
          <template #default="{ row }">{{ fmt(row.account?.equity) }}</template>
        </el-table-column>
        <el-table-column label="回报" width="90">
          <template #default="{ row }">{{ fmt(row.account?.return_pct) }}%</template>
        </el-table-column>
        <el-table-column label="说明" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">{{ row.error || row.reasoning || '—' }}</template>
        </el-table-column>
      </el-table>
    </el-dialog>

    <!-- 详情对话框 -->
    <el-dialog v-model="detailVisible" :title="`订单历史 - ${current?.code || ''}`" width="860px">
      <div v-if="current?.last_error" class="err-banner">最近错误：{{ current.last_error }}</div>
      <el-table :data="current?.orders || []" size="small" max-height="460" empty-text="暂无订单记录">
        <el-table-column prop="decision_date" label="分析日" width="100" />
        <el-table-column label="AI结论" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="actionType(row.action)">{{ row.action || '—' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="方向" width="70">
          <template #default="{ row }">{{ sideText(row.side) }}</template>
        </el-table-column>
        <el-table-column label="挂单价" width="90">
          <template #default="{ row }">{{ row.order_price != null ? fmt(row.order_price) : '—' }}</template>
        </el-table-column>
        <el-table-column prop="quantity" label="数量" width="80" />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="statusType(row.status)">{{ statusText(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="次日区间/成交" min-width="160">
          <template #default="{ row }">
            <span v-if="row.fill_bar_date">
              {{ row.fill_bar_date }}: [{{ fmt(row.fill_bar_low) }}, {{ fmt(row.fill_bar_high) }}]
              <span v-if="row.status === 'filled'"> → 成交 {{ fmt(row.fill_price) }}</span>
            </span>
            <span v-else class="muted">{{ row.note || '等待次日结算' }}</span>
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, onUnmounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  aiTradingApi,
  type AIBacktest,
  type AITrack,
  type AddTrackPayload,
  type CreateBacktestPayload,
  type DecisionBias
} from '@/api/aiTrading'

const loading = ref(false)
const submitting = ref(false)
const tracks = ref<AITrack[]>([])

const addVisible = ref(false)
const addForm = ref<AddTrackPayload>({
  code: '',
  research_depth: '快速',
  price_mode: 'close',
  position_pct: 1.0,
  initial_cash: undefined,
  initial_position_qty: undefined,
  initial_position_cost: undefined,
  allow_short: false,
  decision_bias: 'balanced'
})

const detailVisible = ref(false)
const current = ref<AITrack | null>(null)
const settingsVisible = ref(false)
const settingsSaving = ref(false)
const settingsTrack = ref<AITrack | null>(null)
const settingsForm = ref<{ allow_short: boolean; decision_bias: DecisionBias }>({
  allow_short: false,
  decision_bias: 'balanced'
})
const backtestLoading = ref(false)
const backtestSubmitting = ref(false)
const backtests = ref<AIBacktest[]>([])
const backtestCreateVisible = ref(false)
const backtestDetailVisible = ref(false)
const currentBacktest = ref<AIBacktest | null>(null)
const utcToday = () => new Date().toISOString().slice(0, 10)
const backtestForm = ref<CreateBacktestPayload>({
  code: '',
  days: 30,
  end_date: utcToday(),
  research_depth: '快速',
  price_mode: 'close',
  position_pct: 1,
  allow_short: false,
  decision_bias: 'balanced',
  initial_cash: undefined
})
let backtestPollTimer: ReturnType<typeof setInterval> | undefined

function fmt(v: any) {
  if (v == null || isNaN(Number(v))) return '—'
  return Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 })
}
function actionType(a?: string) {
  if (a === '买入') return 'success'
  if (a === '卖出') return 'danger'
  return 'info'
}
function sideText(s?: string | null) {
  return s === 'buy' ? '买入' : s === 'sell' ? '卖出' : '—'
}
function statusType(s: string): any {
  return ({ pending: 'warning', filled: 'success', expired: 'info', skipped: '' } as Record<string, string>)[s] || ''
}
function statusText(s: string) {
  return ({ pending: '待成交', filled: '已成交', expired: '未成交', skipped: '未下单' } as Record<string, string>)[s] || s
}
function backtestStatusType(s: string): any {
  return ({ queued: 'info', running: 'warning', completed: 'success', failed: 'danger' } as Record<string, string>)[s] || ''
}
function backtestStatusText(s: string) {
  return ({ queued: '排队中', running: '运行中', completed: '已完成', failed: '失败' } as Record<string, string>)[s] || s
}
function backtestResultType(s: string): any {
  return ({ filled: 'success', expired: 'info', no_order: '', pending: 'warning', error: 'danger' } as Record<string, string>)[s] || ''
}
function backtestResultText(s: string) {
  return ({ filled: '已成交', expired: '已作废', no_order: '未下单', pending: '待结算', error: '错误' } as Record<string, string>)[s] || s
}
function decisionBiasText(bias?: string) {
  return ({
    conservative: '保守',
    balanced: '均衡',
    active: '积极',
    bullish: '偏多',
    bearish: '偏空'
  } as Record<string, string>)[bias || 'balanced'] || '均衡'
}
function disableFutureDate(date: Date) {
  return date.getTime() > Date.now()
}

async function loadTracks() {
  loading.value = true
  try {
    const res = await aiTradingApi.listTracks()
    if (res.success) tracks.value = res.data.items || []
  } catch (e) {
    ElMessage.error('加载失败')
  } finally {
    loading.value = false
  }
}

  async function loadBacktests(silent = false) {
    if (!silent) backtestLoading.value = true
    try {
      const res = await aiTradingApi.listBacktests()
      if (res.success) backtests.value = res.data.items || []
    } catch (e) {
      if (!silent) ElMessage.error('加载回测记录失败')
    } finally {
      if (!silent) backtestLoading.value = false
    }
  }

  async function loadAll() {
    await Promise.all([loadTracks(), loadBacktests()])
  }

  function openBacktestDialog() {
    backtestForm.value = {
      code: '',
      days: 30,
      end_date: utcToday(),
      research_depth: '快速',
      price_mode: 'close',
      position_pct: 1,
      allow_short: false,
      decision_bias: 'balanced',
      initial_cash: undefined
    }
    backtestCreateVisible.value = true
  }

  async function submitBacktest() {
    if (!backtestForm.value.code?.trim()) {
      ElMessage.warning('请输入股票代码')
      return
    }
    if (!backtestForm.value.end_date) {
      ElMessage.warning('请选择结束日期')
      return
    }
    try {
      await ElMessageBox.confirm(
        `将逐日运行约 ${backtestForm.value.days || 30} 天的完整 AI 分析，可能耗时数小时。结束日期固定为 ${backtestForm.value.end_date}，是否继续？`,
        '开始回测',
        { type: 'warning' }
      )
    } catch {
      return
    }
    backtestSubmitting.value = true
    try {
      const res = await aiTradingApi.createBacktest(backtestForm.value)
      if (res.success) {
        ElMessage.success('回测已开始，可在列表中查看进度')
        backtestCreateVisible.value = false
        await loadBacktests()
      }
    } catch (e: any) {
      ElMessage.error(e?.response?.data?.detail || '创建回测失败')
    } finally {
      backtestSubmitting.value = false
    }
  }

  async function openBacktestDetail(row: AIBacktest) {
    try {
      const res = await aiTradingApi.getBacktest(row.backtest_id)
      if (res.success) {
        currentBacktest.value = res.data.backtest
        backtestDetailVisible.value = true
      }
    } catch {
      ElMessage.error('加载回测详情失败')
    }
  }

function openAddDialog() {
  addForm.value = { code: '', research_depth: '快速', price_mode: 'close', position_pct: 1.0, initial_cash: undefined, initial_position_qty: undefined, initial_position_cost: undefined, allow_short: false, decision_bias: 'balanced' }
  addVisible.value = true
}

async function submitAdd() {
  if (!addForm.value.code?.trim()) {
    ElMessage.warning('请输入股票代码')
    return
  }
  submitting.value = true
  try {
    const res = await aiTradingApi.addTrack(addForm.value)
    if (res.success) {
      ElMessage.success('已添加，将在每日 UTC 01:00 自动运行')
      addVisible.value = false
      await loadTracks()
    } else {
      ElMessage.error(res.message || '添加失败')
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '添加失败')
  } finally {
    submitting.value = false
  }
}

async function openDetail(row: AITrack) {
  try {
    const res = await aiTradingApi.getTrack(row.track_id)
    if (res.success) {
      current.value = res.data.track
      detailVisible.value = true
    }
  } catch (e) {
    ElMessage.error('加载详情失败')
  }
}

function openSettings(row: AITrack) {
  settingsTrack.value = row
  settingsForm.value = {
    allow_short: Boolean(row.allow_short),
    decision_bias: row.decision_bias || 'balanced'
  }
  settingsVisible.value = true
}

async function saveSettings() {
  if (!settingsTrack.value) return
  settingsSaving.value = true
  try {
    const res = await aiTradingApi.setSettings(settingsTrack.value.track_id, settingsForm.value)
    if (res.success) {
      ElMessage.success('交易策略已更新')
      settingsVisible.value = false
      await loadTracks()
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '更新策略失败')
  } finally {
    settingsSaving.value = false
  }
}

async function runNow(row: AITrack) {
  try {
    await ElMessageBox.confirm(
      '将立即运行一次完整分析（约需数分钟），完成后自动下单/结算。是否继续？',
      '立即运行', { type: 'info' }
    )
  } catch {
    return
  }
  const res = await aiTradingApi.runNow(row.track_id)
  if (res.success) ElMessage.success('已在后台开始运行，稍后刷新查看')
}

async function toggleStatus(row: AITrack) {
  const next = row.status === 'active' ? 'paused' : 'active'
  const res = await aiTradingApi.setStatus(row.track_id, next)
  if (res.success) {
    ElMessage.success(next === 'active' ? '已启用' : '已暂停')
    await loadTracks()
  }
}

async function removeTrack(row: AITrack) {
  try {
    await ElMessageBox.confirm(`确定删除对 ${row.code} 的追踪及其模拟账户？此操作不可恢复。`, '删除追踪', { type: 'warning' })
  } catch {
    return
  }
  const res = await aiTradingApi.deleteTrack(row.track_id)
  if (res.success) {
    ElMessage.success('已删除')
    await loadTracks()
  }
}

onMounted(() => {
  loadAll()
  backtestPollTimer = setInterval(() => {
    if (backtests.value.some(item => item.status === 'queued' || item.status === 'running')) {
      loadBacktests(true)
    }
  }, 30000)
})

onUnmounted(() => {
  if (backtestPollTimer) clearInterval(backtestPollTimer)
})
</script>

<style scoped lang="scss">
.ai-trading-page {
  padding: 16px;
}
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 16px;
  gap: 16px;
  h2 { margin: 0 0 6px; }
  .subtitle { margin: 0; color: var(--el-text-color-secondary); font-size: 13px; max-width: 720px; }
  .header-actions { white-space: nowrap; }
}
.stock-cell { display: flex; align-items: center; gap: 8px; }
.stock-code { font-weight: 600; }
.stock-name { font-size: 12px; color: var(--el-text-color-secondary); }
.section-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin: 28px 0 12px;
  padding-top: 20px;
  border-top: 1px solid var(--el-border-color-lighter);
  h3 { margin: 0 0 5px; }
  p { margin: 0; color: var(--el-text-color-secondary); font-size: 13px; }
}
.progress-text { margin-left: 8px; color: var(--el-text-color-secondary); font-size: 12px; }
.dialog-alert { margin-bottom: 18px; }
.backtest-summary {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 16px;
  margin-bottom: 18px;
  padding: 14px;
  background: var(--el-fill-color-lighter);
  border-radius: 6px;
}
.muted { color: var(--el-text-color-placeholder); }
.ret.up { color: var(--el-color-success); }
.ret.down { color: var(--el-color-danger); }
.hint { display: block; font-size: 12px; color: var(--el-text-color-secondary); margin-top: 4px; }
.err-banner {
  background: var(--el-color-danger-light-9);
  color: var(--el-color-danger);
  padding: 8px 12px;
  border-radius: 4px;
  margin-bottom: 12px;
  font-size: 13px;
}
</style>
