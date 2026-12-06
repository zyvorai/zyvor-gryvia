#!/usr/bin/env bash
# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

# The API gateway's ClusterRole must cover what the dashboard pages call: Budgets (GET /api/budgets) and
# Reservations (GET, POST, DELETE /api/reservations). Without it both pages fail with 502 "gateway is not
# permitted". Budgets stay read-only and reservations get no update/patch.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ -d helm/gryvia/charts ]] || helm dependency build helm/gryvia >/dev/null
helm template gryvia helm/gryvia -n gryvia-system --kube-version 1.33.0 | python3 -c '
import sys, yaml
docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
role = next(d for d in docs if d["kind"] == "ClusterRole" and d["metadata"]["name"].endswith("-api-gateway"))
def verbs(res):
    out = set()
    for r in role["rules"]:
        if "gryvia.io" in r.get("apiGroups", []) and res in r.get("resources", []):
            out |= set(r["verbs"])
    return out
bad = []
for res, want, never in (("gryviabudgets", {"get", "list"}, {"create", "update", "patch", "delete"}),
                         ("gryviareservations", {"get", "list", "create", "delete"}, {"update", "patch"})):
    have = verbs(res)
    if not want <= have: bad.append(f"{res}: missing {sorted(want - have)}")
    if have & never: bad.append(f"{res}: must not allow {sorted(have & never)}")
if bad:
    print("FAIL " + "; ".join(bad), file=sys.stderr); sys.exit(1)
print("ok   gateway ClusterRole covers budgets (read) and reservations (read, create, delete)")
'
