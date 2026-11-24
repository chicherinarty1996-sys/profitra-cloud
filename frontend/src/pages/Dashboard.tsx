import { useCallback } from 'react'
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { endpoints, post } from '../services/api'
import { Badge, Card, Empty, ErrorBox, fmt, Stat, usePolling } from '../components/ui'

export default function Dashboard() {
  const status = usePolling(useCallback(() => endpoints.status(), []), 15000)
  const history = usePolling(useCallback(() => endpoints.history(), []), 30000)
  const error = status.error || history.error
  const reload = () => { status.reload(); history.reload() }

  const s = status.data
  const portfolio = s?.portfolio
  const cycle = s?.last_cycle as { opportunities?: number; submitted?: number; blocked?: number } | undefined
  const up = (portfolio?.unrealized_pnl ?? 0) + (portfolio?.realized_pnl ?? 0) >= 0

  const control = async (action: string) => {
    await post(`/system/${action}`, { reason: 'web interface' })
    status.reload()
  }

  return (
    <div className="space-y-4">
      <ErrorBox error={error} onRetry={reload} />
      <div className="rounded-lg border border-accent/30 bg-accent/5 p-3 text-xs text-slate-300">
        🧪 <span className="font-semibold text-accent">PAPER / SIMULATION</span> — виртуальный капитал,
        настоящие рыночные цены и реалистичные издержки. Уроки самообучения:{' '}
        <span className="font-mono">{s?.learning?.status === 'ACTIVE' ? 'есть' : 'накапливаются'}</span>.
        Реальная торговля заблокирована.
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-100">Portfolio overview</h1>
          <p className="text-xs text-muted">
            Real market data · virtual capital · all orders pass the independent Risk Manager
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button className="btn" onClick={() => control('pause')}>Pause</button>
          <button className="btn" onClick={() => control('resume')}>Resume</button>
          <button className="btn btn-danger" onClick={() => control('stop')}>Emergency Stop</button>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        <Stat label="Total equity" value={`${fmt(portfolio?.total_equity)} ${portfolio?.currency || ''}`}
          sub={`Peak ${fmt(portfolio?.peak_equity)}`} />
        <Stat label="Free cash" value={fmt(portfolio?.cash)} sub={`Invested ${fmt(portfolio?.positions_value)}`} />
        <Stat label="Total PnL" value={`${up ? '+' : ''}${fmt((portfolio?.unrealized_pnl ?? 0) + (portfolio?.realized_pnl ?? 0))}`}
          tone={up ? 'good' : 'bad'} sub={`Realized ${fmt(portfolio?.realized_pnl)} · Unrealized ${fmt(portfolio?.unrealized_pnl)}`} />
        <Stat label="Drawdown" value={`${fmt(portfolio?.drawdown_pct)}%`}
          tone={(portfolio?.drawdown_pct ?? 0) > 5 ? 'warn' : 'default'}
          sub="Limit 10% — emergency lock above" />
      </div>

      <div className="grid gap-4 xl:grid-cols-3">
        <Card title="Equity curve" subtitle="Snapshot history from the database" actions={<Badge tone="good">LIVE DATA</Badge>}>
          {history.data && history.data.length > 1 ? (
            <div className="h-64">
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={history.data}>
                  <defs>
                    <linearGradient id="eq" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="#38d9a9" stopOpacity={0.35} />
                      <stop offset="100%" stopColor="#38d9a9" stopOpacity={0} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid stroke="#253047" strokeDasharray="3 3" />
                  <XAxis dataKey="ts" tick={{ fontSize: 10, fill: '#8b9bb4' }} tickFormatter={(v: string) => v.slice(5, 16)} />
                  <YAxis tick={{ fontSize: 10, fill: '#8b9bb4' }} domain={['auto', 'auto']} />
                  <Tooltip contentStyle={{ background: '#151d2c', border: '1px solid #253047', fontSize: 12 }} />
                  <Area type="monotone" dataKey="equity" stroke="#38d9a9" fill="url(#eq)" strokeWidth={2} />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          ) : <Empty>Not enough snapshots yet — they are recorded automatically every 15 minutes.</Empty>}
        </Card>

        <Card title="System state" subtitle="Lifecycle and module health">
          <dl className="space-y-2 text-sm">
            <div className="flex justify-between"><dt className="text-muted">Status</dt><dd className="font-mono">{s?.system.status}</dd></div>
            <div className="flex justify-between"><dt className="text-muted">Trading mode</dt><dd className="font-mono">{s?.system.trading_mode}</dd></div>
            <div className="flex justify-between"><dt className="text-muted">Data source</dt><dd className="font-mono">{s?.scanner.active_source}</dd></div>
            <div className="flex justify-between"><dt className="text-muted">New orders allowed</dt><dd>{s?.system.can_trade ? <Badge tone="good">YES</Badge> : <Badge tone="bad">NO</Badge>}</dd></div>
            <div className="flex justify-between"><dt className="text-muted">Last cycle opportunities</dt><dd className="font-mono">{cycle?.opportunities ?? 0}</dd></div>
            <div className="flex justify-between"><dt className="text-muted">Orders submitted</dt><dd className="font-mono">{cycle?.submitted ?? 0}</dd></div>
            <div className="flex justify-between"><dt className="text-muted">Orders blocked by risk</dt><dd className="font-mono">{cycle?.blocked ?? 0}</dd></div>
          </dl>
        </Card>

        <Card title="Open positions" subtitle="Marked to latest market prices">
          {portfolio?.positions?.length ? (
            <table className="table">
              <thead><tr><th>Symbol</th><th>Amount</th><th>Entry</th><th>Mark</th><th>PnL</th></tr></thead>
              <tbody>
                {portfolio.positions.map((p) => (
                  <tr key={p.id}>
                    <td>{p.symbol}</td><td>{fmt(p.amount, 6)}</td><td>{fmt(p.entry_price, 4)}</td>
                    <td>{fmt(p.mark, 4)}</td>
                    <td className={p.unrealized_pnl >= 0 ? 'text-accent' : 'text-danger'}>{fmt(p.unrealized_pnl)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Empty>No open positions. The system waits when there is no safe opportunity.</Empty>}
        </Card>
      </div>
    </div>
  )
}
