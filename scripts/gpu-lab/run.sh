#!/usr/bin/env bash
# Run only on an explicitly selected test cluster. No host mutation.
set -euo pipefail
: "${GPU_LAB_CONTEXT:?Set GPU_LAB_CONTEXT to your test Kubernetes context}"
: "${GPU_LAB_NAMESPACE:?Set GPU_LAB_NAMESPACE to an existing dedicated namespace}"
GPU_COUNT="${GPU_COUNT:-1}"
GPU_RESOURCE="${GPU_RESOURCE:-nvidia.com/gpu}"
GPU_IMAGE="${GPU_IMAGE:-pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime}"
TIMEOUT="${GPU_LAB_TIMEOUT:-900}"
[[ "$GPU_COUNT" =~ ^[1-9][0-9]?$ ]] && ((GPU_COUNT <= 64)) || exit 2
[[ "$TIMEOUT" =~ ^[1-9][0-9]{0,3}$ ]] || exit 2
[[ "$GPU_RESOURCE" =~ ^nvidia\.com/(gpu|mig-[a-z0-9.-]+)$ ]] || exit 2
root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
k=(kubectl --context "$GPU_LAB_CONTEXT" -n "$GPU_LAB_NAMESPACE")
name="gryvia-gpu-lab-$(date +%s)-$RANDOM"
out="${GPU_LAB_OUTPUT:-gpu-lab-results}"
mkdir -p "$out"
cleanup() {
  "${k[@]}" delete job "$name" --ignore-not-found --wait=false >&2 || true
  "${k[@]}" delete configmap "$name" --ignore-not-found >&2 || true
}
trap cleanup EXIT
"${k[@]}" get namespace "$GPU_LAB_NAMESPACE" >/dev/null
"${k[@]}" create configmap "$name" --from-file=probe.py="$root/cuda_probe.py"
python3 - "$name" "$GPU_COUNT" "$GPU_RESOURCE" "$GPU_IMAGE" "$TIMEOUT" <<'PY' | "${k[@]}" create -f -
import json,sys
name,count,resource,image,timeout=sys.argv[1:]
count=int(count)
print(json.dumps({"apiVersion":"batch/v1","kind":"Job","metadata":{"name":name},"spec":{
"backoffLimit":0,"activeDeadlineSeconds":int(timeout),"template":{"spec":{
"restartPolicy":"Never","automountServiceAccountToken":False,
"containers":[{"name":"probe","image":image,"command":["python","/probe/probe.py","--min-gpus",str(count)],
"resources":{"limits":{resource:count},"requests":{resource:count}},
"securityContext":{"allowPrivilegeEscalation":False,"capabilities":{"drop":["ALL"]}},
"volumeMounts":[{"name":"probe","mountPath":"/probe","readOnly":True}]}],
"volumes":[{"name":"probe","configMap":{"name":name}}]}}}}))
PY
rc=0
"${k[@]}" wait --for=condition=complete "job/$name" --timeout="${TIMEOUT}s" || rc=1
"${k[@]}" logs "job/$name" > "$out/cuda-probe.log" 2>&1 || rc=1
"${k[@]}" get job "$name" -o json > "$out/job.json" || rc=1
"${k[@]}" get pods -l "job-name=$name" -o json > "$out/pods.json" || rc=1
cat "$out/cuda-probe.log"
exit "$rc"
