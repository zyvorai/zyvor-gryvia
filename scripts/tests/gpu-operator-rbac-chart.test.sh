#!/usr/bin/env bash
# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

# The gpu-operator's ClusterRole must let it list and watch every kind its controllers are built For(). A kind the
# role does not grant makes the manager's cache fail to sync ("forbidden"), and the manager then exits with
# "failed to wait for ... caches to sync": the operator crash-loops and none of its controllers run. This broke
# a stock install when GryviaGpuPool was added without a rule. GryviaGpuPool also gets a status write and nothing
# beyond read access to the pools themselves.
set -euo pipefail
cd "$(dirname "$0")/../.."
if [[ ! -d helm/gryvia/charts ]]; then
  helm repo add nvidia https://helm.ngc.nvidia.com/nvidia --force-update >/dev/null
  helm dependency build helm/gryvia >/dev/null
fi
kinds="$(grep -rhoE 'For\(&gryviav1\.[A-Za-z]+\{\}' operators/gpu-operator/controllers/*.go operators/gpu-operator/main.go 2>/dev/null \
  | grep -v _test | sed -E 's/For\(&gryviav1\.//; s/\{\}//' | sort -u | tr '\n' ' ')"
[[ -n "$kinds" ]] || { echo "FAIL found no For(&gryviav1.X{}) in the gpu-operator" >&2; exit 1; }
helm template gryvia helm/gryvia -n gryvia-system --kube-version 1.33.0 | KINDS="$kinds" python3 -c '
import os, sys, yaml
docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
role = next(d for d in docs if d["kind"] == "ClusterRole" and d["metadata"]["name"].endswith("-manager-role"))
def verbs(res):
    out = set()
    for r in role["rules"]:
        if "gryvia.io" in r.get("apiGroups", []) and (res in r.get("resources", []) or "*" in r.get("resources", [])):
            out |= set(r["verbs"]) if "*" not in r["verbs"] else {"get", "list", "watch", "create", "update", "patch", "delete"}
    return out
def plural(kind):
    k = kind.lower()
    return k[:-1] + "ies" if k.endswith("y") else k + "s"
bad = []
for kind in os.environ["KINDS"].split():
    res = plural(kind)
    have = verbs(res)
    if not {"list", "watch"} <= have:
        bad.append(f"{kind}: ClusterRole grants {sorted(have)} on {res}; the controller needs list and watch")
pool = verbs("gryviagpupools")
if not {"get", "list", "watch"} <= pool: bad.append("gryviagpupools: needs get, list, watch")
writes = {"create", "delete", "update", "patch"}
if pool & writes: bad.append(f"gryviagpupools: read-only view, must not allow {sorted(pool & writes)}")
if not {"get", "update", "patch"} <= verbs("gryviagpupools/status"): bad.append("gryviagpupools/status: needs get, update, patch")
if bad:
    print("FAIL " + "; ".join(bad), file=sys.stderr); sys.exit(1)
print("ok   gpu-operator ClusterRole lets it list and watch every kind it reconciles (" + ", ".join(os.environ["KINDS"].split()) + ")")
'
