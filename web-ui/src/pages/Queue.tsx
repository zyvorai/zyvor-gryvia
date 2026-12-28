// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api } from '@/lib/api'
import { secondsLabel, type QueueRow } from '@/lib/efficiency'
import { formatNumber } from '@/lib/format'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import { useTableState } from '@/hooks/useTableState'
import type { SortAccessor } from '@/lib/tableState'
import DataTable, { type Column } from '@/components/DataTable'
import CountUp from '@/components/CountUp'
import PageHero from '@/components/PageHero'
import WhyWaiting from '@/components/WhyWaiting'
import { EmptyState, ErrorState, Skeleton } from '@/components/StateViews'

const SORTS: Record<string, SortAccessor<QueueRow>> = { position: (r) => r.position, name: (r) => r.name, gpus: (r) => r.gpus, priority: (r) => r.priority, wait: (r) => r.waitingSeconds ?? -1 }
const WINDOWS = [1, 7, 30]

export default function Queue() {
  useDocumentTitle('Queue')
  const [days, setDays] = useState(7)
  const [asked, setAsked] = useState<{ name: string; namespace: string } | null>(null)
  const queue = useQuery({ queryKey: ['queue'], queryFn: api.getQueue, refetchInterval: 15000 })
  const stats = useQuery({ queryKey: ['queue-stats', days], queryFn: () => api.getQueueStats(days), refetchInterval: 60000 })
  const table = useTableState({ rows: queue.data?.items, searchText: (r: QueueRow) => `${r.name} ${r.tenant} ${r.queue} ${r.reason ?? ''}`, sortAccessors: SORTS, defaultSort: { key: 'position', dir: 'asc' }, pageSize: 12 })

  const hero = <PageHero eyebrow="Queue" title="Who is waiting, and for how long." lede="Jobs that have not started, in the order they are considered: highest priority first, then oldest. Positions are cluster-wide; you see your own jobs." />
  if (queue.isLoading) {
    return (
      <>
        {hero}
        <Skeleton rows={4} />
      </>
    )
  }
  if (queue.isError && !queue.data) {
    return (
      <>
        <PageHero eyebrow="Queue" title="Queue unavailable." tint="red" />
        <ErrorState title="Could not load the queue." error={queue.error} onRetry={() => queue.refetch()} retrying={queue.isRefetching} />
      </>
    )
  }

  const cols: Column<QueueRow>[] = [
    { key: 'position', header: '#', sortable: true, numeric: true, render: (r) => r.position + 1 },
    { key: 'name', header: 'Job', sortable: true, render: (r) => <Link className="mono" to={`/jobs/${encodeURIComponent(r.name)}`}>{r.namespace}/{r.name}</Link> },
    { key: 'queue', header: 'Queue', render: (r) => <span className="mono">{r.queue}</span> },
    { key: 'gpus', header: 'GPUs', sortable: true, numeric: true, render: (r) => r.gpus },
    { key: 'priority', header: 'Priority', sortable: true, numeric: true, render: (r) => r.priority },
    { key: 'ahead', header: 'GPUs ahead', numeric: true, render: (r) => r.gpusAhead },
    { key: 'wait', header: 'Waiting', sortable: true, numeric: true, render: (r) => secondsLabel(r.waitingSeconds) },
    {
      key: 'reason',
      header: 'Why',
      render: (r) => (
        <>
          {r.reason ?? <span className="faint">—</span>}{' '}
          <button type="button" className="btn-secondary" aria-label={`Why is ${r.namespace}/${r.name} waiting?`} onClick={() => setAsked({ name: r.name, namespace: r.namespace })}>
            Explain
          </button>
        </>
      ),
    },
  ]
  const o = stats.data?.overall

  return (
    <>
      {hero}
      <div className="grid">
        <section className="span3" aria-label="Summary">
          <div className="apple-metric-band">
            <div>
              <span>Waiting jobs</span>
              <b><CountUp value={queue.data?.waiting} format={formatNumber} /></b>
            </div>
            <div>
              <span>GPUs waiting</span>
              <b><CountUp value={queue.data?.gpusWaiting} format={formatNumber} /></b>
            </div>
            <div>
              <span>Oldest wait</span>
              <b>{secondsLabel(queue.data?.oldestWaitSeconds)}</b>
            </div>
            <div>
              <span>Typical wait ({days}d, p90)</span>
              <b>{secondsLabel(o?.p90Seconds)}</b>
            </div>
          </div>
        </section>
        <section className="card span3">
          <p className="eyebrow">Line</p>
          <h2 className="card-title">Waiting jobs</h2>
          {queue.isError && <ErrorState title="Could not refresh the queue; showing the last data." error={queue.error} onRetry={() => queue.refetch()} retrying={queue.isRefetching} />}
          <DataTable caption="Jobs waiting to start" columns={cols} state={table} rowKey={(r) => `${r.namespace}/${r.name}`} searchLabel="Search the queue" empty={<EmptyState title="Nothing is waiting.">Every job has started or finished.</EmptyState>} />
          {queue.data?.truncated && <p className="faint">Showing the first {queue.data.items.length} of {queue.data.waiting}.</p>}
        </section>
        {asked && <WhyWaiting key={`${asked.namespace}/${asked.name}`} name={asked.name} namespace={asked.namespace} always />}
        <section className="card span3">
          <p className="eyebrow">Wait times</p>
          <h2 className="card-title">How long started jobs waited</h2>
          <div className="toolbar" role="group" aria-label="Window">
            {WINDOWS.map((d) => (
              <button key={d} type="button" className={d === days ? 'primary' : 'btn-secondary'} aria-pressed={d === days} onClick={() => setDays(d)}>
                {d === 1 ? '24 hours' : `${d} days`}
              </button>
            ))}
          </div>
          {stats.isError ? (
            <ErrorState title="Could not load wait times." error={stats.error} onRetry={() => stats.refetch()} retrying={stats.isRefetching} />
          ) : !stats.data ? (
            <Skeleton rows={2} />
          ) : stats.data.byQueue.length === 0 ? (
            <EmptyState title="No jobs started in this window.">Wait times appear once jobs have started.</EmptyState>
          ) : (
            <div className="table-wrap">
              <table>
                <caption className="sr-only">Wait before start, by queue</caption>
                <thead>
                  <tr>
                    <th scope="col">Queue</th>
                    <th scope="col" className="num">Started</th>
                    <th scope="col" className="num">p50</th>
                    <th scope="col" className="num">p90</th>
                    <th scope="col" className="num">Max</th>
                  </tr>
                </thead>
                <tbody>
                  {stats.data.byQueue.map((q) => (
                    <tr key={q.queue}>
                      <td className="mono">{q.queue}</td>
                      <td className="num">{formatNumber(q.started)}</td>
                      <td className="num">{secondsLabel(q.p50Seconds)}</td>
                      <td className="num">{secondsLabel(q.p90Seconds)}</td>
                      <td className="num">{secondsLabel(q.maxSeconds)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </>
  )
}
