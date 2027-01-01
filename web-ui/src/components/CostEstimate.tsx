// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { budgetLine, priceLine, quotaLine, totalLine, type EstimateRequest } from '@/lib/estimate'

/** Cost, budget and quota headroom of what the form currently asks for. Advice only. */
export default function CostEstimate({ request }: { request: EstimateRequest }) {
  // Wait for typing to pause; the key is the serialised request.
  const wanted = JSON.stringify(request)
  const [key, setKey] = useState(wanted)
  useEffect(() => {
    const t = setTimeout(() => setKey(wanted), 400)
    return () => clearTimeout(t)
  }, [wanted])
  const { data: e, isError } = useQuery({ queryKey: ['estimate', key], queryFn: () => api.estimate(JSON.parse(key) as EstimateRequest), retry: false })

  if (isError) return <p className="faint" role="status">Cost estimate unavailable.</p>
  if (!e?.price) return <p className="faint" role="status">Estimating cost…</p>
  const total = totalLine(e)
  return (
    <div className="stack" role="status" aria-label="Cost estimate">
      <b>{priceLine(e)}</b>
      {total && <span>{total}</span>}
      {e.budgets.map((b) => (
        <small key={`${b.kind}/${b.name}/${b.unit}`} className={b.exceeds ? 'warning' : 'faint'}>
          {budgetLine(b)}
          {b.exceeds ? ' This would exceed it.' : ''}
        </small>
      ))}
      {!e.budgetsAvailable && <small className="warning">Budgets could not be read.</small>}
      {e.budgetsAvailable && e.budgets.length === 0 && <small className="faint">No budget covers namespace {e.namespace}.</small>}
      {e.quotas.map((q) => (
        <small key={`${q.kind}/${q.name}`} className={q.exceeds ? 'warning' : 'faint'}>
          {quotaLine(q)}
          {q.exceeds ? ' This request does not fit.' : ''}
        </small>
      ))}
      {!e.quotasAvailable && <small className="warning">Quotas could not be read.</small>}
      {e.notes.map((n) => (
        <small key={n} className="faint">
          {n}
        </small>
      ))}
    </div>
  )
}
