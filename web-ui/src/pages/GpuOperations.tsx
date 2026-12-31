import { useState } from 'react'
import apiClient from '@/lib/api'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'

const examples: Record<string, unknown> = {
  'live-fleet': null,
  'live-inventory': null,
  'fleet-risk': {
    samples: [
      { timestamp: 1000, temperature_c: 60, ecc_uncorrected_total: 0, xid_events_total: 0 },
      { timestamp: 1060, temperature_c: 65, ecc_uncorrected_total: 0, xid_events_total: 0 },
      { timestamp: 1120, temperature_c: 70, ecc_uncorrected_total: 0, xid_events_total: 0 },
    ],
    horizon_seconds: 900, thermal_limit_c: 85,
  },
  'fleet-forecast': {
    samples: [
      { timestamp: 1000, allocated: 2, queued: 0 },
      { timestamp: 1060, allocated: 3, queued: 1 },
      { timestamp: 1120, allocated: 4, queued: 2 },
    ],
    capacity: 8, horizon_seconds: 120, reserve: 1,
  },
  'fleet-rebalance': { nodes: [], workloads: [], now: 1000, reserve_per_node: 1 },
  inventory: { nodes: [] },
  doctor: { sample: {} },
  placement: { devices: [], memory_mib: 1024, milli_gpu: 1000 },
  route: { workers: [], prefix_digest: 'example', tenant: 'example' },
  energy: { samples: [] },
  quote: { seconds: 3600, devices: 1, hourly_rate: '0.00' },
  recovery: { checkpoints: [], expected_digest: 'example' },
  fabric: { links: [] },
  simulate: { devices: [], jobs: [] },
}

export default function GpuOperations() {
  useDocumentTitle('GPU Operations')
  const [operation, setOperation] = useState('live-fleet')
  const [input, setInput] = useState('')
  const [result, setResult] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const observed = operation === 'live-fleet' || operation === 'live-inventory'
  async function analyze() {
    setBusy(true)
    setError('')
    setResult('')
    try {
      const response = observed
        ? await apiClient.get('/gpu-operations/' + operation)
        : await apiClient.post('/gpu-operations/' + operation, JSON.parse(input) as unknown)
      setResult(JSON.stringify(response.data, null, 2))
    } catch {
      setError('Analysis failed. Check input, permissions and gateway availability.')
    } finally {
      setBusy(false)
    }
  }
  return (
    <section style={{ display: 'grid', gap: '1rem', maxWidth: '72rem' }}>
      <h1>GPU Operations</h1>
      <p>Live inventory and advisory fleet analysis. No hardware changes, workload eviction, or certification.</p>
      <label>Operation
        <select disabled={busy} value={operation} onChange={(e) => {
          setOperation(e.target.value)
          setInput(examples[e.target.value] === null ? '' : JSON.stringify(examples[e.target.value], null, 2))
          setResult('')
          setError('')
        }}>
          {Object.keys(examples).map((name) => <option key={name}>{name}</option>)}
        </select>
      </label>
      {!observed && <label>Observation JSON
        <textarea disabled={busy} rows={14} value={input} onChange={(e) => setInput(e.target.value)} style={{ display: 'block', width: '100%', fontFamily: 'monospace' }} />
      </label>}
      <button type="button" disabled={busy} onClick={() => void analyze()}>
        {busy ? 'Loading…' : observed ? 'Refresh live data' : 'Analyze dry run'}
      </button>
      {error && <p role="alert">{error}</p>}
      {result && <pre aria-live="polite" style={{ overflow: 'auto' }}>{result}</pre>}
    </section>
  )
}
