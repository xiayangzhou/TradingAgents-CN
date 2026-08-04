import { ApiClient } from './request'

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
  async deleteTrack(trackId: string) {
    return ApiClient.delete<{ deleted: boolean }>(`/api/ai-trading/tracks/${trackId}`)
  },
  async runNow(trackId: string) {
    return ApiClient.post<{ message: string }>(`/api/ai-trading/tracks/${trackId}/run`, {}, { showLoading: true })
  }
}
