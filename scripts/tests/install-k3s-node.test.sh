#!/usr/bin/env bash
# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

# scripts/install.sh on a K3s or Zyvor Kubeza node: no standalone kubectl (it falls back to `k3s kubectl` or
# `zkube kubectl`) and K3s's kubeconfig. Fake k3s, zkube and helm; no cluster, no network.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

pass=0; fail=0
check() { # check <name> <got> <want>
  if [[ "$2" == "$3" ]]; then pass=$((pass + 1)); echo "  ok   $1"
  else fail=$((fail + 1)); echo "  FAIL $1: got '$2', want '$3'"; fi
}

# A PATH of fakes plus the system tools; the real kubectl, k3s and zkube are not on it.
fake() { # fake <dir> <name> : a command that logs "<name> <args>" and the KUBECONFIG it saw
  mkdir -p "$1"
  cat > "$1/$2" <<FAKE
#!/usr/bin/env bash
echo "$2 \$*|KUBECONFIG=\${KUBECONFIG:-}" >> "$TMP/calls.log"
exit 0
FAKE
  chmod +x "$1/$2"
}

run() { # run <bindir> [env...] : run the installer with HOME empty; prints "RC|OUTPUT"
  local bin="$1"; shift
  : > "$TMP/calls.log"
  local out rc
  out="$(env -i HOME="$TMP/home" PATH="$bin:$TMP/sys" "$@" bash "$ROOT/scripts/install.sh" 2>&1)"; rc=$?
  printf '%s|%s' "$rc" "$out"
}
mkdir -p "$TMP/home"
# The system directories minus kubectl, helm, k3s and zkube: CI runners ship a real kubectl and helm in /usr/bin.
mkdir -p "$TMP/sys"
for f in /usr/bin/* /bin/*; do
  case "${f##*/}" in kubectl|helm|k3s|zkube) continue ;; esac
  [[ -e "$TMP/sys/${f##*/}" ]] || ln -s "$f" "$TMP/sys/${f##*/}"
done

# 1. Only k3s: the installer uses `k3s kubectl`.
B1="$TMP/b1"; fake "$B1" k3s; fake "$B1" helm
r="$(run "$B1")"
check "k3s only: installs" "${r%%|*}" 0
check "k3s only: k3s kubectl was called" "$([[ "$(grep -c '^k3s kubectl ' "$TMP/calls.log")" -gt 0 ]] && echo yes || echo no)" yes
if grep -q '^k3s kubectl version' "$TMP/calls.log"; then check "k3s only: checked the cluster with k3s kubectl" yes yes
else check "k3s only: checked the cluster with k3s kubectl" no yes; fi
if grep -q '^helm upgrade --install gryvia ' "$TMP/calls.log"; then check "k3s only: helm upgrade --install ran" yes yes
else check "k3s only: helm upgrade --install ran" no yes; fi

# 2. Only zkube: `zkube kubectl`.
B2="$TMP/b2"; fake "$B2" zkube; fake "$B2" helm
r="$(run "$B2")"
check "zkube only: installs" "${r%%|*}" 0
if grep -q '^zkube kubectl version' "$TMP/calls.log"; then check "zkube only: used zkube kubectl" yes yes
else check "zkube only: used zkube kubectl" no yes; fi

# 3. A real kubectl wins over k3s.
B3="$TMP/b3"; fake "$B3" kubectl; fake "$B3" k3s; fake "$B3" helm
r="$(run "$B3")"
check "kubectl present: installs" "${r%%|*}" 0
check "kubectl present: k3s kubectl not used" "$(grep -c '^k3s kubectl' "$TMP/calls.log")" 0

# 4. No kubectl at all: a clear error that names the K3s and Kubeza forms.
B4="$TMP/b4"; fake "$B4" helm
r="$(run "$B4")"
check "no kubectl: exits 1" "${r%%|*}" 1
case "${r#*|}" in *"k3s kubectl"*"zkube kubectl"*) check "no kubectl: message names k3s/zkube kubectl" yes yes ;; *) check "no kubectl: message names k3s/zkube kubectl" "${r#*|}" yes ;; esac

# 5. K3s's kubeconfig is used when KUBECONFIG is unset and there is no ~/.kube/config.
printf 'apiVersion: v1\n' > "$TMP/k3s.yaml"
r="$(run "$B1" GRYVIA_K3S_KUBECONFIG="$TMP/k3s.yaml")"
check "k3s.yaml readable: installs" "${r%%|*}" 0
if grep -q "KUBECONFIG=$TMP/k3s.yaml" "$TMP/calls.log"; then check "k3s.yaml readable: exported as KUBECONFIG" yes yes
else check "k3s.yaml readable: exported as KUBECONFIG" no yes; fi

# 6. An explicit KUBECONFIG is left alone.
r="$(run "$B1" GRYVIA_K3S_KUBECONFIG="$TMP/k3s.yaml" KUBECONFIG=/somewhere/else.yaml)"
if grep -q "KUBECONFIG=/somewhere/else.yaml" "$TMP/calls.log" && ! grep -q "KUBECONFIG=$TMP/k3s.yaml" "$TMP/calls.log"; then check "explicit KUBECONFIG kept" yes yes
else check "explicit KUBECONFIG kept" no yes; fi

# 7. A kubeconfig the user cannot read: say so instead of failing later. (Root reads anything, so skip as root.)
if [[ "$(id -u)" != 0 ]]; then
  cp "$TMP/k3s.yaml" "$TMP/locked.yaml"; chmod 000 "$TMP/locked.yaml"
  r="$(run "$B1" GRYVIA_K3S_KUBECONFIG="$TMP/locked.yaml")"
  check "unreadable k3s.yaml: exits 1" "${r%%|*}" 1
  case "${r#*|}" in *"cannot read it"*) check "unreadable k3s.yaml: says to use sudo" yes yes ;; *) check "unreadable k3s.yaml: says to use sudo" "${r#*|}" yes ;; esac
fi

echo "$pass passed, $fail failed"
[[ "$fail" == 0 ]]
