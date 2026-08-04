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
        <el-button :loading="loading" @click="loadTracks">刷新</el-button>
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
          <span v-if="row.equity && row.equity.position_quantity > 0">
            {{ row.equity.position_quantity }} @ {{ fmt(row.equity.avg_cost) }}
          </span>
          <span v-else class="muted">空仓</span>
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
      <el-table-column label="操作" width="280" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="openDetail(row)">详情</el-button>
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

    <!-- 添加对话框 -->
    <el-dialog v-model="addVisible" title="添加追踪股票" width="520px">
      <el-form :model="addForm" label-width="120px">
        <el-form-item label="股票代码" required>
          <el-input v-model="addForm.code" placeholder="美股如 AAPL；港股如 0700.HK；A股如 000001" />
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
import { ref, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { aiTradingApi, type AITrack, type AddTrackPayload } from '@/api/aiTrading'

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
  initial_position_cost: undefined
})

const detailVisible = ref(false)
const current = ref<AITrack | null>(null)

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

function openAddDialog() {
  addForm.value = { code: '', research_depth: '快速', price_mode: 'close', position_pct: 1.0, initial_cash: undefined, initial_position_qty: undefined, initial_position_cost: undefined }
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

onMounted(loadTracks)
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
