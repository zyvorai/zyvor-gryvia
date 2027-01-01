// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { ErrorState, Skeleton } from '@/components/StateViews'
import { formatDate, formatRelative } from '@/lib/format'
import { useNow } from '@/lib/useNow'

/** What happened to a job and when, oldest first (GET /api/jobs/{name}/timeline). */
export default function JobTimelineCard({ name }: { name: string }) {
  const now = useNow()
  const q = useQuery({ queryKey: ['job-timeline', name], queryFn: () => api.getJobTimeline(name), refetchInterval: 10000, retry: 1 })
  const items = q.data?.items ?? []

  return (
    <section className="card span3" aria-label={`Timeline of ${name}`}>
      <p className="eyebrow">HISTORY</p>
      <h2 className="card-title">Timeline</h2>
      {q.isError && !q.data ? (
        <ErrorState title="Could not load the timeline." error={q.error} onRetry={() => q.refetch()} retrying={q.isRefetching} />
      ) : q.isLoading ? (
        <Skeleton rows={3} />
      ) : (
        <>
          <ol className="stack list-plain">
            {items.map((e, i) => (
              <li key={`${e.stage}-${e.time}-${e.object ?? ''}-${i}`} className="list-row">
                <span className={`dot ${e.tone === 'info' ? '' : e.tone}`} aria-hidden="true" />
                <div className="grow">
                  <b>{e.title}</b>
                  {(e.detail || e.object) && <small>{[e.detail, e.object].filter(Boolean).join(' · ')}</small>}
                </div>
                {e.time ? (
                  <time className="faint" dateTime={e.time} title={formatDate(e.time)}>
                    {formatRelative(e.time, now)}
                  </time>
                ) : (
                  <span className="faint">{e.stage === 'waiting' ? 'now' : 'time not recorded'}</span>
                )}
              </li>
            ))}
          </ol>
          {q.data?.notes.map((n) => (
            <p key={n} className="faint" role="status">
              {n}
            </p>
          ))}
          <p className="faint">Built from the job's status, its pods and Kubernetes events. Events expire, so older jobs show less.</p>
        </>
      )}
    </section>
  )
}
