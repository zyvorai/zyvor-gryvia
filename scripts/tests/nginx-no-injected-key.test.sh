#!/usr/bin/env bash
# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

# The dashboard's nginx must pass the caller's Authorization header through and never invent one. It used to set
# "Bearer demo-key-change-me" on a request that had none, so an unauthenticated caller was treated as using that key
# (a cluster whose auth.apiKey was left at it was open) and the gateway's 401 became a 403 behind the UI port.
set -euo pipefail
cd "$(dirname "$0")/../.."
conf=docker/nginx.conf
fail=0
if grep -nE "set[[:space:]]+\\\$[a-z_]*auth[a-z_]*[[:space:]]+'?Bearer|demo-key" "$conf"; then
  echo "FAIL $conf substitutes a default Authorization" >&2; fail=1
fi
if grep -nE "proxy_set_header[[:space:]]+Authorization" "$conf"; then
  echo "FAIL $conf rewrites the Authorization header; nginx forwards the client's by default" >&2; fail=1
fi
[[ $fail -eq 0 ]] && echo "ok   nginx forwards the caller's Authorization and injects none"
exit $fail
