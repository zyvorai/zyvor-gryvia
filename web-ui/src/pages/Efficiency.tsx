// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { recommendationLabel, verdictTone, type RightsizingItem, type WasteRow } from '@/lib/efficiency'
import { formatMoney, formatNumber, formatPercent } from '@/lib/format'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import { useTableState } from '@/hooks/useTableState'
import type { SortAccessor } from '@/lib/tableState'
import DataTable, { type Column } from '@/components/DataTable'
import CountUp from '@/components/CountUp'
import PageHero from '@/components/PageHero'
import Progress from '@/components/Progress'
import { EmptyState, ErrorState, Skeleton } from '@/components/StateViews'

const WINDOWS = [7, 14, 30]
const WASTE_SORTS: Record<string, SortAccessor<WasteRow>> = { tenant: (r) => r.tenant, hours: (r) => r.gpuHours, util: (r) => r.utilizationPct ?? -1, wasted: (r) => r.wastedCost ?? -1 }
const SIZE_SORTS: Record<string, SortAccessor<RightsizingItem>> = { name: (r) => r.name, util: (r) => r.utilizationPct, saved: (r) => r.savedGpuHours, hours: (r) => r.hours }

export default function Efficiency() {
  useDocumentTitle('Efficiency')
  const [days, setDays] = useState(7)
  const waste = useQuery({ queryKey: ['waste', days], queryFn: () => api.getWaste(days), refetchInterval: 120000 })
  const sizing = useQuery({ queryKey: ['rightsizing', days], queryFn: () => api.getRightsizing(days), refetchInterval: 120000 })
  const wasteTable = useTableState({ rows: waste.data?.items, searchText: (r: WasteRow) => r.tenant, sortAccessors: WASTE_SORTS, defaultSort: { key: 'wasted', dir: 'desc' }, pageSize: 10 })
  const sizeTable = useTableState({ rows: sizing.data?.items, searchText: (r: RightsizingItem) => `${r.name} ${r.tenant} ${r.queue}`, sortAccessors: SIZE_SORTS, defaultSort: { key: 'saved', dir: 'desc' }, pageSize: 10 })

  const hero = <PageHero eyebrow="Efficiency" title="Where GPUs sit idle." lede="Allocated GPU hours against measured utilization, and jobs that asked for more GPUs than they used. Advice only: nothing is changed." />
  if (waste.isLoading || sizing.isLoading) {
    return (
      <>
        {hero}
        <Skeleton rows={4} />
      </>
    )
  }
  if (waste.isError && sizing.isError) {
    return (
      <>
        <PageHero eyebrow="Efficiency" title="Efficiency unavailable." tint="red" />
        <ErrorState title="Could not load the efficiency reports." error={waste.error} onRetry={() => { waste.refetch(); sizing.refetch() }} retrying={waste.isRefetching} />
      </>
    )
  }

  const t = waste.data?.totals
  const wasteCols: Column<WasteRow>[] = [
    { key: 'tenant', header: 'Tenant', sortable: true, render: (r) => <span className="mono">{r.tenant}</span> },
    { key: 'hours', header: 'GPU hours', sortable: true, numeric: true, render: (r) => formatNumber(r.gpuHours) },
    {
      key: 'util',
      header: 'Utilization',
      sortable: true,
      render: (r) =>
        r.utilizationPct === null ? (
          <span className="faint">No telemetry</span>
        ) : (
          <div>
            <Progress value={r.utilizationPct} label={`${r.tenant} GPU utilization`} tone={r.verdict === 'underused' ? 'warn' : 'ok'} />
            <span className="faint">{formatPercent(r.utilizationPct)}</span>
          </div>
        ),
    },
    { key: 'wasted', header: 'Idle cost', sortable: true, numeric: true, render: (r) => (r.wastedCost === null ? '—' : formatMoney(r.wastedCost)) },
    { key: 'verdict', header: 'Verdict', render: (r) => <span className={`pill ${verdictTone(r.verdict)}`}>{r.verdict === 'noTelemetry' ? 'no telemetry' : r.verdict}</span> },
  ]
  const sizeCols: Column<RightsizingItem>[] = [
    { key: 'name', header: 'Job', sortable: true, render: (r) => <span className="mono">{r.namespace}/{r.name}</span> },
    { key: 'gpus', header: 'Asked for', numeric: true, render: (r) => `${r.gpus} GPU${r.gpus === 1 ? '' : 's'}` },
    { key: 'util', header: 'Used', sortable: true, numeric: true, render: (r) => formatPercent(r.utilizationPct) },
    { key: 'rec', header: 'Could ask for', render: (r) => recommendationLabel(r) },
    { key: 'hours', header: 'Ran', sortable: true, numeric: true, render: (r) => `${formatNumber(r.hours)} h` },
    { key: 'saved', header: 'GPU hours saved', sortable: true, numeric: true, render: (r) => formatNumber(r.savedGpuHours) },
  ]

  return (
    <>
      {hero}
      <div className="toolbar" role="group" aria-label="Window">
        {WINDOWS.map((d) => (
          <button key={d} type="button" className={d === days ? 'primary' : 'btn-secondary'} aria-pressed={d === days} onClick={() => setDays(d)}>
            {d} days
          </button>
        ))}
      </div>
      <div className="grid">
        {t && (
          <section className="span3" aria-label="Summary">
            <div className="apple-metric-band">
              <div>
                <span>GPU hours allocated</span>
                <b>{waste.data?.items.length ? <CountUp value={t.gpuHours} format={formatNumber} /> : 'No usage records'}</b>
              </div>
              <div>
                <span>Measured utilization</span>
                <b>{t.utilizationPct === null ? 'No telemetry' : formatPercent(t.utilizationPct)}</b>
              </div>
              <div>
                <span>Idle cost</span>
                <b>{t.wastedCost === null ? 'No telemetry' : formatMoney(t.wastedCost)}</b>
              </div>
              <div>
                <span>Hours a right-size would free</span>
                <b>{!sizing.data ? 'Unavailable' : sizing.data.jobsWithTelemetry === 0 ? 'No telemetry' : <CountUp value={sizing.data.savedGpuHours} format={formatNumber} />}</b>
              </div>
            </div>
          </section>
        )}
        <section className="card span3">
          <p className="eyebrow">Waste</p>
          <h2 className="card-title">Allocated against used</h2>
          {waste.isError ? (
            <ErrorState title="Could not load the waste report." error={waste.error} onRetry={() => waste.refetch()} retrying={waste.isRefetching} />
          ) : (
            <>
              {waste.data && !waste.data.telemetry && <p className="faint">No GPU utilization telemetry yet (it comes from DCGM through Prometheus), so only allocated hours and cost are shown.</p>}
              <DataTable caption="GPU waste by tenant" columns={wasteCols} state={wasteTable} rowKey={(r) => r.tenant} searchLabel="Search tenants" empty={<EmptyState title="No GPU usage in this window.">Usage records appear once jobs have run.</EmptyState>} />
            </>
          )}
        </section>
        <section className="card span3">
          <p className="eyebrow">Right-sizing</p>
          <h2 className="card-title">Jobs that asked for too much</h2>
          {sizing.isError ? (
            <ErrorState title="Could not load right-sizing advice." error={sizing.error} onRetry={() => sizing.refetch()} retrying={sizing.isRefetching} />
          ) : (
            <>
              {sizing.data && <p className="faint">{sizing.data.jobsWithTelemetry} job(s) had utilization samples; target {formatPercent(sizing.data.targetUtilPct)}.</p>}
              <DataTable caption="Oversized jobs" columns={sizeCols} state={sizeTable} rowKey={(r) => `${r.namespace}/${r.name}`} searchLabel="Search jobs" empty={
                sizing.data?.jobsWithTelemetry === 0 ? (
                  <EmptyState title="No telemetry.">No job in this window has utilization samples, so none can be judged.</EmptyState>
                ) : (
                  <EmptyState title="Nothing oversized.">Jobs with utilization samples used about what they asked for.</EmptyState>
                )
              } />
            </>
          )}
        </section>
      </div>
    </>
  )
}
