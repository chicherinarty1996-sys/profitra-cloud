import { useCallback, useState } from 'react'
import { endpoints, post } from '../services/api'
import { Badge, Card, Empty, ErrorBox, fmt, usePolling } from '../components/ui'

export default function Markets() {
  const prices = usePolling(useCallback(() => endpoints.prices(), []), 15000)
  const opportunities = usePolling(useCallback(() => endpoints.opportunities(), []), 15000)
  const instruments = usePolling(useCallback(() => endpoints.instruments(), []), 60000)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  const scan = async () => {
    setBusy(true); setMessage('')
    try { await post('/markets/scanner/run'); opportunities.reload() }
    catch (e) { setMessage(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  const error = prices.error || opportunities.error || instruments.error
  const reload = () => { prices.reload(); opportunities.reload(); instruments.reload() }
  const symbols = Object.keys(prices.data || {}).sort()

  return (
    <div className="space-y-4">
      <ErrorBox error={error} onRetry={reload} />
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold text-slate-100">Markets & Scanner</h1>
          <p className="text-xs text-muted">Public exchange data (Kraken, with Coinbase fallback)</p>
        </div>
        <button className="btn" onClick={scan} disabled={busy}>{busy ? 'Scanning…' : 'Run scan now'}</button>
      </div>
      {message && <p className="text-sm text-danger">{message}</p>}

      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="Latest prices" subtitle="Persisted market snapshots">
          {symbols.length ? (
            <table className="table">
              <thead><tr><th>Instrument</th><th>Last</th><th>Source</th></tr></thead>
              <tbody>
                {symbols.map((s) => (
                  <tr key={s}>
                    <td className="!text-slate-200">{s}</td>
                    <td>{fmt(prices.data?.[s], 6)}</td>
                    <td className="text-muted">aggregated</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Empty>No snapshots yet — run a scan to fetch live data.</Empty>}
        </Card>

        <Card title="Opportunities" subtitle="Ranked by score × confidence; no trade without risk approval">
          {opportunities.data?.length ? (
            <div className="space-y-2">
              {opportunities.data.map((o) => (
                <div key={o.symbol} className="rounded-lg border border-line bg-panel2 p-3">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-slate-100">{o.symbol}</span>
                    <Badge tone={o.direction === 'LONG' ? 'good' : 'warn'}>{o.direction}</Badge>
                  </div>
                  <div className="mt-2 grid grid-cols-3 gap-2 text-xs text-muted">
                    <div>score <span className="font-mono text-slate-200">{fmt(o.score, 3)}</span></div>
                    <div>confidence <span className="font-mono text-slate-200">{fmt(o.confidence * 100, 0)}%</span></div>
                    <div>spread <span className="font-mono text-slate-200">{fmt(o.ticker.spread_pct, 3)}%</span></div>
                  </div>
                  <p className="mt-2 text-xs text-muted">{o.analysis.reasons.slice(0, 2).join(' · ')}</p>
                </div>
              ))}
            </div>
          ) : <Empty>No safe opportunity detected. Idle is a valid state.</Empty>}
        </Card>
      </div>

      <Card title="Instruments" subtitle="Exchange metadata used for minimum size and fee checks">
        {instruments.data?.length ? (
          <table className="table">
            <thead><tr><th>Symbol</th><th>Exchange</th><th>Min order</th><th>Fee %</th><th>Status</th></tr></thead>
            <tbody>
              {instruments.data.map((i) => (
                <tr key={`${i.exchange}:${i.symbol}`}>
                  <td className="!text-slate-200">{i.symbol}</td><td>{i.exchange}</td>
                  <td>{i.min_order_size}</td><td>{i.fee_pct}</td><td>{i.status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <Empty>Instrument metadata is cached after the first scan.</Empty>}
      </Card>
    </div>
  )
}
