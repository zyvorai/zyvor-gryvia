// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { formatDate } from '@/lib/format'
import { notify } from '@/lib/notify'
import { useNow } from '@/lib/useNow'
import type { GryviaAIJob } from '@/types'

const TERMINAL = new Set(['Succeeded', 'Failed', 'Cancelled', 'Rejected', 'Completed'])
const HOURS = [1, 4, 24, 72]

/** Idle-GPU state, "keep running" and the history of one job; renders nothing for a job never judged. */
export default function IdleGpu({ job }: { job: GryviaAIJob }) {
  const queryClient = useQueryClient()
  const [hours, setHours] = useState(4)
  const now = useNow()
  const keep = useMutation({
    mutationFn: () => api.keepJobRunning(job.metadata.name, hours),
    onSuccess: (res) => {
      notify.success(`${res.resumed ? 'Resuming' : 'Keeping'} ${job.metadata.name} until ${formatDate(res.keepUntil)}`)
      queryClient.invalidateQueries({ queryKey: ['job', job.metadata.name] })
    },
    onError: (err) => notify.error(`Could not keep ${job.metadata.name} running`, err),
  })

  const conditions = job.status?.conditions ?? []
  const reclaim = conditions.find((c) => c.type === 'IdleGPU')
  const limit = conditions.find((c) => c.type === 'IdleTimeoutActive')
  const history = [...(job.status?.idleHistory ?? [])].reverse()
  if (!reclaim && !limit && history.length === 0) return null

  const terminal = TERMINAL.has(job.status?.phase ?? '')
  // Offer the button only when something is about to happen, or has, to a job that can still run.
  const canKeep = !terminal && (reclaim?.status === 'True' || limit?.reason === 'GPUIdle')
  const keepUntil = job.metadata.annotations?.['gryvia.io/idle-keep-until']

  return (
    <section className="card span3">
      <p className="eyebrow">IDLE GPUS</p>
      <h2 className="card-title">Idle reclaim</h2>
      {!terminal && reclaim && <p role="status">{reclaim.message}</p>}
      {!terminal && limit && <p className="muted">{limit.message}</p>}
      {!terminal && keepUntil && Date.parse(keepUntil) > now && <p className="muted">Kept running until {formatDate(keepUntil)}.</p>}
      {canKeep && (
        <div className="toolbar">
          <label>
            <span className="faint">For</span>{' '}
            <select value={hours} onChange={(e) => setHours(Number(e.target.value))}>
              {HOURS.map((h) => (
                <option key={h} value={h}>
                  {h === 1 ? '1 hour' : `${h} hours`}
                </option>
              ))}
            </select>
          </label>
          <button type="button" disabled={keep.isPending} aria-busy={keep.isPending} onClick={() => keep.mutate()}>
            Keep running
          </button>
        </div>
      )}
      {history.length > 0 && (
        <ol className="stack list-plain" aria-label="Idle reclaim history">
          {history.map((e, i) => (
            <li key={`${e.time}-${e.action}-${i}`} className="list-row">
              <div className="grow">
                <b>
                  {e.action}
                  {e.by ? ` by ${e.by}` : ''}
                </b>
                {e.message && <small>{e.message}</small>}
              </div>
              <span className="faint">{formatDate(e.time)}</span>
            </li>
          ))}
        </ol>
      )}
    </section>
  )
}
