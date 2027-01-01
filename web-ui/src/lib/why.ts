// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

// Types for GET /api/jobs/{name}/why.

export interface WhyCause {
  category: string
  title: string
  detail: string | null
  /** null when nothing shows what would unblock the job. */
  action: string | null
}

/** status.queueExplanation of a job; counts of 0 are omitted by the operator. */
export interface QueueExplanation {
  category: string
  message?: string
  clusterQueue?: string
  cohort?: string
  nominal?: number
  inUse?: number
  borrowed?: number
  borrowers?: { clusterQueue: string; borrowed: number }[]
}

export interface JobWhy {
  name: string
  namespace: string
  phase: string
  waiting: boolean
  backend: 'kueue' | 'kai' | 'native' | 'builtin' | 'admission' | null
  requestedGpus: number
  cause: WhyCause | null
  also: WhyCause[]
  queue: QueueExplanation | null
  jobsAhead: { jobs: number; gpus: number; queue: string } | null
  notes: string[]
  observedAt: string
}

/** Figures of the quota bar, or null when the queue's quota is not known. `max` also fits borrowed use. */
export function quotaFigures(q: QueueExplanation): { used: number; nominal: number; borrowed: number; max: number } | null {
  if (!q.clusterQueue) return null
  const used = q.inUse ?? 0
  const nominal = q.nominal ?? 0
  if (used === 0 && nominal === 0) return null
  return { used, nominal, borrowed: q.borrowed ?? 0, max: Math.max(used, nominal) }
}
