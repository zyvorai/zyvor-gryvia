# Workspaces in the browser

A `GryviaWorkspace` is a Jupyter or VS Code (code-server) pod with optional GPUs and a volume that survives pause and
resume; the controller is described in [ML controllers](ml-controllers.md#gryviaworkspace). This page covers opening a
workspace from the browser through the api-gateway (the **workspace proxy**), the CLI, and idle detection.

**Status:** unit-tested (operator: Go tests with a fake client and a stand-in HTTP server; gateway: pytest with a mock
transport and a mock WebSocket upstream; CLI: Rust unit tests), and run end to end on a kind cluster
(`GRYVIA_LOCAL_IMAGES=1 ./scripts/kind-demo.sh`, CPU workspaces with `quay.io/jupyter/minimal-notebook` and the
default `codercom/code-server` image) through the gateway with `scripts/e2e-workspaces.py`:
launch link and cookie, refusal without a cookie or with a tampered token (HTTP and WebSocket), JupyterLab's page,
scripts and API, a kernel running code over the WebSocket, the code-server workbench page and its scripts, its
`/healthz`, and the editor's WebSocket upgrade. Also checked once by hand: `status.lastActivity` following Jupyter's
own activity and being set from code-server's `/healthz`, and the NetworkPolicy blocking a pod in another namespace (kind's kindnet enforces
it). Editing files in code-server from a real browser and GPU workspaces have not been run.

## Turn it on

```bash
helm upgrade --install gryvia ./helm/gryvia -n gryvia-system \
  --set workspaceProxy.enabled=true \
  --set workspaceProxy.publicURL=https://gryvia.example.com
```

`publicURL` is the HTTPS address browsers use for the dashboard (the `gryvia-ui` Service or the ingress in front of
it); the gateway serves `/ws/` itself, including WebSockets (behind an Ingress or Setura, that proxy must pass WebSocket upgrades and allow long sessions). The chart generates the Secret
`gryvia-workspace-proxy` (key `key`) once and keeps it across upgrades; set `workspaceProxy.existingSecret` to bring
your own (at least 32 bytes). The ai-operator reads it with `--workspace-proxy-key-file`, the gateway as
`GRYVIA_WORKSPACE_PROXY_KEY`. The operator also takes `--workspace-public-url` and `--platform-namespace`.

The kind demo turns it on when it builds images from the checkout:
`GRYVIA_LOCAL_IMAGES=1 ./scripts/kind-demo.sh` creates the CPU workspace `demo-notebook`
([examples/demo/workspace.yaml](../examples/demo/workspace.yaml)). For VS Code, apply
[examples/demo/workspace-vscode.yaml](../examples/demo/workspace-vscode.yaml). To check both through the proxy:

```bash
pip install httpx websockets
GRYVIA_API_KEY=<key> scripts/e2e-workspaces.py --url https://localhost:8443 --insecure \
  --jupyter demo-notebook --vscode demo-vscode
```

## How a browser gets in

1. The user clicks **Open** on the dashboard's Workspaces page, or runs `gryvia workspace open <name>`. Either calls
   `POST /api/workspaces/{name}/open` with the usual gateway authentication, so tenants only reach workspaces in their
   own namespace. The workspace must be `Running` or `Idle`.
2. The reply is a launch link `<publicURL>/ws/<namespace>/<name>/?gryvia_launch=<token>`, signed with the shared key,
   bound to the workspace's UID and valid for 120 seconds. Anyone who opens it in that time gets in, so it is not
   something to share.
3. The first request checks the token, sets the cookie `gryvia_ws` (scoped to `/ws/<namespace>/<name>/`, `HttpOnly`,
   `Secure`, `SameSite=Strict`, 8 hours) and redirects to the same path without the token.
4. Later HTTP requests and WebSockets under that path are proxied to the workspace Service. A missing or expired
   cookie gets a 401 page; a WebSocket is closed with code 4401.

Recreating a workspace with the same name changes its UID, which invalidates old links and cookies.

## What the operator changes when the proxy is on

| | Jupyter | VS Code (code-server) |
| --- | --- | --- |
| Authentication | `JUPYTER_TOKEN` is an HMAC of the shared key, namespace, name and UID; the gateway derives the same token and sends it upstream, so users never see it | `--auth none`, only for the operator's default image (a custom `spec.image` keeps its own arguments) |
| Path | `NOTEBOOK_ARGS=--ServerApp.base_url=/ws/<ns>/<name>/` (honoured by Jupyter docker-stacks images); the gateway keeps the full path | The gateway strips the prefix |
| Readiness probe | `/ws/<ns>/<name>/api` | `/healthz` |

`status.url` becomes `<publicURL>/ws/<namespace>/<name>/`. A NetworkPolicy `<name>-workspace` admits traffic to the pod
only from the gateway (`app=gryvia-api-gateway`) and the ai-operator in the platform namespace. NetworkPolicies are
enforced only by CNIs that implement them; on a CNI that does not, anything in the cluster that can reach the Service
can still reach a VS Code workspace without a password, and a Jupyter workspace with its token.

Without the proxy nothing changes: the URL is the in-cluster Service and there is no authentication in front of it.

## Idle detection

With the proxy on, the operator asks the server itself when it was last used, at least once a minute while the
workspace runs: Jupyter's `/api/status` (`last_activity`, with the token) or code-server's `/healthz` (`lastHeartbeat`). The
newest of that, the session start and the `gryvia.io/last-activity` annotation is `status.lastActivity`; after
`spec.idleTimeoutMinutes` without activity the phase becomes `Idle`, and with the annotation
`gryvia.io/idle-action: pause` the workspace is paused (pod deleted, volume kept). A server that cannot be reached
counts as no new activity, and an `Idle` workspace that is used again goes back to `Running`. Requests time out after
3 seconds and read at most 64 KiB.

## CLI

```bash
gryvia workspace new nb --type jupyter --gpus 1 --storage 50Gi --idle-timeout 60 --idle-pause -n team-a
gryvia workspace list -n team-a
gryvia workspace open nb            # needs GRYVIA_GATEWAY_URL (and GRYVIA_API_KEY); --print to only print the link
gryvia workspace pause nb -n team-a
gryvia workspace resume nb -n team-a
gryvia workspace delete nb -n team-a --yes   # also deletes the volume and its data
```

`workspace new` also takes `--type app` and repeatable `--port [NAME=]PORT`; see [Apps and exposed ports](#apps-and-exposed-ports). `get` and `create -f <file>` work as for the other kinds; `ws` is an alias of `workspace`.

### SSH and sync (kubectl)

Requires `kubectl` on your PATH and cluster access (same kubeconfig as the CLI):

```bash
gryvia workspace ssh nb                 # kubectl exec -it … -- bash -l
gryvia workspace ssh nb -- nvidia-smi
gryvia workspace sync nb --path ./src   # kubectl cp into /workspace/
```

Both commands patch `gryvia.io/last-activity` so idle pause timers reset. There is no SSH daemon in the
pod by default; this is an exec wrapper (SkyPilot-style local UX without opening NetPol for port 22).

## Apps and exposed ports

`spec.type: app` runs any HTTP image, and `spec.ports` exposes ports of any workspace type through the same
authenticated gateway.

```yaml
apiVersion: gryvia.io/v1alpha1
kind: GryviaWorkspace
metadata: {name: chat, namespace: team-a}
spec:
  type: app
  image: ghcr.io/open-webui/open-webui:main   # example reference; not pulled or run when this was written
  storage: 20Gi
  mountPath: /app/backend/data                # default /workspace
  readinessPath: /health                      # default /
  ports:
    - {name: web, port: 8080}                 # the first port is the main one (opened like any workspace)
    - {name: api, port: 11434}
```

- **App rules**: `image` and at least one port are required (a workspace that breaks them goes `Failed` with the
  reason in `status.message`); `command` and `args` replace the image's entrypoint. No Jupyter token or code-server
  password is injected, and idle detection is off (there is no activity endpoint), so use `maxLifetimeHours` or pause
  by hand. Port numbers are unique, names are DNS labels of at most 15 characters (`http` is reserved), at most 16
  ports; for Jupyter and VS Code the workspace's own 8888 / 8080 cannot be listed.
- **How a port is reached**: the Service and NetworkPolicy gain the ports (a running workspace picks up changes on
  the next reconcile; the pod is not restarted). With the workspace proxy on, port `P` is served at
  `<publicURL>/wsp/<namespace>/<name>/P/`. `POST /api/workspaces/{name}/ports/{P}/open` (same authentication and
  tenant scope as `open`, only for declared ports of a Running or Idle workspace) returns a 120-second launch link
  that sets a cookie limited to that port's path; a cookie for one port or workspace is useless for another, and it is
  not passed to the workload. The gateway removes the path prefix before forwarding, so the workload sees `/`.
  Without the proxy, `status.ports[].url` is the in-cluster address.
- **Status**: `status.ports` lists every exposed port as `{name, port, primary, url}`; `gryvia workspace ports NAME`
  prints it and the dashboard card shows an Open button for each extra port.
- **Limits**: only HTTP and WebSocket traffic is proxied (no raw TCP or UDP); an application that builds absolute
  URLs from the root of the host (many web UIs do) may not work under a path prefix, in which case use its own
  base-path setting if it has one. Behaviour of specific third-party images has not been verified.

```bash
gryvia workspace new chat --type app --image ghcr.io/open-webui/open-webui:main --port web=8080 --port api=11434 -n team-a
gryvia workspace ports chat -n team-a
gryvia workspace open chat --port 11434
```

## Logs

`GET /api/workspaces/{name}/logs?tail=200` (1 to 2000 lines, tenant-scoped; the gateway needs `pods/log` get, which
the chart's gateway ClusterRole already has) returns `{pod, container, lines, truncated, message?}` for the
`workspace` container; a paused workspace has no pod and answers with an empty list and a message. CLI:
`gryvia workspace logs NAME --tail 100` (needs `GRYVIA_GATEWAY_URL`); the Workspaces page has a Logs button.

## Job idle autostop

`GryviaAIJob.spec.idleTimeout` (for example `30m`) cancels a **Running** job whose GPUs stay idle that long; without
GPU telemetry it cancels nothing ([idle autostop](idle-autostop.md)). Distinct from
`spec.timeout` (batch Job `activeDeadlineSeconds`). Inference services already support
`spec.scaleToZero` — see [inference serving](inference-serving.md#scale-to-zero).

```bash
gryvia submit --image my/debug:1 --gpu 1 --idle-timeout 30m --type inference -- sleep infinity
```

## Default images

Without `spec.image` the operator uses `quay.io/jupyter/pytorch-notebook:cuda12-latest` (Jupyter docker-stacks, CUDA
12 and PyTorch; several GB) or `codercom/code-server:latest`. Both are moving tags; pin a digest with
`--workspace-jupyter-image` and `--workspace-code-image` (chart `aiOperator.extraArgs`) for reproducible workspaces.

### Quick example: app workspace with extra ports

```bash
# Create an app workspace exposing ports 8080 and 3000
gryvia workspace new my-app --type app --image hashicorp/http-echo:1.0 \
  --port 8080 --port metrics=3000

# Open the main port in the browser
gryvia workspace open my-app

# Open a named port
gryvia workspace open my-app --port 3000

# Tail logs
gryvia workspace logs my-app --tail 100
```

Declared ports appear on the Workspaces page with Open buttons and a Logs viewer.
