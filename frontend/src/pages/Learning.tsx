import { useCallback } from 'react'
import { endpoints } from '../services/api'
import { Badge, Card, Empty, ErrorBox, fmt, usePolling } from '../components/ui'

export default function Learning() {
  const learning = usePolling(useCallback(() => endpoints.learning(), []), 30000)
  const report = learning.data

  return (
    <div className="space-y-4">
      <ErrorBox error={learning.error} onRetry={learning.reload} />
      <div>
        <h1 className="text-xl font-semibold text-slate-100">Self-Learning</h1>
        <p className="text-xs text-muted">
          Уроки извлекаются только из PAPER-сделок. LIVE не включаются и лимиты риска не меняются.
        </p>
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <Card title="Статус">
          <Badge tone={report?.status === 'ACTIVE' ? 'good' : 'neutral'}>
            {report?.status || '—'}
          </Badge>
          <p className="mt-2 text-xs text-muted">Режим: {report?.mode || '—'}</p>
        </Card>
        <Card title="Уроков накоплено"><div className="value">{report?.lessons?.length ?? 0}</div></Card>
        <Card title="Разобрано сделок"><div className="value">{report?.trades_analysed ?? 0}</div></Card>
      </div>

      <Card title="Правила, которые применяются в PAPER" subtitle="Основаны на статистике ваших же симуляций">
        {report?.lessons?.length ? (
          <div className="space-y-2">
            {report.lessons.map((l) => (
              <div key={l.id} className="rounded-lg border border-line bg-panel2 p-3">
                <div className="flex items-center justify-between gap-3">
                  <span className="font-mono text-xs text-accent">{l.category}: {l.subject}</span>
                  <Badge tone={l.status === 'ACTIVE' ? 'good' : 'neutral'}>{l.status}</Badge>
                </div>
                <p className="mt-2 text-sm text-slate-200">{l.rule}</p>
                <p className="mt-1 text-xs text-muted">
                  Проб: {l.evidence?.sample ?? 0} · винрейт: {fmt((l.evidence?.win_rate ?? 0) * 100, 0)}% ·
                  средний PnL: {fmt(l.evidence?.avg_pnl, 4)}
                </p>
              </div>
            ))}
          </div>
        ) : <Empty>Пока нет устойчивых отрицательных паттернов — данных недостаточно.</Empty>}
      </Card>

      <Card title="Текущие настройки PAPER" subtitle="Автоматически выводятся из уроков">
        <dl className="space-y-2 text-sm">
          <div className="flex justify-between">
            <dt className="text-muted">Минимальная уверенность сигнала</dt>
            <dd className="font-mono">{fmt(report?.params?.min_confidence ?? 0.3, 2)}</dd>
          </div>
          <div className="flex justify-between">
            <dt className="text-muted">Сниженных весов стратегий</dt>
            <dd className="font-mono">{Object.keys(report?.params?.strategy_weights || {}).length}</dd>
          </div>
          <div className="flex justify-between">
            <dt className="text-muted">Применяется в LIVE</dt>
            <dd><Badge tone="bad">НЕТ</Badge></dd>
          </div>
        </dl>
        <p className="mt-4 text-xs text-muted">
          Прошлые результаты PAPER не гарантируют будущий результат. Перенос опыта в реальную
          торговлю требует отдельного разрешения и 30 дней симуляции.
        </p>
      </Card>
    </div>
  )
}
