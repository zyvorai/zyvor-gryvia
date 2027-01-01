// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

export type NotificationItem = {
  id: string
  type: 'job.started' | 'job.finished' | 'job.failed' | 'job.idle' | 'budget.threshold'
  severity: 'info' | 'success' | 'warning' | 'error'
  kind: 'GryviaAIJob' | 'GryviaWorkflow' | 'GryviaBudget'
  namespace: string
  name: string
  message: string
  time: string
}

export type NotificationList = { enabled: boolean; items: NotificationItem[] }

/** The page that shows the object a notification is about. */
export function notificationLink(n: Pick<NotificationItem, 'kind' | 'name'>): string {
  if (n.kind === 'GryviaBudget') return '/budgets'
  if (n.kind === 'GryviaWorkflow') return '/workflows'
  return `/jobs/${encodeURIComponent(n.name)}`
}
