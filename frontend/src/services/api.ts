const BASE = import.meta.env.VITE_API_BASE_URL || '/api'
const TOKEN_KEY = 'profitra_api_token'
const CONTROL_KEY = 'profitra_control_token'

export const getToken = () => localStorage.getItem(TOKEN_KEY) || ''
export const setToken = (token: string) => localStorage.setItem(TOKEN_KEY, token.trim())
export const getControlToken = () => localStorage.getItem(CONTROL_KEY) || ''
export const setControlToken = (token: string) => localStorage.setItem(CONTROL_KEY, token.trim())
export const clearToken = () => {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(CONTROL_KEY)
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const token = getToken()
  const isWrite = (options.method || 'GET').toUpperCase() === 'POST'
  const control = isWrite ? getControlToken() : ''
  const response = await fetch(`${BASE}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? {
        Authorization: `Bearer ${token}`,
        'X-PROFITRA-TOKEN': token,
      } : {}),
      ...(control ? { 'X-PROFITRA-CONTROL-TOKEN': control } : {}),
      ...(options.headers || {}),
    },
  })
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try {
      const body = await response.json()
      detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail || body)
    } catch { /* keep status text */ }
    throw new ApiError(response.status, detail)
  }
  return response.json() as Promise<T>
}

export const post = <T>(path: string, body: unknown = {}) =>
  api<T>(path, { method: 'POST', body: JSON.stringify(body) })

export const endpoints = {
  status: () => api<{ system: import('../types').SystemStatus; portfolio: import('../types').Portfolio; scanner: { active_source: string; last_results: import('../types').Opportunity[] }; ai: Record<string, unknown>; learning: import('../types').LearningReport | { status: string; mode: string }; last_cycle: Record<string, unknown> }>('/system/status'),
  health: () => api<import('../types').Health>('/system/health'),
  portfolio: () => api<import('../types').Portfolio>('/portfolio'),
  history: () => api<{ ts: string; equity: number; drawdown_pct: number }[]>('/portfolio/history'),
  trades: () => api<import('../types').Trade[]>('/portfolio/trades'),
  prices: () => api<Record<string, number>>('/markets/prices'),
  opportunities: () => api<import('../types').Opportunity[]>('/markets/opportunities'),
  instruments: () => api<{ symbol: string; exchange: string; min_order_size: number; fee_pct: number; status: string }[]>('/markets/instruments'),
  strategies: () => api<import('../types').Strategy[]>('/strategies'),
  news: () => api<{ title: string; source: string; relevance: number; injection_detected: boolean }[]>('/news'),
  riskLimits: () => api<Record<string, number | boolean>>('/risk/limits'),
  riskStatus: () => api<Record<string, unknown>>('/risk/status'),
  riskEvents: () => api<{ ts: string; decision: string; reason: string }[]>('/risk/events'),
  orders: () => api<{ id: string; symbol: string; side: string; amount: number; status: string; avg_fill_price: number; fees: number }[]>('/trading/orders'),
  config: () => api<import('../types').Config>('/system/config'),
  mode: () => api<{ mode: string; eligibility: Record<string, boolean | number>; live_learning_promotion: boolean }>('/system/mode'),
  learning: () => api<import('../types').LearningReport>('/learning/report'),
  events: () => api<{ ts: string; level: string; event: string; message: string }[]>('/system/events'),
}
