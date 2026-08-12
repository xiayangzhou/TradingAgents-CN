import { ApiClient } from './request'

export type DecisionBias = 'conservative' | 'balanced' | 'active' | 'bullish' | 'bearish'

export interface AITrackEquity {
  cash: number
  position_quantity: number
  avg_cost: number
  last_price?: number | null
  market_value: number
  unrealized_pnl: number
  realized_pnl: number
  equity: number
  initial_cash: number
  total_return_pct: number
}

export interface AITrackOrder {
  order_id: string
  code: string
  side: 'buy' | 'sell' | null
  order_price?: number | null
  fill_bar_open?: number | null
  quantity: number
  status: 'pending' | 'filled' | 'expired' | 'skipped' | string
  decision_date?: string
  action?: string
  confidence?: number
  target_price?: number | null
  reasoning?: string
  analysis_id?: string
  created_at?: string
  settled_at?: string
  fill_price?: number
  fill_bar_date?: string
  fill_bar_low?: number
  fill_bar_high?: number
  note?: string
}

export interface AITrack {
  track_id: string
  code: string
  market: string
  currency: string
  name?: string
  status: 'active' | 'paused'
  research_depth?: string
  quick_model?: string | null
  deep_model?: string | null
  position_pct?: number
  price_mode?: string
  allow_short?: boolean
  decision_bias?: DecisionBias
  initial_cash?: number
  cash?: number
  position?: { quantity: number; avg_cost: number }
  realized_pnl?: number
  last_run_date?: string | null
  last_analysis_id?: string | null
  last_error?: string | null
  created_at?: string
  updated_at?: string
  equity?: AITrackEquity
  orders?: AITrackOrder[]
}

export interface AddTrackPayload {
  code: string
  name?: string
  research_depth?: string
  quick_model?: string
  deep_model?: string
  position_pct?: number
  price_mode?: string
  initial_cash?: number
  initial_position_qty?: number
  initial_position_cost?: number
  allow_short?: boolean
  decision_bias?: DecisionBias
}

export interface CreateBacktestPayload {
  code: string
  days?: number
  end_date?: string
  initial_cash?: number
  position_pct?: number
  price_mode?: string
  research_depth?: string
  selected_analysts?: string[]
  allow_short?: boolean
  decision_bias?: DecisionBias
}

export interface BacktestStep {
  seq: number
  decision_date: string
  next_date?: string | null
  action?: string
  side?: 'buy' | 'sell' | null
  quantity?: number
  order_price?: number | null
  fill_price?: number | null
  fill_bar_date?: string
  fill_bar_open?: number | null
  fill_bar_low?: number
  fill_bar_high?: number
  result: 'filled' | 'expired' | 'no_order' | 'pending' | 'error' | string
  confidence?: number
  reasoning?: string
  error?: string
  account?: {
    cash: number
    position_quantity: number
    avg_cost: number
    mark_price: number
    market_value: number
    realized_pnl: number
    equity: number
    return_pct: number
  }
}

export interface AIBacktest {
  backtest_id: string
  code: string
  market: string
  currency: string
  days: number
  end_date: string
  allow_short?: boolean
  decision_bias?: DecisionBias
  window_start?: string
  window_end?: string
  status: 'queued' | 'running' | 'completed' | 'failed'
  progress: number
  total_days: number
  initial_cash: number
  error?: string | null
  created_at: string
  updated_at: string
  result?: {
    initial_cash: number
    final_cash: number
    final_position: { quantity: number; avg_cost: number }
    realized_pnl: number
    final_equity: number
    total_return_pct: number
    summary: {
      filled: number
      expired: number
      no_order: number
      pending: number
      errors: number
    }
  }
  steps?: BacktestStep[]
}

export const aiTradingApi = {
  async listTracks() {
    return ApiClient.get<{ items: AITrack[] }>('/api/ai-trading/tracks')
  },
  async getTrack(trackId: string) {
    return ApiClient.get<{ track: AITrack }>(`/api/ai-trading/tracks/${trackId}`)
  },
  async addTrack(data: AddTrackPayload) {
    return ApiClient.post<{ track: AITrack }>('/api/ai-trading/tracks', data, { showLoading: true })
  },
  async setStatus(trackId: string, status: 'active' | 'paused') {
    return ApiClient.put<{ status: string }>(`/api/ai-trading/tracks/${trackId}/status`, { status })
  },
  async setSettings(trackId: string, data: { allow_short: boolean; decision_bias: DecisionBias }) {
    return ApiClient.put<{ allow_short: boolean; decision_bias: DecisionBias }>(
      `/api/ai-trading/tracks/${trackId}/settings`,
      data
    )
  },
  async deleteTrack(trackId: string) {
    return ApiClient.delete<{ deleted: boolean }>(`/api/ai-trading/tracks/${trackId}`)
  },
  async runNow(trackId: string) {
    return ApiClient.post<{ message: string }>(`/api/ai-trading/tracks/${trackId}/run`, {}, { showLoading: true })
  },
  async createBacktest(data: CreateBacktestPayload) {
    return ApiClient.post<{ backtest: AIBacktest; message: string }>('/api/ai-trading/backtests', data, { showLoading: true })
  },
  async listBacktests() {
    return ApiClient.get<{ items: AIBacktest[] }>('/api/ai-trading/backtests')
  },
  async getBacktest(backtestId: string) {
    return ApiClient.get<{ backtest: AIBacktest }>(`/api/ai-trading/backtests/${backtestId}`)
  }
}
