#!/usr/bin/env bash
# Exercise an existing NVIDIA DRA DeviceClass, without installing or modifying its driver.
set -euo pipefail
: "${GPU_LAB_CONTEXT:?required test context}"
: "${GPU_LAB_NAMESPACE:?required isolated namespace}"
: "${GPU_DRA_CLASS:?required existing DeviceClass}"
[[ "$GPU_DRA_CLASS" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || exit 2
timeout="${GPU_LAB_TIMEOUT:-900}"
[[ "$timeout" =~ ^[1-9][0-9]{0,3}$ ]] || exit 2
image="${GPU_IMAGE:-pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime}"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
k=(kubectl --context "$GPU_LAB_CONTEXT" -n "$GPU_LAB_NAMESPACE" --request-timeout=30s)
name="gryvia-dra-$(date +%s)-$RANDOM"
out="${GPU_LAB_OUTPUT:-gpu-lab-results}"
mkdir -p "$out"
claim_created=false
pod_created=false
config_created=false
cleanup() {
  if $pod_created; then "${k[@]}" delete pod "$name" --ignore-not-found --wait=true --timeout=25s >&2 || return 1; fi
  if $claim_created; then "${k[@]}" delete resourceclaim "$name" --ignore-not-found --wait=true --timeout=25s >&2 || return 1; fi
  if $config_created; then "${k[@]}" delete configmap "$name" --ignore-not-found >&2 || return 1; fi
}
trap 'rc=$?; cleanup || rc=1; exit "$rc"' EXIT
"${k[@]}" get deviceclass "$GPU_DRA_CLASS" -o json > "$out/deviceclass.json"
"${k[@]}" create configmap "$name" --from-file=probe.py="$root/cuda_probe.py"
config_created=true
python3 - "$name" "$GPU_DRA_CLASS" <<'PY' | "${k[@]}" create -f -
import json,sys
name,cls=sys.argv[1:]
print(json.dumps({"apiVersion":"resource.k8s.io/v1","kind":"ResourceClaim","metadata":{"name":name},"spec":{"devices":{"requests":[{"name":"gpu","exactly":{"deviceClassName":cls,"allocationMode":"ExactCount","count":1}}]}}}))
PY
claim_created=true
python3 - "$name" "$image" "$timeout" <<'PY' | "${k[@]}" create -f -
import json,sys
name,image,timeout=sys.argv[1:]
print(json.dumps({"apiVersion":"v1","kind":"Pod","metadata":{"name":name},"spec":{
"restartPolicy":"Never","activeDeadlineSeconds":int(timeout),"automountServiceAccountToken":False,
"resourceClaims":[{"name":"gpu","resourceClaimName":name}],
"containers":[{"name":"probe","image":image,"command":["python","/probe/probe.py","--min-gpus","1"],
"resources":{"claims":[{"name":"gpu"}]},"securityContext":{"allowPrivilegeEscalation":False,"capabilities":{"drop":["ALL"]}},
"volumeMounts":[{"name":"probe","mountPath":"/probe","readOnly":True}]}],
"volumes":[{"name":"probe","configMap":{"name":name}}]}}))
PY
pod_created=true
rc=0
deadline=$((SECONDS+timeout))
while :; do
  phase=$("${k[@]}" get pod "$name" -o jsonpath='{.status.phase}') || { rc=1; break; }
  [[ "$phase" == Succeeded ]] && break
  if [[ "$phase" == Failed ]] || ((SECONDS>=deadline)); then rc=1; break; fi
  sleep 5
done
"${k[@]}" get resourceclaim "$name" -o json > "$out/dra-claim.json" || rc=1
"${k[@]}" get pod "$name" -o json > "$out/dra-pod.json" || rc=1
"${k[@]}" logs "$name" > "$out/dra-probe.log" 2>&1 || rc=1
python3 - "$out/dra-claim.json" <<'PY' || rc=1
import json,sys
with open(sys.argv[1]) as f: obj=json.load(f)
assert obj.get("status",{}).get("allocation",{}).get("devices",{}).get("results"), "no DRA allocation recorded"
PY
exit "$rc"
