import { useCallback } from 'react'
import { useState } from 'react'
import { clearToken, endpoints, getToken, post } from '../services/api'
import { Badge, Card, ErrorBox, usePolling } from '../components/ui'

export default function Settings() {
  const config = usePolling(useCallback(() => endpoints.config(), []), 60000)
  const health = usePolling(useCallback(() => endpoints.health(), []), 15000)
  const events = usePolling(useCallback(() => endpoints.events(), []), 30000)
  const mode = usePolling(useCallback(() => endpoints.mode(), []), 15000)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')

  const switchMode = async (target: 'PAPER' | 'LIVE') => {
    setBusy(true); setNotice('')
    try {
      await post('/system/mode', { reason: target })
      setNotice(`Запрос на ${target} принят. Будет применён в ближайшем цикле, если пройдены ворота.`)
      mode.reload()
    } catch (e) { setNotice(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  const promote = async () => {
    setBusy(true); setNotice('')
    try {
      await post('/learning/promote', { reason: 'I ACCEPT LIVE RISK' })
      setNotice('Запрос на перенос уроков в LIVE принят.')
      mode.reload()
    } catch (e) { setNotice(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  return (
    <div className="space-y-4">
      <ErrorBox error={config.error || health.error || events.error} onRetry={() => { config.reload(); health.reload(); events.reload() }} />
      <div>
        <h1 className="text-xl font-semibold text-slate-100">Settings & Diagnostics</h1>
        <p className="text-xs text-muted">Secrets are never returned by the API. Configure them in the server environment only.</p>
      </div>

      {notice && <p className="rounded-lg border border-line bg-panel2 p-3 text-sm text-slate-300">{notice}</p>}

      <Card title="Торговый режим" subtitle="Переключатель в боте и здесь использует одни и те же ворота безопасности">
        <div className="flex flex-wrap items-center gap-3">
          <Badge tone={mode.data?.mode === 'LIVE' ? 'warn' : 'good'}>
            {mode.data?.mode || 'PAPER'}
          </Badge>
          <span className="text-xs text-muted">
            Ворота LIVE: {mode.data?.eligibility?.eligible ? 'открыты' : 'закрыты'}
          </span>
          <button className="btn" disabled={busy} onClick={() => switchMode('PAPER')}>🧪 Симуляция</button>
          <button className="btn" disabled={busy} onClick={() => switchMode('LIVE')}>💵 Реальные сделки</button>
          <button className="btn" disabled={busy || mode.data?.live_learning_promotion} onClick={promote}>
            🧠 Перенести уроки в LIVE
          </button>
        </div>
        <p className="mt-3 text-xs text-muted">
          LIVE не включится без 30 дней PAPER, одобрения владельца, флагов окружения и проверки риска.
          Без приватных ключей биржи реальные ордера отклоняются Execution Engine.
        </p>
      </Card>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="Public configuration">
          <dl className="space-y-2 text-sm">
            {Object.entries(config.data || {}).filter(([k]) => k !== 'risk_limits').map(([k, v]) => (
              <div key={k} className="flex justify-between gap-3">
                <dt className="text-muted">{k.replace(/_/g, ' ')}</dt>
                <dd className="font-mono text-slate-200">{String(v)}</dd>
              </div>
            ))}
          </dl>
        </Card>

        <Card title="Component health" subtitle="Critical failures degrade the system and block new orders">
          <div className="space-y-2">
            {(health.data?.components || []).map((c) => (
              <div key={c.name} className="flex items-center justify-between rounded-lg border border-line bg-panel2 px-3 py-2">
                <span className="font-mono text-sm text-slate-200">{c.name}</span>
                <span className={`text-xs ${c.healthy ? 'text-accent' : 'text-danger'}`}>
                  {c.healthy ? 'OK' : `FAIL · ${c.detail}`}
                </span>
              </div>
            ))}
          </div>
        </Card>
      </div>

      <Card title="System events">
        <div className="max-h-80 overflow-auto">
          <table className="table">
            <thead><tr><th>Time</th><th>Level</th><th>Event</th><th>Message</th></tr></thead>
            <tbody>
              {(events.data || []).map((e, i) => (
                <tr key={`${e.ts}-${i}`}>
                  <td>{new Date(e.ts).toLocaleString('ru-RU')}</td>
                  <td>{e.level}</td><td>{e.event}</td>
                  <td className="max-w-[400px] truncate">{e.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title="Local session">
        <p className="text-sm text-muted">
          API token is stored only in this browser's localStorage. Current state: {getToken() ? 'configured' : 'not configured'}.
        </p>
        <button className="btn mt-3" onClick={() => { clearToken(); window.location.reload() }}>Clear local token</button>
      </Card>
    </div>
  )
}
