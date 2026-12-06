import { useState } from 'react'
import apiClient from '@/lib/api'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'

const examples: Record<string, unknown> = {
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
  const [operation, setOperation] = useState('inventory')
  const [input, setInput] = useState(JSON.stringify(examples.inventory, null, 2))
  const [result, setResult] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function analyze() {
    setBusy(true)
    setError('')
    setResult('')
    try {
      const body: unknown = JSON.parse(input)
      const response = await apiClient.post('/gpu-operations/' + operation, body)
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
      <p>Advisory analysis of administrator-supplied observations. No hardware changes or certification.</p>
      <label>Operation
        <select disabled={busy} value={operation} onChange={(e) => {
          setOperation(e.target.value)
          setInput(JSON.stringify(examples[e.target.value], null, 2))
          setResult('')
          setError('')
        }}>
          {Object.keys(examples).map((name) => <option key={name}>{name}</option>)}
        </select>
      </label>
      <label>Observation JSON
        <textarea disabled={busy} rows={14} value={input} onChange={(e) => setInput(e.target.value)} style={{ display: 'block', width: '100%', fontFamily: 'monospace' }} />
      </label>
      <button type="button" disabled={busy} onClick={() => void analyze()}>{busy ? 'Analyzing…' : 'Analyze'}</button>
      {error && <p role="alert">{error}</p>}
      {result && <pre aria-live="polite" style={{ overflow: 'auto' }}>{result}</pre>}
    </section>
  )
}
