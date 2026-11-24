import { useCallback } from 'react'
import { endpoints } from '../services/api'
import { Badge, Card, Empty, ErrorBox, fmt, usePolling } from '../components/ui'

export default function Trading() {
  const trades = usePolling(useCallback(() => endpoints.trades(), []), 20000)
  const orders = usePolling(useCallback(() => endpoints.orders(), []), 20000)
  const error = trades.error || orders.error
  const reload = () => { trades.reload(); orders.reload() }

  const totalPnl = (trades.data || []).reduce((sum, t) => sum + t.pnl, 0)
  const totalFees = (trades.data || []).reduce((sum, t) => sum + t.entry_fee + t.exit_fee, 0)

  return (
    <div className="space-y-4">
      <ErrorBox error={error} onRetry={reload} />
      <div>
        <h1 className="text-xl font-semibold text-slate-100">Trading Journal</h1>
        <p className="text-xs text-muted">Every paper order includes fees, spread assumptions and its originating rationale</p>
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <Card title="Closed trades"><div className="value">{trades.data?.length ?? 0}</div></Card>
        <Card title="Realized PnL"><div className={`value ${totalPnl >= 0 ? 'text-accent' : 'text-danger'}`}>{fmt(totalPnl)}</div></Card>
        <Card title="Total fees paid"><div className="value">{fmt(totalFees, 4)}</div></Card>
      </div>

      <Card title="Orders" subtitle="Most recent simulated orders">
        {orders.data?.length ? (
          <table className="table">
            <thead><tr><th>ID</th><th>Symbol</th><th>Side</th><th>Amount</th><th>Fill price</th><th>Fee</th><th>Status</th></tr></thead>
            <tbody>
              {orders.data.map((o) => (
                <tr key={o.id}>
                  <td>{o.id.slice(0, 8)}</td><td>{o.symbol}</td><td>{o.side}</td>
                  <td>{fmt(o.amount, 6)}</td><td>{fmt(o.avg_fill_price, 4)}</td>
                  <td>{fmt(o.fees, 4)}</td>
                  <td><Badge tone={o.status === 'FILLED' || o.status === 'PARTIAL' ? 'good' : 'warn'}>{o.status}</Badge></td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <Empty>No orders submitted yet.</Empty>}
      </Card>

      <Card title="Closed trades" subtitle="Entry and exit reasons are stored with each trade">
        {trades.data?.some((t) => t.closed_at) ? (
          <table className="table">
            <thead><tr><th>Symbol</th><th>Amount</th><th>Entry</th><th>Exit</th><th>Fees</th><th>PnL</th><th>Reason</th></tr></thead>
            <tbody>
              {trades.data.filter((t) => t.closed_at).map((t) => (
                <tr key={t.id}>
                  <td className="!text-slate-200">{t.symbol}</td><td>{fmt(t.amount, 6)}</td>
                  <td>{fmt(t.entry_price, 4)}</td><td>{fmt(t.exit_price ?? 0, 4)}</td>
                  <td>{fmt(t.entry_fee + t.exit_fee, 4)}</td>
                  <td className={t.pnl >= 0 ? 'text-accent' : 'text-danger'}>{fmt(t.pnl)}</td>
                  <td className="max-w-[240px] truncate">{String(t.exit_reason ?? '')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <Empty>No closed trades yet.</Empty>}
      </Card>
    </div>
  )
}
