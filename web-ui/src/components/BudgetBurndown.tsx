// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useQuery } from '@tanstack/react-query'
import { CartesianGrid, Legend, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api } from '@/lib/api'
import { burnAmount, burnDay, burnRows, forecastSentence, type Burndown } from '@/lib/burndown'
import { ErrorState, Skeleton } from '@/components/StateViews'
import { TableCaption } from '@/components/TableCaption'

const tick = { fontSize: 11, fill: 'var(--text-tertiary)' }
const tooltipStyle = { background: 'var(--bg-elevated)', border: '1px solid var(--hairline-1)', borderRadius: 'var(--radius-md)', color: 'var(--text-primary)', fontSize: 12 }

export default function BudgetBurndown({ name }: { name: string }) {
  const q = useQuery({ queryKey: ['burndown', name], queryFn: () => api.getBurndown(name), refetchInterval: 60000 })
  if (q.isError && !q.data) return <ErrorState title="Could not load the burn-down." error={q.error} onRetry={() => q.refetch()} retrying={q.isRefetching} />
  if (!q.data) return <Skeleton rows={4} />
  return <BurndownView data={q.data} />
}

export function BurndownView({ data: b }: { data: Burndown }) {
  if (!b.available || b.limit === null) return <p className="muted">No burn-down: {b.reason ?? 'no data'}.</p>
  const rows = burnRows(b)
  const value = (v: unknown) => burnAmount(Number(v), b.unit)
  return (
    <div className="stack">
      <p>
        {burnAmount(b.limit - (b.spent ?? 0), b.unit)} of {burnAmount(b.limit, b.unit)} left.
      </p>
      <div aria-hidden="true">
        <ResponsiveContainer width="100%" height={260}>
          <LineChart data={rows} margin={{ top: 8, right: 16, left: 8, bottom: 0 }}>
            <CartesianGrid stroke="var(--hairline-1)" vertical={false} />
            <XAxis dataKey="t" type="number" scale="time" domain={['dataMin', 'dataMax']} tick={tick} stroke="var(--hairline-1)" tickFormatter={burnDay} />
            <YAxis tick={tick} stroke="var(--hairline-1)" tickFormatter={value} width={80} />
            <Tooltip contentStyle={tooltipStyle} labelFormatter={(t) => burnDay(Number(t))} formatter={value} />
            <Legend wrapperStyle={{ fontSize: 12, color: 'var(--text-secondary)' }} />
            <ReferenceLine y={0} stroke="var(--danger)" />
            <Line dataKey="actual" name="Actual remaining" stroke="var(--apple-blue)" strokeWidth={2} dot={false} isAnimationActive={false} connectNulls />
            <Line dataKey="forecast" name="Forecast (not actual)" stroke="var(--apple-blue)" strokeWidth={2} strokeDasharray="6 4" dot={false} isAnimationActive={false} connectNulls />
          </LineChart>
        </ResponsiveContainer>
      </div>
      <p className="muted">{forecastSentence(b)}</p>
      <details>
        <summary>Show as table</summary>
        <table>
          <TableCaption>Remaining budget of {b.name} by day; forecast rows are marked</TableCaption>
          <thead>
            <tr>
              <th scope="col">Date (UTC)</th>
              <th scope="col">Actual remaining</th>
              <th scope="col">Forecast remaining</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.t}>
                <td>{burnDay(r.t)}</td>
                <td className="num">{r.actual === undefined ? '—' : value(r.actual)}</td>
                <td className="num">{r.forecast === undefined ? '—' : value(r.forecast)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
      <p className="faint">
        What a limit does: a blocking budget refuses new and still-queued jobs. Jobs already running are not stopped and keep
        adding to the spend, so it can pass the limit.
      </p>
    </div>
  )
}
