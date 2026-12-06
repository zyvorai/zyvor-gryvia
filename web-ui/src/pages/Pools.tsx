// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { formatNumber, formatPercent } from '@/lib/format'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import PageHero from '@/components/PageHero'
import DataTable, { type Column } from '@/components/DataTable'
import { useTableState } from '@/hooks/useTableState'
import type { SortAccessor } from '@/lib/tableState'
import { EmptyState, ErrorState, Skeleton } from '@/components/StateViews'

export interface GpuPool {
  metadata?: { name?: string }
  spec?: {
    isolation?: string
    sharingRatio?: number
    overcommit?: string
    allowedTenants?: string[]
  }
  status?: {
    physicalGPUs?: number
    allocatedVGpus?: number
    effectiveCapacity?: number
    utilization?: number
    nodes?: string[]
  }
}

const SORTS: Record<string, SortAccessor<GpuPool>> = {
  name: (p) => p.metadata?.name ?? '',
  physical: (p) => p.status?.physicalGPUs ?? 0,
  capacity: (p) => p.status?.effectiveCapacity ?? 0,
  util: (p) => p.status?.utilization ?? 0,
}

const searchText = (p: GpuPool) => `${p.metadata?.name ?? ''} ${p.spec?.isolation ?? ''} ${p.spec?.overcommit ?? ''}`

export default function Pools() {
  useDocumentTitle('GPU Pools')
  const { data, isLoading, isError, error, refetch, isRefetching } = useQuery({
    queryKey: ['pools'],
    queryFn: api.getPools,
    refetchInterval: 30000,
  })

  const table = useTableState({ rows: data, searchText, sortAccessors: SORTS, defaultSort: { key: 'name', dir: 'asc' }, pageSize: 12 })

  const hero = <PageHero eyebrow="GPU Pools" title="GPU pools." lede="Multi-tenant pools with sharing ratio, isolation mode and overcommit policy. Jobs opt in with the gryvia.io/gpu-pool annotation." />

  if (isLoading) {
    return (
      <>
        {hero}
        <Skeleton rows={4} />
      </>
    )
  }

  if (isError && !data) {
    return (
      <>
        <PageHero eyebrow="GPU Pools" title="Pools unavailable." tint="red" />
        <ErrorState title="Could not load GPU pools." error={error} onRetry={() => refetch()} retrying={isRefetching} />
      </>
    )
  }

  const columns: Column<GpuPool>[] = [
    { key: 'name', header: 'Pool', sortable: true, render: (p) => <span className="mono">{p.metadata?.name ?? '—'}</span> },
    { key: 'isolation', header: 'Isolation', render: (p) => p.spec?.isolation ?? '—' },
    { key: 'ratio', header: 'Sharing ratio', numeric: true, render: (p) => p.spec?.sharingRatio?.toFixed(1) ?? '1.0' },
    { key: 'overcommit', header: 'Overcommit', render: (p) => p.spec?.overcommit ?? 'none' },
    { key: 'physical', header: 'Physical', sortable: true, numeric: true, render: (p) => formatNumber(p.status?.physicalGPUs ?? 0) },
    { key: 'capacity', header: 'Capacity', sortable: true, numeric: true, render: (p) => formatNumber(p.status?.effectiveCapacity ?? 0) },
    { key: 'util', header: 'Utilization', sortable: true, render: (p) => formatPercent((p.status?.utilization ?? 0) * 100) },
    { key: 'nodes', header: 'Nodes', render: (p) => (p.status?.nodes?.length ?? 0).toString() },
  ]

  return (
    <>
      {hero}
      <div className="grid">
        <section className="card span3">
          <p className="eyebrow">Pools</p>
          <h2 className="card-title">Capacity and utilization</h2>
          <DataTable
            caption="GPU pools"
            columns={columns}
            state={table}
            rowKey={(p) => p.metadata?.name ?? ''}
            searchLabel="Search pools"
            empty={<EmptyState title="No GPU pools.">Create a GryviaGpuPool to group nodes and set a sharing ratio.</EmptyState>}
          />
        </section>
      </div>
    </>
  )
}
