#!/usr/bin/env bash
# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

# kind-demo.sh must not pull the amd64-only :main images on an arm64 host. Runs the script with stub kind/kubectl/helm
# (and docker when wanted) on PATH; the stub `kind create` aborts, so only the image decision is exercised.
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
mkdir "$work/bin" "$work/bin-docker"
for t in kind kubectl helm; do
  printf '#!/bin/sh\n[ "$1 $2" = "get clusters" ] && exit 0\necho "stub $0 $*" >&2\nexit 42\n' > "$work/bin/$t"
done
chmod +x "$work/bin/"*
cp "$work/bin/kind" "$work/bin-docker/kind"; cp "$work/bin/kubectl" "$work/bin-docker/kubectl"; cp "$work/bin/helm" "$work/bin-docker/helm"
printf '#!/bin/sh\nexit 0\n' > "$work/bin-docker/docker"; chmod +x "$work/bin-docker/docker"
# The system directories minus docker: CI runners (and many laptops) have a real docker in /usr/bin, which made the
# "without docker" case take the docker path there.
mkdir -p "$work/sys"
for f in /usr/bin/* /bin/*; do
  case "${f##*/}" in docker|docker-*|podman) continue;; esac
  [[ -e "$work/sys/${f##*/}" ]] || ln -s "$f" "$work/sys/${f##*/}"
done
base="$work/sys"
fail=0
check() { # name expected-substring expected-exit PATH-dir [env...]
  local name="$1" want="$2" code="$3" dir="$4"; shift 4
  out="$(env -i PATH="$dir:$base" HOME="$work" "$@" bash scripts/kind-demo.sh 2>&1)"; rc=$?
  if [[ $rc -ne $code ]] || ! grep -qF -- "$want" <<<"$out"; then
    echo "FAIL $name: exit $rc (want $code), wanted: $want" >&2; echo "$out" >&2; fail=1
  else echo "ok   $name"; fi
}
check "arm64 with docker builds locally" "building the images from this checkout" 42 "$work/bin-docker" GRYVIA_DEMO_ARCH=aarch64
check "arm64 without docker explains" "GRYVIA_LOCAL_IMAGES=1 ./scripts/kind-demo.sh" 1 "$work/bin" GRYVIA_DEMO_ARCH=arm64
check "arm64 with an explicit tag is left alone" "stub" 42 "$work/bin" GRYVIA_DEMO_ARCH=arm64 GRYVIA_IMAGE_TAG=0.1.0
if out="$(env -i PATH="$work/bin-docker:$base" HOME="$work" GRYVIA_DEMO_ARCH=x86_64 bash scripts/kind-demo.sh 2>&1)"; grep -q "amd64 only" <<<"$out"; then
  echo "FAIL amd64 must keep the published images" >&2; fail=1; else echo "ok   amd64 unchanged"; fi
exit $fail
