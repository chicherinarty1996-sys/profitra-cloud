import { useCallback, useState } from 'react'
import { endpoints, post } from '../services/api'
import { Badge, Card, Empty, ErrorBox, fmt, usePolling } from '../components/ui'

type BacktestResult = {
  strategy_id: string
  bars: number
  metrics: Record<string, number>
  equity_curve: number[]
}

export default function Strategies() {
  const strategies = usePolling(useCallback(() => endpoints.strategies(), []), 30000)
  const [symbol, setSymbol] = useState('BTC/USDT')
  const [strategyId, setStrategyId] = useState('trend_following')
  const [result, setResult] = useState<BacktestResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const run = async () => {
    setBusy(true); setError('')
    try {
      setResult(await post<BacktestResult>('/strategies/backtest', { strategy_id: strategyId, symbol, limit: 200 }))
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  return (
    <div className="space-y-4">
      <ErrorBox error={strategies.error} onRetry={strategies.reload} />
      {(error) && <ErrorBox error={error} />}
      <div>
        <h1 className="text-xl font-semibold text-slate-100">Strategy Lab</h1>
        <p className="text-xs text-muted">Backtests use real historical candles, next-bar execution and full transaction costs</p>
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="Strategy catalogue" subtitle="Admission status changes only through a controlled review">
          {strategies.data?.length ? (
            <div className="space-y-2">
              {strategies.data.map((s) => (
                <div key={s.id} className="rounded-lg border border-line bg-panel2 p-3">
                  <div className="flex items-center justify-between">
                    <button className="font-semibold text-slate-100 hover:text-accent" onClick={() => setStrategyId(s.id)}>{s.name}</button>
                    <Badge tone={s.status === 'ADMITTED' ? 'good' : s.status === 'REJECTED' ? 'bad' : 'warn'}>{s.status}</Badge>
                  </div>
                  <p className="mt-1 text-xs text-muted">{s.description}</p>
                  <p className="mt-2 font-mono text-[11px] text-slate-400">{s.id} · v{s.version} · {s.family}</p>
                </div>
              ))}
            </div>
          ) : <Empty>No strategies registered.</Empty>}
        </Card>

        <Card title="Run backtest" subtitle="Out-of-sample and walk-forward validation are available via API">
          <div className="flex flex-wrap gap-2">
            <select value={strategyId} onChange={(e) => setStrategyId(e.target.value)}
              className="rounded-lg border border-line bg-panel2 px-3 py-2 text-sm">
              {(strategies.data || []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
            <input value={symbol} onChange={(e) => setSymbol(e.target.value)}
              className="w-36 rounded-lg border border-line bg-panel2 px-3 py-2 font-mono text-sm" />
            <button className="btn" onClick={run} disabled={busy}>{busy ? 'Running…' : 'Run'}</button>
          </div>

          {result && (
            <div className="mt-4 rounded-lg border border-line bg-panel2 p-3">
              <div className="mb-3 font-mono text-xs text-muted">{result.strategy_id} · {result.bars} bars</div>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                {Object.entries(result.metrics).map(([k, v]) => (
                  <div key={k}>
                    <div className="label">{k.replace(/_/g, ' ')}</div>
                    <div className="mt-1 font-mono text-sm text-slate-100">{fmt(Number(v), 3)}</div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </Card>
      </div>
    </div>
  )
}
