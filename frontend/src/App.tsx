import { useCallback, useState } from 'react'
import { Layout } from './components/Layout'
import Dashboard from './pages/Dashboard'
import Markets from './pages/Markets'
import Trading from './pages/Trading'
import AIActivity from './pages/AIActivity'
import Strategies from './pages/Strategies'
import Risk from './pages/Risk'
import Learning from './pages/Learning'
import Settings from './pages/Settings'
import { endpoints } from './services/api'
import { usePolling } from './components/ui'

const PAGES: Record<string, () => JSX.Element> = {
  dashboard: Dashboard,
  markets: Markets,
  trading: Trading,
  ai: AIActivity,
  strategies: Strategies,
  risk: Risk,
  learning: Learning,
  settings: Settings,
}

export default function App() {
  const [page, setPage] = useState('dashboard')
  const status = usePolling(useCallback(() => endpoints.status(), []), 15000)
  const Page = PAGES[page] || Dashboard
  const label = status.data?.system?.status
    ? `${status.data.system.status} · ${status.data.system.trading_mode}`
    : undefined

  return (
    <Layout page={page} onNavigate={setPage} status={label}>
      <Page />
    </Layout>
  )
}
