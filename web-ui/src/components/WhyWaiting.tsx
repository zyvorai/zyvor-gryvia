// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { quotaFigures, type JobWhy, type QueueExplanation } from '@/lib/why'
import Progress from '@/components/Progress'
import { ErrorState, Skeleton } from '@/components/StateViews'

/**
 * Why a job is waiting and what would unblock it (GET /api/jobs/{name}/why). Renders nothing for a job that is not
 * waiting, unless `always` is set (the Queue page, where the user asked about this job).
 */
export default function WhyWaiting({ name, namespace, always = false }: { name: string; namespace?: string; always?: boolean }) {
  const q = useQuery({ queryKey: ['job-why', namespace ?? '', name], queryFn: () => api.getJobWhy(name, namespace), refetchInterval: 15000, retry: 1 })
  const data = q.data
  if (!always && (q.isLoading || (data && !data.waiting))) return null

  return (
    <section className="card span3" aria-label={`Why ${name} is waiting`}>
      <p className="eyebrow">WAITING</p>
      <h2 className="card-title">{data?.cause?.title ?? (data && !data.waiting ? 'This job is not waiting' : 'Why it is waiting')}</h2>
      {q.isError && !data ? (
        <ErrorState title="Could not work out why this job is waiting." error={q.error} onRetry={() => q.refetch()} retrying={q.isRefetching} />
      ) : !data ? (
        <Skeleton rows={2} />
      ) : data.cause ? (
        <Answer data={data} />
      ) : (
        <p className="faint">{name} is {data.phase.toLowerCase()}.</p>
      )}
    </section>
  )
}

function Answer({ data }: { data: JobWhy }) {
  const cause = data.cause!
  const ahead = data.jobsAhead
  return (
    <div className="stack">
      {cause.detail && <p className="muted">{cause.detail}</p>}
      <p>
        <b>Suggested action: </b>
        {cause.action ?? <span className="faint">none. Nothing read from the cluster says what would unblock it.</span>}
      </p>
      {data.queue && <QuotaBar queue={data.queue} />}
      {ahead && (
        <p>
          {ahead.jobs === 0 ? 'No waiting jobs ahead' : `${ahead.jobs} waiting job${ahead.jobs === 1 ? '' : 's'} ahead (${ahead.gpus} GPU${ahead.gpus === 1 ? '' : 's'})`} in queue <span className="mono">{ahead.queue}</span>.
        </p>
      )}
      {data.also.length > 0 && (
        <div>
          <p className="faint">Also in the way</p>
          <ul className="stack list-plain">
            {data.also.map((c) => (
              <li key={c.category}>
                <b>{c.title}.</b> {c.detail}
              </li>
            ))}
          </ul>
        </div>
      )}
      {data.notes.map((n) => (
        <p key={n} className="faint">{n}</p>
      ))}
    </div>
  )
}

function QuotaBar({ queue }: { queue: QueueExplanation }) {
  const figures = quotaFigures(queue)
  if (!figures) return null
  const { used, nominal, borrowed, max } = figures
  const label = `${used} of ${nominal} GPUs used${borrowed > 0 ? `, ${borrowed} borrowed` : ''}`
  return (
    <div>
      <p className="faint">
        Quota of queue <span className="mono">{queue.clusterQueue}</span>
        {queue.cohort && <> (cohort <span className="mono">{queue.cohort}</span>)</>}
      </p>
      <Progress value={used} max={max} label={label} tone={used >= nominal ? 'warn' : 'ok'} />
      <p>
        Used <b>{used}</b> · Nominal <b>{nominal}</b> · Borrowed <b>{borrowed}</b>
      </p>
    </div>
  )
}
