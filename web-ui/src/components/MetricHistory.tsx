// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api } from '@/lib/api'
import { SERIES_COLORS } from '@/lib/chartColors'
import { formatNumber } from '@/lib/format'
import {
  HISTORY_RANGES, hasGaps, historyRows, historyTime, historyValue,
  type HistoryMetric, type HistoryRange, type HistoryScope, type MetricHistory,
} from '@/lib/history'
import { ErrorState, Skeleton } from '@/components/StateViews'
import { TableCaption } from '@/components/TableCaption'

const TITLES: Record<HistoryMetric, string> = {
  utilization: 'GPU utilization',
  memory: 'GPU memory used',
  queue: 'Queued jobs',
  spend: 'Recorded spend (estimate, cumulative)',
}
const tick = { fontSize: 11, fill: 'var(--text-tertiary)' }
const tooltipStyle = { background: 'var(--bg-elevated)', border: '1px solid var(--hairline-1)', borderRadius: 'var(--radius-md)', color: 'var(--text-primary)', fontSize: 12 }

/** Time-range buttons and one chart per metric, all over the same range. */
export default function HistoryCharts({ metrics, scope, initialRange = '24h' }: { metrics: HistoryMetric[]; scope?: HistoryScope; initialRange?: HistoryRange }) {
  const [range, setRange] = useState<HistoryRange>(initialRange)
  return (
    <div className="stack">
      <div className="row" role="group" aria-label="Time range">
        {HISTORY_RANGES.map((r) => (
          <button key={r} type="button" className={r === range ? 'primary' : 'btn-secondary'} aria-pressed={r === range} onClick={() => setRange(r)}>
            {r}
          </button>
        ))}
      </div>
      <div className="formgrid">
        {metrics.map((m) => (
          <HistoryChart key={m} metric={m} range={range} scope={scope} />
        ))}
      </div>
    </div>
  )
}

function HistoryChart({ metric, range, scope }: { metric: HistoryMetric; range: HistoryRange; scope?: HistoryScope }) {
  const q = useQuery({
    queryKey: ['history', metric, range, scope?.job, scope?.node],
    queryFn: () => api.getMetricHistory(metric, range, scope),
    refetchInterval: 60000,
  })
  return (
    <div>
      <h3>{TITLES[metric]}</h3>
      {q.data ? (
        <HistoryView data={q.data} />
      ) : q.isError ? (
        <ErrorState title="Could not load this history." error={q.error} onRetry={() => q.refetch()} retrying={q.isRefetching} />
      ) : (
        <Skeleton rows={4} />
      )}
    </div>
  )
}

/** More lines than colors would repeat a color; the rest stay in the table. */
const MAX_LINES = SERIES_COLORS.length

export function HistoryView({ data: h }: { data: MetricHistory }) {
  if (!h.available) return <p className="muted">No data: {h.reason ?? 'no samples'}.</p>
  const rows = historyRows(h)
  const title = TITLES[h.metric]
  const drawn = h.series.slice(0, MAX_LINES)
  const axis = (v: number) => (h.unit === 'percent' ? `${v}%` : formatNumber(v))
  return (
    <div className="stack">
      <div aria-hidden="true">
        <ResponsiveContainer width="100%" height={220}>
          <LineChart data={rows} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
            <CartesianGrid stroke="var(--hairline-1)" vertical={false} />
            <XAxis dataKey="t" type="number" scale="time" domain={[h.from, h.to]} tick={tick} stroke="var(--hairline-1)" tickFormatter={(t) => historyTime(Number(t), h.range)} />
            <YAxis tick={tick} stroke="var(--hairline-1)" domain={h.unit === 'percent' ? [0, 100] : [0, 'auto']} allowDecimals={h.unit !== 'jobs'} tickFormatter={axis} width={56} />
            <Tooltip
              contentStyle={tooltipStyle}
              labelFormatter={(t) => historyTime(Number(t), h.range, true)}
              formatter={(v, name) => historyValue(Number(v), h.unit, String(name))}
            />
            {drawn.length > 1 && <Legend wrapperStyle={{ fontSize: 12, color: 'var(--text-secondary)' }} />}
            {drawn.map((s, n) => (
              <Line
                key={s.name}
                dataKey={`s${n}`}
                name={s.name}
                stroke={SERIES_COLORS[n]}
                strokeWidth={2}
                // the last two palette slots are grays of similar lightness: dashes tell them apart
                strokeDasharray={[undefined, undefined, undefined, undefined, undefined, undefined, '6 4', '2 3'][n]}
                isAnimationActive={false}
                connectNulls={false}
                // a sample with gaps on both sides has no line to be seen on
                dot={({ cx, cy, index }: { cx?: number; cy?: number; index?: number }) => {
                  const i = index ?? 0
                  const alone = s.points[i]?.v != null && s.points[i - 1]?.v == null && s.points[i + 1]?.v == null
                  return alone ? <circle key={i} cx={cx} cy={cy} r={4} fill={SERIES_COLORS[n]} /> : <g key={i} />
                }}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
      {hasGaps(h) && <p className="faint">Gaps are times without samples.</p>}
      {h.series.length > MAX_LINES && <p className="faint">The chart draws {MAX_LINES} of {h.series.length} series; the table has all of them.</p>}
      <details>
        <summary>Show as table</summary>
        <div style={{ maxHeight: 260, overflow: 'auto' }}>
          <table>
            <TableCaption>{title} over the last {h.range}; a dash is a time without a sample</TableCaption>
            <thead>
              <tr>
                <th scope="col">Time</th>
                {h.series.map((s) => (
                  <th key={s.name} scope="col">{s.name}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.t}>
                  <td>{historyTime(r.t, h.range, true)}</td>
                  {h.series.map((s, n) => (
                    <td key={s.name} className="num">
                      {r[`s${n}`] === null ? '—' : historyValue(r[`s${n}`] as number, h.unit, s.name)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  )
}
