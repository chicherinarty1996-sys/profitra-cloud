import { useCallback } from 'react'
import { endpoints } from '../services/api'
import { Badge, Card, Empty, ErrorBox, usePolling } from '../components/ui'

export default function AIActivity() {
  const activity = usePolling(useCallback(() => endpoints.activity(), []), 15000)
  const decisions = usePolling(useCallback(() => endpoints.decisions(), []), 15000)
  const news = usePolling(useCallback(() => endpoints.news(), []), 30000)
  const error = activity.error || decisions.error || news.error
  const reload = () => { activity.reload(); decisions.reload(); news.reload() }

  return (
    <div className="space-y-4">
      <ErrorBox error={error} onRetry={reload} />
      <div>
        <h1 className="text-xl font-semibold text-slate-100">AI Activity</h1>
        <p className="text-xs text-muted">Explainable research trail · LLM is advisory only and cannot change risk limits</p>
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="Hypotheses & decisions" subtitle="Persisted with sources, rationale and risk outcome">
          {decisions.data?.length ? (
            <div className="space-y-3">
              {decisions.data.slice(0, 12).map((d) => (
                <div key={d.id} className="rounded-lg border border-line bg-panel2 p-3">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-slate-100">{d.symbol}</span>
                    <div className="flex gap-2">
                      <Badge tone={d.decision === 'LONG' ? 'good' : d.decision === 'SHORT' ? 'warn' : 'neutral'}>{d.decision}</Badge>
                      <Badge>{String(d.outcome?.source || 'unknown')}</Badge>
                    </div>
                  </div>
                  <p className="mt-2 text-xs text-slate-300">{d.hypothesis}</p>
                  <p className="mt-1 text-[11px] text-muted">{new Date(d.ts).toLocaleString('ru-RU')}</p>
                </div>
              ))}
            </div>
          ) : <Empty>No hypotheses recorded yet.</Empty>}
        </Card>

        <Card title="Module activity" subtitle="Scanner, analyst, strategies, risk and portfolio">
          {activity.data?.length ? (
            <table className="table">
              <thead><tr><th>Time</th><th>Module</th><th>Action</th><th>Status</th></tr></thead>
              <tbody>
                {activity.data.slice(0, 20).map((a, i) => (
                  <tr key={`${a.ts}-${i}`}>
                    <td>{new Date(a.ts).toLocaleTimeString('ru-RU')}</td>
                    <td className="!text-slate-200">{a.module}</td>
                    <td className="max-w-[220px] truncate">{a.action}</td>
                    <td><Badge tone={a.status === 'OK' ? 'good' : 'warn'}>{a.status}</Badge></td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Empty>No activity logged yet.</Empty>}
        </Card>
      </div>

      <Card title="News feed" subtitle="Untrusted external claims are never presented as verified facts">
        {news.data?.length ? (
          <div className="space-y-2">
            {news.data.slice(0, 12).map((n, i) => (
              <div key={i} className="flex items-start justify-between gap-4 rounded-lg border border-line bg-panel2 p-3">
                <div>
                  <div className="text-sm text-slate-200">{n.title}</div>
                  <div className="mt-1 text-[11px] text-muted">{n.source}</div>
                </div>
                <div className="flex shrink-0 gap-2">
                  {n.injection_detected && <Badge tone="bad">INJECTION</Badge>}
                  <Badge tone={n.relevance > 0.5 ? 'good' : 'neutral'}>relevance {n.relevance}</Badge>
                </div>
              </div>
            ))}
          </div>
        ) : <Empty>News ingestion is disabled or no new items were found.</Empty>}
      </Card>
    </div>
  )
}
