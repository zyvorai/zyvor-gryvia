// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { formatNumber, formatPercent } from '@/lib/format'
import type { SortAccessor } from '@/lib/tableState'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import { useTableState } from '@/hooks/useTableState'
import DataTable, { type Column } from '@/components/DataTable'
import PageHero from '@/components/PageHero'
import Progress from '@/components/Progress'
import { EmptyState, ErrorState, Skeleton } from '@/components/StateViews'

interface GpuPool {
  name: string
  nodeSelector: Record<string, string>
  sharingRatio: number
  isolation: string
  overcommit: string
  maxVGpusPerCard: number
  allowedTenants: string[]
  sharingPolicyRef: string
  physicalGPUs: number
  allocatedVGpus: number
  effectiveCapacity: number
  utilization: number
  nodes: string[]
}

const SORTS: Record<string, SortAccessor<GpuPool>> = {
  name: (p) => p.name,
  physical: (p) => p.physicalGPUs,
  allocated: (p) => p.allocatedVGpus,
  capacity: (p) => p.effectiveCapacity,
  util: (p) => p.utilization,
  isolation: (p) => p.isolation,
}

const searchText = (p: GpuPool) => `${p.name} ${p.isolation} ${p.overcommit} ${p.allowedTenants.join(' ')}`

export default function Pools() {
  useDocumentTitle('GPU Pools')
  const { data, isLoading, isError, error, refetch, isRefetching } = useQuery({
    queryKey: ['pools'],
    queryFn: api.getPools,
    refetchInterval: 30000,
  })
  const table = useTableState({ rows: data as GpuPool[] | undefined, searchText, sortAccessors: SORTS, defaultSort: { key: 'name', dir: 'asc' }, pageSize: 12 })

  const hero = <PageHero eyebrow="Pools" title="GPU pools." lede="Shared GPU capacity with configurable sharing ratio, isolation mode and overcommit policy. Jobs opt in with the gryvia.io/gpu-pool annotation." />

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
        <PageHero eyebrow="Pools" title="Pools unavailable." tint="red" />
        <ErrorState title="Could not load GPU pools." error={error} onRetry={() => refetch()} retrying={isRefetching} />
      </>
    )
  }

  const columns: Column<GpuPool>[] = [
    { key: 'name', header: 'Pool', sortable: true, render: (p) => <span className="mono">{p.name}</span> },
    { key: 'physical', header: 'Physical', sortable: true, numeric: true, render: (p) => formatNumber(p.physicalGPUs) },
    { key: 'allocated', header: 'Allocated', sortable: true, numeric: true, render: (p) => formatNumber(p.allocatedVGpus) },
    { key: 'capacity', header: 'Capacity', sortable: true, numeric: true, render: (p) => formatNumber(p.effectiveCapacity) },
    {
      key: 'util',
      header: 'Utilization',
      sortable: true,
      render: (p) => (
        <div>
          <Progress value={p.utilization * 100} label={`${p.name} utilization`} />
          <span className="faint">{formatPercent(p.utilization)}</span>
        </div>
      ),
    },
    { key: 'isolation', header: 'Isolation', sortable: true, render: (p) => p.isolation || '—' },
    { key: 'overcommit', header: 'Overcommit', render: (p) => p.overcommit || 'none' },
    { key: 'tenants', header: 'Tenants', render: (p) => (p.allowedTenants.length ? p.allowedTenants.join(', ') : 'all') },
    { key: 'nodes', header: 'Nodes', numeric: true, render: (p) => formatNumber(p.nodes.length) },
  ]

  return (
    <>
      {hero}
      <div className="grid">
        {isError && (
          <div className="span3">
            <ErrorState title="Could not refresh pools; showing the last data." error={error} onRetry={() => refetch()} retrying={isRefetching} />
          </div>
        )}
        <section className="card span3">
          <p className="eyebrow">Pools</p>
          <h2 className="card-title">Shared GPU capacity</h2>
          <DataTable
            caption="GPU pools"
            columns={columns}
            state={table}
            rowKey={(p) => p.name}
            searchLabel="Search pools"
            empty={<EmptyState title="No pools.">Create a GryviaGpuPool to group GPU nodes with a sharing ratio and isolation mode.</EmptyState>}
          />
        </section>
      </div>
    </>
  )
}
