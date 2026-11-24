export type SystemStatus = {
  status: string
  trading_mode: string
  can_trade: boolean
  components: { name: string; healthy: boolean; detail: string; critical: boolean }[]
  live_eligibility?: Record<string, boolean | number> | null
}

export type Portfolio = {
  cash: number
  positions_value: number
  total_equity: number
  unrealized_pnl: number
  realized_pnl: number
  drawdown_pct: number
  peak_equity: number
  currency: string
  positions: {
    id: string; symbol: string; amount: number; entry_price: number
    mark: number; value: number; unrealized_pnl: number; opened_at: string
  }[]
}

export type Opportunity = {
  symbol: string
  direction: string
  score: number
  confidence: number
  ticker: { last: number; change_pct: number; volume_24h: number; spread_pct: number; source: string }
  analysis: { score: number; confidence: number; regime: string; reasons: string[]; indicators: Record<string, number> }
}

export type Trade = {
  id: string; symbol: string; side: string; amount: number
  entry_price: number; exit_price: number | null; pnl: number; pnl_pct: number
  entry_fee: number; exit_fee: number; opened_at: string; closed_at: string | null
  exit_reason?: unknown; entry_reason?: unknown
}

export type Strategy = {
  id: string; name: string; family: string; version: string; description: string
  params: Record<string, unknown>; status: string; is_active: boolean
}

export type Activity = {
  ts: string; module: string; action: string; status: string; detail: Record<string, unknown>
}

export type Decision = {
  id: string; ts: string; symbol: string; hypothesis: string; decision: string
  rationale: string; outcome: { source?: string }
}

export type Health = {
  healthy: boolean
  status: string
  components: { name: string; healthy: boolean; detail: string; critical: boolean }[]
}

export type LearningLesson = {
  id: number; category: string; subject: string; rule: string
  evidence: { sample: number; win_rate: number; avg_pnl: number; verified_at: string }
  status: string
}

export type LearningReport = {
  mode: string; trades_analysed: number; status: string; live_applies: boolean
  lessons: LearningLesson[]
  params: { min_confidence: number; strategy_weights: Record<string, number>; lessons_count: number }
}

export type Config = {
  environment: string; trading_mode: string; live_trading_enabled: boolean
  llm_provider: string; llm_model: string; news_enabled: boolean
  risk_limits: Record<string, number>
}
