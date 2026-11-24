import { useEffect, useState, type ReactNode } from 'react'

export function Card({ title, subtitle, children, actions }: {
  title: string; subtitle?: string; children: ReactNode; actions?: ReactNode
}) {
  return (
    <section className="card">
      <div className="mb-4 flex items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-200">{title}</h2>
          {subtitle && <p className="mt-1 text-xs text-muted">{subtitle}</p>}
        </div>
        {actions}
      </div>
      {children}
    </section>
  )
}

export function Stat({ label, value, sub, tone = 'default' }: {
  label: string; value: string; sub?: string; tone?: 'default' | 'good' | 'bad' | 'warn'
}) {
  const color = tone === 'good' ? 'text-accent' : tone === 'bad' ? 'text-danger' :
    tone === 'warn' ? 'text-warn' : 'text-slate-100'
  return (
    <div className="card">
      <div className="label">{label}</div>
      <div className={`value mt-2 ${color}`}>{value}</div>
      {sub && <div className="mt-1 text-xs text-muted">{sub}</div>}
    </div>
  )
}

export function Badge({ children, tone = 'neutral' }: {
  children: ReactNode; tone?: 'neutral' | 'good' | 'bad' | 'warn'
}) {
  const cls = tone === 'good' ? 'bg-accent/15 text-accent' :
    tone === 'bad' ? 'bg-danger/15 text-danger' :
      tone === 'warn' ? 'bg-warn/15 text-warn' : 'bg-slate-500/15 text-slate-300'
  return <span className={`badge ${cls}`}>{children}</span>
}

export function ErrorBox({ error, onRetry }: { error: string | null; onRetry?: () => void }) {
  if (!error) return null
  return (
    <div className="mb-4 flex items-center justify-between rounded-lg border border-danger/40 bg-danger/10 p-3 text-sm text-danger">
      <span>{error}</span>
      {onRetry && <button className="btn btn-danger !py-1" onClick={onRetry}>Повторить</button>}
    </div>
  )
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-8 text-center text-sm text-muted">{children}</p>
}

export function fmt(n: number | undefined, digits = 2) {
  return (n ?? 0).toLocaleString('ru-RU', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

export function usePolling<T>(fn: () => Promise<T>, intervalMs = 15000) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [nonce, setNonce] = useState(0)

  const reload = () => setNonce((n) => n + 1)

  useEffect(() => {
    let alive = true
    const load = async () => {
      try {
        const result = await fn()
        if (alive) { setData(result); setError(null) }
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : String(e))
      } finally {
        if (alive) setLoading(false)
      }
    }
    void load()
    const timer = setInterval(load, intervalMs)
    return () => { alive = false; clearInterval(timer) }
  }, [fn, intervalMs, nonce])

  return { data, error, loading, reload }
}
