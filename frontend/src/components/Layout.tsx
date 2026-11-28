import { useState, type ReactNode } from 'react'
import { getControlToken, getToken, setControlToken, setToken } from '../services/api'

const NAV = [
  { id: 'dashboard', label: 'Dashboard', icon: '◈' },
  { id: 'markets', label: 'Markets', icon: '≋' },
  { id: 'trading', label: 'Trading', icon: '⇄' },
  { id: 'strategies', label: 'Strategy Lab', icon: '⚗' },
  { id: 'risk', label: 'Risk Management', icon: '⛨' },
  { id: 'learning', label: 'Self-Learning', icon: '✧' },
  { id: 'settings', label: 'Settings', icon: '⚙' },
]

export function Layout({ page, onNavigate, children, status }: {
  page: string
  onNavigate: (id: string) => void
  children: ReactNode
  status?: string
}) {
  const [tokenInput, setTokenInput] = useState('')
  const [controlInput, setControlInput] = useState('')
  const [hasToken, setHasToken] = useState(Boolean(getToken()))
  const [hasControl, setHasControl] = useState(Boolean(getControlToken()))
  const [mobileOpen, setMobileOpen] = useState(false)

  const save = () => {
    if (tokenInput.trim()) setToken(tokenInput)
    if (controlInput.trim()) setControlToken(controlInput)
    setHasToken(Boolean(getToken()))
    setHasControl(Boolean(getControlToken()))
    setTokenInput('')
    setControlInput('')
    window.location.reload()
  }

  return (
    <div className="min-h-screen lg:flex">
      <aside className={`${mobileOpen ? 'block' : 'hidden'} w-full border-b border-line bg-panel lg:block lg:w-60 lg:border-b-0 lg:border-r`}>
        <div className="flex items-center gap-3 p-5">
          <div className="grid h-9 w-9 place-items-center rounded-lg bg-accent font-bold text-base">P</div>
          <div>
            <div className="font-bold tracking-widest text-slate-100">PROFITRA</div>
            <div className="text-[10px] uppercase tracking-widest text-muted">Autonomous trading</div>
          </div>
        </div>
        <nav className="space-y-1 p-3">
          {NAV.map((item) => (
            <button
              key={item.id}
              onClick={() => { onNavigate(item.id); setMobileOpen(false) }}
              className={`flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm transition ${
                page === item.id ? 'bg-accent/10 text-accent' : 'text-slate-400 hover:bg-white/5 hover:text-slate-100'
              }`}
            >
              <span className="w-5 text-center text-base">{item.icon}</span>
              {item.label}
            </button>
          ))}
        </nav>
        <div className="mx-3 my-4 rounded-lg border border-line bg-panel2 p-3 text-xs text-muted">
          <div className="mb-1 font-semibold text-slate-300">Safety first</div>
          LIVE trading is blocked until all gates are open and the owner explicitly approves it.
          No guaranteed profit.
        </div>
      </aside>

      <div className="min-w-0 flex-1">
        <header className="flex items-center justify-between border-b border-line bg-base/80 px-5 py-4 backdrop-blur">
          <div className="flex items-center gap-3">
            <button className="btn lg:hidden" onClick={() => setMobileOpen((v) => !v)}>☰</button>
            <div>
              <div className="text-xs uppercase tracking-wider text-muted">System status</div>
              <div className="font-mono text-sm text-slate-200">{status || 'connecting…'}</div>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {(!hasToken || !hasControl) && (
              <div className="hidden items-center gap-2 sm:flex">
                {!hasToken && (
                  <input
                    type="password"
                    value={tokenInput}
                    onChange={(e) => setTokenInput(e.target.value)}
                    onKeyDown={(e) => e.key === 'Enter' && save()}
                    placeholder="Read token"
                    className="w-36 rounded-lg border border-line bg-panel px-3 py-2 text-xs outline-none focus:border-accent"
                  />
                )}
                {!hasControl && (
                  <input
                    type="password"
                    value={controlInput}
                    onChange={(e) => setControlInput(e.target.value)}
                    onKeyDown={(e) => e.key === 'Enter' && save()}
                    placeholder="Control token"
                    className="w-36 rounded-lg border border-line bg-panel px-3 py-2 text-xs outline-none focus:border-accent"
                  />
                )}
                <button className="btn" onClick={save}>Save</button>
              </div>
            )}
            <span className="badge bg-accent/10 text-accent" title="Виртуальные деньги, реальные рыночные цены">
              PAPER · SIMULATION
            </span>
          </div>
        </header>
        <main className="space-y-4 p-4 lg:p-6">{children}</main>
      </div>
    </div>
  )
}
