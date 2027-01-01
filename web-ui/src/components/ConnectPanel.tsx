// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useState } from 'react'
import CopyButton from '@/components/CopyButton'
import { jobCommands, type ConnectCommand } from '@/lib/connect'
import type { JobPod } from '@/lib/api'

export function CommandList({ commands, namespace }: { commands: ConnectCommand[]; namespace?: string }) {
  return (
    <div className="stack">
      <p className="faint">
        Run these on your own machine. The kubectl-based ones need your kubeconfig to allow exec and port-forward{namespace ? ` in namespace ${namespace}` : ''}.
      </p>
      {commands.map((c) => (
        <div key={c.label}>
          <p>{c.label}</p>
          <div className="toolbar">
            <code className="mono">{c.command}</code>
            <CopyButton value={c.command} label={`command: ${c.label}`} />
          </div>
          {c.note && <small className="faint">{c.note}</small>}
        </div>
      ))}
    </div>
  )
}

/** The Connect card of a job: shown only while it has a running pod. */
export default function JobConnect({ name, namespace, type, pods }: { name: string; namespace?: string; type?: string; pods: JobPod[] }) {
  const running = pods.filter((p) => p.phase === 'Running')
  const [podChoice, setPodChoice] = useState('')
  const [portText, setPortText] = useState(type === 'inference' ? '8000' : '8888')
  const pod = running.find((p) => p.name === podChoice) ?? running[0]
  if (!pod) return null
  const n = Number(portText)
  const port = /^\d+$/.test(portText) && n >= 1 && n <= 65535 ? n : 8000
  return (
    <section className="card span3">
      <p className="eyebrow">RUNTIME</p>
      <h2 className="card-title">Connect</h2>
      <div className="toolbar">
        {running.length > 1 && (
          <label>
            Connect to pod
            <select value={pod.name} onChange={(e) => setPodChoice(e.target.value)}>
              {running.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
        )}
        <label>
          Port to forward
          <input type="number" min={1} max={65535} value={portText} onChange={(e) => setPortText(e.target.value)} />
        </label>
      </div>
      <CommandList namespace={namespace} commands={jobCommands({ name, namespace, pod: pod.name, container: pod.containers[0]?.name ?? 'trainer', port })} />
    </section>
  )
}
