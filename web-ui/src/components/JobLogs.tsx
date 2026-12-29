// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, type UseQueryResult } from '@tanstack/react-query'
import { api, type JobPod } from '@/lib/api'
import CopyButton from '@/components/CopyButton'
import { ErrorState, Skeleton } from '@/components/StateViews'
import { useNow } from '@/lib/useNow'
import { formatRelative } from '@/lib/format'
import { logText } from '@/lib/jobs'
import { saveBlob } from '@/lib/download'
import { notify } from '@/lib/notify'

const TAILS = [100, 200, 500, 1000, 2000]

/** Logs of one container of one of the job's pods, polled while "Follow" is on. */
export default function JobLogsCard({ name, pods }: { name: string; pods: UseQueryResult<JobPod[], Error> }) {
  const now = useNow()
  const [podChoice, setPodChoice] = useState('')
  const [containerChoice, setContainerChoice] = useState('')
  const [tail, setTail] = useState(200)
  const [follow, setFollow] = useState(false)
  const [previous, setPrevious] = useState(false)
  const areaRef = useRef<HTMLPreElement>(null)

  const podList = pods.data ?? []
  const pod = podList.some((p) => p.name === podChoice) ? podChoice : podList[0]?.name
  const podInfo = podList.find((p) => p.name === pod)
  const known = podInfo?.containers.map((c) => c.name) ?? []

  // An empty container means "the pod's first one"; the answer names it and lists the others.
  const container = containerChoice || undefined
  const logsQ = useQuery({
    queryKey: ['job-logs', name, pod, container, previous, tail],
    queryFn: () => api.getJobLogs(name, { pod, container, previous: previous || undefined, tail }),
    enabled: Boolean(pod),
    // Poll only while following and the tab is visible; otherwise it is a one-off fetch (Refresh reloads).
    refetchInterval: () => (follow && !previous && document.visibilityState === 'visible' ? 3000 : false),
    retry: 1,
  })
  const logs = logsQ.data
  const lines = logs?.lines
  const text = logText(lines ?? [])
  const containers = logs?.containers ?? known

  const download = useMutation({
    mutationFn: () => api.downloadJobLogs(name, { pod, container, previous: previous || undefined }),
    onSuccess: (blob) => saveBlob(blob, `${pod}-${container ?? logs?.container ?? 'log'}.log`),
    onError: (err) => notify.error('Could not download the log', err),
  })

  useEffect(() => {
    const el = areaRef.current
    if (follow && el) el.scrollTop = el.scrollHeight
  }, [follow, lines])

  const notStarted = lines?.length === 0 && podInfo && podInfo.containers.length > 0 && podInfo.containers.every((c) => c.state.toLowerCase() === 'waiting')

  return (
    <section className="card span3">
      <p className="eyebrow">RUNTIME</p>
      <h2 className="card-title">Logs</h2>
      {pods.isLoading ? (
        <Skeleton rows={2} />
      ) : !pod ? (
        <p className="faint">No pods yet, so there are no logs to show.</p>
      ) : (
        <div className="stack">
          <div className="toolbar">
            {podList.length > 1 && (
              <label>
                Pod
                <select
                  value={pod}
                  onChange={(e) => {
                    setPodChoice(e.target.value)
                    setContainerChoice('')
                  }}
                >
                  {podList.map((p) => (
                    <option key={p.name} value={p.name}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {containers.length > 1 && (
              <label>
                Container
                <select value={containerChoice || logs?.container || containers[0]} onChange={(e) => setContainerChoice(e.target.value)}>
                  {containers.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label>
              Lines
              <select value={tail} onChange={(e) => setTail(Number(e.target.value))}>
                {TAILS.map((n) => (
                  <option key={n} value={n}>
                    Last {n}
                  </option>
                ))}
              </select>
            </label>
            <label className="row">
              <input type="checkbox" checked={follow && !previous} disabled={previous} onChange={(e) => setFollow(e.target.checked)} />
              <span>Follow</span>
            </label>
            {(previous || (podInfo?.restarts ?? 0) > 0) && (
              <label className="row">
                <input type="checkbox" checked={previous} onChange={(e) => setPrevious(e.target.checked)} />
                <span>Before the last restart</span>
              </label>
            )}
            <button type="button" className="btn-refresh" onClick={() => logsQ.refetch()} disabled={logsQ.isFetching} aria-busy={logsQ.isFetching}>
              {logsQ.isFetching ? 'Loading…' : 'Refresh'}
            </button>
            {logsQ.dataUpdatedAt > 0 && (
              <span className="faint" role="status">
                Updated {formatRelative(logsQ.dataUpdatedAt, now)}
              </span>
            )}
            <CopyButton value={text} label="logs" />
            <button
              type="button"
              className="btn-secondary"
              disabled={!text || download.isPending}
              title="Up to the last 10000 lines, at most 10 MiB"
              onClick={() => download.mutate()}
            >
              {download.isPending ? 'Downloading…' : 'Download'}
            </button>
          </div>

          {logsQ.isError ? (
            <ErrorState title="Could not load logs." error={logsQ.error} onRetry={() => logsQ.refetch()} retrying={logsQ.isFetching} />
          ) : logsQ.isLoading ? (
            <Skeleton rows={3} />
          ) : (
            <>
              {logs?.message && <p className="muted" role="status">{logs.message}</p>}
              {!logs?.message && notStarted && <p className="muted" role="status">The container has not started yet, so there is no output.</p>}
              {logs?.truncated && <p className="faint">Showing the last {tail} lines. Download for more.</p>}
              <pre ref={areaRef} className="mono log-view" role="log" aria-live="off" aria-label={`Logs of pod ${pod}`} tabIndex={0}>
                {lines && lines.length > 0 ? text : logs?.message || notStarted ? '' : '(no output)'}
              </pre>
            </>
          )}
        </div>
      )}
    </section>
  )
}
