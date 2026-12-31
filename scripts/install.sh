#!/usr/bin/env bash
# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

# Install Gryvia from the published Helm chart into the current kubectl context.
#
#   ./scripts/install.sh                         # release chart from ghcr.io
#   GRYVIA_VERSION=0.1.0 ./scripts/install.sh    # a specific version
#   GRYVIA_CHART=./helm/gryvia ./scripts/install.sh   # a local chart (development)
#
# Environment:
#   GRYVIA_VERSION    chart version (default: latest)
#   GRYVIA_CHART      chart reference (default: oci://ghcr.io/zyvorai/charts/gryvia)
#   GRYVIA_NAMESPACE  namespace (default: gryvia-system)
#   GRYVIA_API_KEY    sign-in key; the dashboard login is admin / <key>
#                     (default: keep the installed key; on a first install, generate a random one)
#   GRYVIA_NODEPORT   expose the dashboard on this NodePort (default: ClusterIP; use port-forward)
#   GRYVIA_NVIDIA     1 = also install NVIDIA's GPU Operator (driver, container toolkit, device plugin,
#                     DCGM) so GPU nodes get ready without manual setup: sets nvidia.enabled=true
#   GRYVIA_HOST_DRIVER 1 = the nodes already have the NVIDIA driver (sets nvidia.driver.enabled=false)
#   GRYVIA_GATEWAY_HOST  serve the dashboard through Setura at this hostname (ui.gateway.*): installs Setura
#                     first only if the cluster has none (scripts/install-setura-gateway.sh) and creates
#                     the gryvia-ui-ca ConfigMap Setura uses to verify the dashboard's certificate
#   GRYVIA_GATEWAY_TLS_SECRET  kubernetes.io/tls Secret for the HTTPS listener (port ui.gateway.httpsPort, 7443)
#   KUBECONFIG        cluster to install into. Unset on a K3s or Kubeza node, the installer uses K3s's kubeconfig
#                     (/etc/rancher/k3s/k3s.yaml, readable by root: run it with sudo) and `k3s kubectl` or
#                     `zkube kubectl` when there is no standalone kubectl
#   HELM_EXTRA_ARGS   extra arguments passed to `helm upgrade --install`
set -euo pipefail

NS="${GRYVIA_NAMESPACE:-gryvia-system}"
CHART="${GRYVIA_CHART:-oci://ghcr.io/zyvorai/charts/gryvia}"
KEY="${GRYVIA_API_KEY:-}"

# K3s and Zyvor Kubeza nodes ship kubectl inside their own binary (`k3s kubectl`, `zkube kubectl`) and no
# standalone kubectl. Use it when there is none, so the installer runs on such a node as it is.
if ! command -v kubectl >/dev/null 2>&1; then
  if command -v k3s >/dev/null 2>&1; then
    kubectl() { k3s kubectl "$@"; }
  elif command -v zkube >/dev/null 2>&1; then
    kubectl() { zkube kubectl "$@"; }
  fi
fi
# K3s writes its admin kubeconfig to a fixed path (root and its group only, mode 0640 by default). Helm and
# kubectl do not look there by themselves, so use it when nothing else says which cluster to talk to.
K3S_KUBECONFIG="${GRYVIA_K3S_KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
if [[ -z "${KUBECONFIG:-}" && ! -f "$HOME/.kube/config" && -f "$K3S_KUBECONFIG" ]]; then
  if [[ -r "$K3S_KUBECONFIG" ]]; then
    export KUBECONFIG="$K3S_KUBECONFIG"
  else
    echo "found $K3S_KUBECONFIG but cannot read it: run the installer as root (sudo env GRYVIA_API_KEY=... ./scripts/install.sh) or point KUBECONFIG at a readable copy" >&2
    exit 1
  fi
fi

for tool in kubectl helm; do
  if [[ "$tool" == kubectl ]]; then
    type -t kubectl >/dev/null 2>&1 || { echo "kubectl is required but not installed (on a K3s or Kubeza node the installer uses \`k3s kubectl\` or \`zkube kubectl\`)" >&2; exit 1; }
  else
    command -v "$tool" >/dev/null 2>&1 || { echo "$tool is required but not installed" >&2; exit 1; }
  fi
done
kubectl version --request-timeout=10s >/dev/null 2>&1 || { echo "cannot reach a cluster with kubectl (current context: $(kubectl config current-context 2>&1))" >&2; exit 1; }

args=(upgrade --install gryvia "$CHART" --namespace "$NS" --create-namespace --set namespace.create=false --wait --timeout 300s)
# Keep the installed sign-in. A failed lookup stops the install (set -e) rather than replacing the key.
KEY_SECRET=""
if [[ -z "$KEY" ]]; then
  KEY_SECRET="$(kubectl -n "$NS" get deployment gryvia-api-gateway --ignore-not-found -o jsonpath='{.spec.template.spec.containers[*].env[?(@.name=="GRYVIA_API_KEY")].valueFrom.secretKeyRef.name}')"
  if [[ -n "$KEY_SECRET" && "$KEY_SECRET" != "gryvia-api-key" ]]; then
    args+=(--set "auth.existingSecret=$KEY_SECRET")
  else
    KEY_SECRET=""
    stored="$(kubectl -n "$NS" get secret gryvia-api-key --ignore-not-found -o jsonpath='{.data.GRYVIA_API_KEY}')"
    if [[ -n "$stored" ]]; then
      KEY="$(printf '%s' "$stored" | base64 -d)"
    else
      KEY="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    fi
  fi
fi
# helm --set treats backslashes, commas and braces as syntax.
[[ -n "$KEY" ]] && args+=(--set-string "auth.apiKey=$(printf '%s' "$KEY" | sed 's/[\\,{}]/\\&/g')")
[[ -n "${GRYVIA_VERSION:-}" ]] && args+=(--version "$GRYVIA_VERSION")
if [[ "${GRYVIA_NVIDIA:-}" == "1" ]]; then args+=(--set nvidia.enabled=true); fi
if [[ "${GRYVIA_HOST_DRIVER:-}" == "1" ]]; then args+=(--set nvidia.driver.enabled=false); fi
# A chart from a checkout needs its dependencies (NVIDIA's GPU Operator and Kueue, both disabled by default; Kueue is an
# oci:// dependency and needs no `helm repo add`) downloaded first.
if [[ -d "$CHART" ]]; then
  helm repo add nvidia https://helm.ngc.nvidia.com/nvidia --force-update >/dev/null
  helm dependency build "$CHART" >/dev/null
fi
if [[ -n "${GRYVIA_GATEWAY_HOST:-}" ]]; then
  "$(dirname "${BASH_SOURCE[0]}")/install-setura-gateway.sh"
  args+=(--set ui.gateway.enabled=true --set "ui.gateway.host=$GRYVIA_GATEWAY_HOST" --set ui.gateway.backendTLS.caConfigMapName=gryvia-ui-ca)
  [[ -n "${GRYVIA_GATEWAY_TLS_SECRET:-}" ]] && args+=(--set "ui.gateway.tlsSecretName=$GRYVIA_GATEWAY_TLS_SECRET")
fi
if [[ -n "${GRYVIA_NODEPORT:-}" ]]; then args+=(--set ui.service.type=NodePort --set "ui.service.nodePort=$GRYVIA_NODEPORT"); fi
# shellcheck disable=SC2206
[[ -n "${HELM_EXTRA_ARGS:-}" ]] && args+=(${HELM_EXTRA_ARGS})

echo "Installing Gryvia into namespace $NS ..."
kubectl get namespace "$NS" >/dev/null 2>&1 || kubectl create namespace "$NS"
helm "${args[@]}"
if [[ -n "${GRYVIA_GATEWAY_HOST:-}" ]]; then
  # The chart's dashboard certificate (secret gryvia-tls) is what Setura must trust on the backend hop.
  kubectl -n "$NS" get secret gryvia-tls -o jsonpath='{.data.tls\.crt}' | base64 -d > "${TMPDIR:-/tmp}/gryvia-ui-ca.crt"
  kubectl -n "$NS" create configmap gryvia-ui-ca --from-file=ca.crt="${TMPDIR:-/tmp}/gryvia-ui-ca.crt" --dry-run=client -o yaml | kubectl apply -f -
  rm -f "${TMPDIR:-/tmp}/gryvia-ui-ca.crt"
fi

echo
echo "Gryvia is installed."
if [[ -n "${GRYVIA_NODEPORT:-}" ]]; then
  echo "Dashboard: https://<node-ip>:${GRYVIA_NODEPORT}"
else
  echo "Dashboard: kubectl -n $NS port-forward svc/gryvia-ui 8443:443   then open https://localhost:8443"
fi
if [[ -n "$KEY_SECRET" ]]; then
  echo "Sign in as: admin, with the GRYVIA_API_KEY value in Secret $KEY_SECRET"
else
  echo "Sign in as: admin / $KEY   (self-signed certificate: accept the browser warning once)"
fi
if [[ "$KEY" == "Admin@321" ]]; then
  echo "WARNING: this install still uses the published lab key. Re-run with GRYVIA_API_KEY=<long random secret>."
fi
