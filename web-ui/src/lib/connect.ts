// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

// Commands that reach a running job or workspace with what exists today: the gryvia CLI and kubectl with the
// user's own kubeconfig. Names are Kubernetes names, so they need no shell quoting.

export type ConnectCommand = { label: string; command: string; note?: string }

/** `-n <ns>` before a gryvia subcommand, where no subcommand can swallow it. */
const gryvia = (namespace: string | undefined, rest: string) => `gryvia ${namespace ? `-n ${namespace} ` : ''}${rest}`
const kubectl = (verb: string, namespace: string | undefined, rest: string) => `kubectl ${verb} ${namespace ? `-n ${namespace} ` : ''}${rest}`

const forward = (namespace: string | undefined, pod: string, port: number, label: string, note?: string): ConnectCommand => ({
  label,
  command: kubectl('port-forward', namespace, `pod/${pod} ${port}:${port}`),
  note: note ?? `Then reach it at localhost:${port} on your machine.`,
})

export function jobCommands(job: { name: string; namespace?: string; pod: string; container: string; port: number }): ConnectCommand[] {
  const { name, namespace, pod, container, port } = job
  return [
    { label: 'Follow the logs', command: gryvia(namespace, `logs ${name} --follow`) },
    { label: 'Job status', command: gryvia(namespace, `status ${name}`) },
    { label: 'Open a shell in the pod', command: kubectl('exec -it', namespace, `${pod} -c ${container} -- sh`) },
    forward(namespace, pod, port, 'Forward a port', `Only works if your process listens on port ${port}. Then reach it at localhost:${port}.`),
  ]
}

const DEFAULT_PORT: Record<string, number> = { jupyter: 8888, vscode: 8080 }

export function workspaceCommands(ws: {
  name: string
  namespace?: string
  type: string
  /** True when the workspace proxy serves it (status.url is a /ws/ path). */
  proxied: boolean
  ports?: { name?: string; port: number; primary?: boolean }[]
}): ConnectCommand[] {
  const { name, namespace, type, proxied } = ws
  // The operator names the pod after the workspace.
  const pod = `${name}-workspace`
  const app = type === 'app'
  const out: ConnectCommand[] = []
  if (proxied) {
    out.push({
      label: 'Open in the browser',
      command: `gryvia workspace open ${name}`,
      note: 'Goes through the gateway: set GRYVIA_GATEWAY_URL and GRYVIA_API_KEY first.',
    })
  }
  // App images may not ship bash.
  out.push({ label: 'Open a shell', command: gryvia(namespace, `workspace ssh ${name}${app ? ' sh' : ''}`), note: 'Uses kubectl exec; kubectl must be on your PATH.' })
  if (!app) {
    out.push({ label: 'Copy files in', command: gryvia(namespace, `workspace sync ${name} --path ./src`), note: 'Copies ./src into /workspace/ in the pod.' })
  }
  out.push({ label: 'Follow the logs', command: kubectl('logs', namespace, `${pod} -c workspace -f`) })

  const declared = ws.ports ?? []
  const main = declared.find((p) => p.primary)?.port ?? DEFAULT_PORT[type]
  // Behind the proxy, Jupyter expects a token you are not given; use "open" for the main page instead.
  if (main && (app || !proxied)) {
    const note =
      type === 'jupyter'
        ? `Jupyter asks for its token, which it prints in the logs. Address: localhost:${main}.`
        : type === 'vscode'
          ? `code-server asks for its password (~/.config/code-server/config.yaml in the pod). Address: localhost:${main}.`
          : undefined
    out.push(forward(namespace, pod, main, 'Forward the main port', note))
  }
  for (const p of declared.filter((p) => !p.primary && p.port !== main)) {
    out.push(forward(namespace, pod, p.port, `Forward port ${p.name ?? p.port}`))
  }
  return out
}
