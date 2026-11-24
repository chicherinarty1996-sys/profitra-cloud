import { useCallback } from 'react'
import { endpoints } from '../services/api'
import { Badge, Card, Empty, ErrorBox, fmt, usePolling } from '../components/ui'

export default function Risk() {
  const limits = usePolling(useCallback(() => endpoints.riskLimits(), []), 30000)
  const status = usePolling(useCallback(() => endpoints.riskStatus(), []), 15000)
  const events = usePolling(useCallback(() => endpoints.riskEvents(), []), 15000)
  const error = limits.error || status.error || events.error
  const reload = () => { limits.reload(); status.reload(); events.reload() }

  const eligibility = (status.data?.eligibility || {}) as Record<string, boolean | number>

  return (
    <div className="space-y-4">
      <ErrorBox error={error} onRetry={reload} />
      <div>
        <h1 className="text-xl font-semibold text-slate-100">Risk Management</h1>
        <p className="text-xs text-muted">Independent module · limits are immutable at runtime and cannot be changed by AI, API or Telegram</p>
      </div>

      <div className="grid gap-4 xl:grid-cols-3">
        <Card title="Hard limits">
          <dl className="space-y-2 text-sm">
            {Object.entries(limits.data || {}).map(([k, v]) => (
              <div key={k} className="flex justify-between gap-3">
                <dt className="text-muted">{k.replace(/_/g, ' ')}</dt>
                <dd className="font-mono text-slate-200">{typeof v === 'boolean' ? (v ? 'yes' : 'no') : String(v)}</dd>
              </div>
            ))}
          </dl>
        </Card>

        <Card title="Current exposure">
          <dl className="space-y-2 text-sm">
            <div className="flex justify-between"><dt className="text-muted">Equity</dt><dd className="font-mono">{fmt(Number(status.data?.equity || 0))}</dd></div>
            <div className="flex justify-between"><dt className="text-muted">Drawdown</dt><dd className="font-mono">{fmt(Number(status.data?.drawdown_pct || 0))}%</dd></div>
            <div className="flex justify-between"><dt className="text-muted">New orders</dt><dd>{status.data?.can_trade ? <Badge tone="good">ALLOWED</Badge> : <Badge tone="bad">BLOCKED</Badge>}</dd></div>
            <div className="flex justify-between"><dt className="text-muted">LIVE eligible</dt><dd>{eligibility.eligible ? <Badge tone="warn">YES</Badge> : <Badge>NO</Badge>}</dd></div>
          </dl>
          <p className="mt-4 text-xs text-muted">
            LIVE requires: environment flag, trading mode, explicit env flag, owner approval in DB,
            30 paper days and a running system. No single gate can enable it alone.
          </p>
        </Card>

        <Card title="Blocked operations" subtitle="Stored with full reason and check results">
          {events.data?.length ? (
            <div className="space-y-2">
              {events.data.slice(0, 12).map((e) => (
                <div key={e.ts} className="rounded-lg border border-line bg-panel2 p-2.5">
                  <div className="flex justify-between">
                    <Badge tone={e.decision === 'APPROVED' ? 'good' : 'bad'}>{e.decision}</Badge>
                    <span className="text-[10px] text-muted">{new Date(e.ts).toLocaleTimeString('ru-RU')}</span>
                  </div>
                  <p className="mt-1 text-xs text-slate-300">{e.reason}</p>
                </div>
              ))}
            </div>
          ) : <Empty>No blocked operations recorded.</Empty>}
        </Card>
      </div>
    </div>
  )
}
