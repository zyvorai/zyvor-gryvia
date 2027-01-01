// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api } from '@/lib/api'
import { notificationLink } from '@/lib/notifications'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import PageHero from '@/components/PageHero'
import { EmptyState, ErrorState, Skeleton } from '@/components/StateViews'

const LABELS = { info: 'Info', success: 'Done', warning: 'Warning', error: 'Problem' } as const

export default function Notifications() {
  useDocumentTitle('Notifications')
  const q = useQuery({ queryKey: ['notifications'], queryFn: api.getNotifications, refetchInterval: 30000 })

  return (
    <>
      <PageHero eyebrow="Notifications" title="What happened to your jobs and budgets." lede="Jobs that started, finished, failed or are about to be reclaimed as idle, and budgets that crossed an alert threshold." />
      <section className="card">
        {q.isLoading ? (
          <Skeleton rows={4} />
        ) : q.isError && !q.data ? (
          <ErrorState title="Could not load notifications." error={q.error} onRetry={() => q.refetch()} retrying={q.isRefetching} />
        ) : !q.data?.enabled ? (
          <EmptyState title="Notifications are off.">An administrator can turn them on with the Helm value notifications.enabled.</EmptyState>
        ) : q.data.items.length === 0 ? (
          <EmptyState title="Nothing yet.">Events appear as jobs run and budgets are used.</EmptyState>
        ) : (
          <div className="table-wrap">
            <table>
              <caption className="sr-only">Notifications, newest first</caption>
              <thead>
                <tr>
                  <th scope="col">When</th>
                  <th scope="col">Level</th>
                  <th scope="col">What</th>
                </tr>
              </thead>
              <tbody>
                {q.data.items.map((n) => (
                  <tr key={n.id}>
                    <td>
                      <time dateTime={n.time}>{new Date(n.time).toLocaleString()}</time>
                    </td>
                    <td>{LABELS[n.severity]}</td>
                    <td>
                      <Link to={notificationLink(n)}>{n.message}</Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  )
}
