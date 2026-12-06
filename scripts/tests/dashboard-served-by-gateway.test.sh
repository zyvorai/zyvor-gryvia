#!/usr/bin/env bash
# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

# The dashboard is served by the API gateway (services/api-gateway/spa.py), not by a separate web server. The chart
# renders no gryvia-ui Deployment, keeps the gryvia-ui Service (443, HTTPS) pointing at the gateway pods, and with
# networkPolicy.enabled lets the gateway take 8080 from any client, since it is now also the dashboard's front door.
set -euo pipefail
cd "$(dirname "$0")/../.."
if [[ ! -d helm/gryvia/charts ]]; then
  helm repo add nvidia https://helm.ngc.nvidia.com/nvidia --force-update >/dev/null
  helm dependency build helm/gryvia >/dev/null
fi
helm template gryvia helm/gryvia -n gryvia-system --kube-version 1.33.0 --set networkPolicy.enabled=true | python3 -c '
import sys, yaml
docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
bad = []
if any(d["kind"] == "Deployment" and "gryvia-ui" in d["metadata"]["name"] for d in docs): bad.append("a gryvia-ui Deployment is rendered")
if any(d["kind"] in ("ServiceAccount", "PodDisruptionBudget") and d["metadata"]["name"] == "gryvia-ui" for d in docs): bad.append("a gryvia-ui ServiceAccount or PDB is rendered")
svc = next((d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "gryvia-ui"), None)
if not svc: bad.append("no gryvia-ui Service")
else:
    if svc["spec"]["selector"] != {"app": "gryvia-api-gateway"}: bad.append("gryvia-ui does not select the gateway pods")
    if svc["spec"]["ports"][0]["port"] != 443: bad.append("gryvia-ui is not on 443")
np = next((d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "gryvia-api-gateway"), None)
if not np: bad.append("no gateway NetworkPolicy")
else:
    rule = np["spec"]["ingress"][0]
    if "from" in rule: bad.append("the gateway NetworkPolicy still restricts the source")
    if [p["port"] for p in rule["ports"]] != [8080]: bad.append("the gateway NetworkPolicy does not allow exactly 8080")
imgs = [c["image"] for d in docs if d["kind"] == "Deployment" for c in d["spec"]["template"]["spec"]["containers"]]
if any("gryvia-ui" in i for i in imgs): bad.append("an image named gryvia-ui is still used")
if bad:
    print("FAIL " + "; ".join(bad), file=sys.stderr); sys.exit(1)
print("ok   no UI pods or image; gryvia-ui Service selects the gateway; NetworkPolicy lets 8080 in from anywhere")
'
