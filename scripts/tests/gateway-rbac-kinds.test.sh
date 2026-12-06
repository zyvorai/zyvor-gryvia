#!/usr/bin/env bash
# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

# The API gateway's ClusterRole must let it read every kind its routers list. A kind without a rule makes that
# page answer 502 "gateway is not permitted" on a stock install: the Pools and Experiments pages did this on a real
# cluster because gryviagpupools and gryvialiveexperiments were missing. Kinds the chart grants only when a value is
# on (ledger, invoices, network cost) are skipped here.
set -euo pipefail
cd "$(dirname "$0")/../.."
if [[ ! -d helm/gryvia/charts ]]; then
  helm repo add nvidia https://helm.ngc.nvidia.com/nvidia --force-update >/dev/null
  helm dependency build helm/gryvia >/dev/null
fi
helm template gryvia helm/gryvia -n gryvia-system --kube-version 1.33.0 | python3 -c '
import glob, re, sys, yaml
conditional = {"gryvianetworkusagerecords", "gryvianetworkrates", "gryviainvoices", "gryvialedgerentries"}
used = set()
for f in glob.glob("services/api-gateway/routers/*.py"):
    src = open(f).read()
    used |= set(re.findall(r"^PLURAL = \"(gryvia[a-z]+)\"", src, re.M))
    used |= set(re.findall(r"(?:list_items|list_all|find_one|create_item|patch_item|delete_item)\([^)\n]*\"(gryvia[a-z]+)\"", src))
used -= conditional
if not used:
    print("FAIL found no kinds in services/api-gateway/routers", file=sys.stderr); sys.exit(1)
docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
role = next(d for d in docs if d["kind"] == "ClusterRole" and d["metadata"]["name"].endswith("-api-gateway"))
def verbs(res):
    out = set()
    for r in role["rules"]:
        if "gryvia.io" in r.get("apiGroups", []) and res in r.get("resources", []):
            out |= set(r["verbs"])
    return out
bad = [f"{k}: grants {sorted(verbs(k))}, needs get and list" for k in sorted(used) if not {"get", "list"} <= verbs(k)]
if bad:
    print("FAIL " + "; ".join(bad), file=sys.stderr); sys.exit(1)
print("ok   api-gateway ClusterRole reads every kind its routers list (" + ", ".join(sorted(used)) + ")")
'
