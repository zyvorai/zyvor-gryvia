# Copyright 2027 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Job runtime detail routes: pods, logs and events of a GryviaAIJob for the dashboard.

Every route resolves the job in the caller's own namespaces first (``find_one``), so a tenant gets 404 for another
tenant's job, and only pods labelled with that job in that namespace can be read."""
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import PlainTextResponse
from kubernetes.client.exceptions import ApiException

from .common import Deps, http_error, patch_item, run
from .uiutil import NAME_MAX, NAME_PATTERN, find_one, prune

PLURAL = "gryviaaijobs"
KIND = "GryviaAIJob"
JOB_LABEL = "gryvia.io/job"
MAX_EVENTS = 100
MAX_EVENT_PODS = 20
MAX_LINE = 4096
MAX_DOWNLOAD_LINES = 50000
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
# Read by the ai-operator (operators/ai-operator/controllers/gryviaidlereclaim_controller.go).
KEEP_UNTIL = "gryvia.io/idle-keep-until"
KEPT_BY = "gryvia.io/idle-kept-by"
IDLE_SUSPENDED = "gryvia.io/idle-suspended-at"
MAX_KEEP_HOURS = 168
_CTRL_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")  # all control chars except \t
TERMINAL_PHASES = {"Succeeded", "Failed", "Cancelled", "Rejected"}
KUEUE_QUEUE_LABEL = "kueue.x-k8s.io/queue-name"


def resize_bounds(job: Dict[str, Any]) -> Tuple[int, int]:
    """(minNodes, nodes) of an elastic job that can be resized now; HTTPException 409 otherwise."""
    dist = (job.get("spec") or {}).get("distributed") or {}
    elastic = dist.get("elastic")
    if not dist.get("enabled") or not isinstance(elastic, dict):
        raise HTTPException(status_code=409, detail="only elastic jobs (spec.distributed.elastic) can be resized")
    phase = (job.get("status") or {}).get("phase")
    if phase in TERMINAL_PHASES:
        raise HTTPException(status_code=409, detail=f"job is {phase}")
    if ((job.get("metadata") or {}).get("labels") or {}).get(KUEUE_QUEUE_LABEL):
        raise HTTPException(status_code=409, detail="Kueue picks the size of a Kueue-managed job")
    return int(elastic.get("minNodes") or 1), int(dist.get("nodes") or 0)


def _caller(request: Request) -> str:
    claims = getattr(request.state, "user_claims", None) or {}
    who = claims.get("preferred_username") or claims.get("email") or claims.get("sub")
    return str(who or getattr(request.state, "role", None) or "api")[:128]


def _ts(value: Any) -> Optional[str]:
    """RFC3339 string for a datetime or string timestamp; None if unknown."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(value)


def _sort_key(value: Any) -> str:
    return _ts(value) or ""


def _pod_meta(pod: Any) -> Tuple[str, Any]:
    md = getattr(pod, "metadata", None)
    return getattr(md, "name", None) or "", getattr(md, "creation_timestamp", None)


def _container_state(cs: Any) -> Tuple[Optional[str], Optional[str]]:
    state = getattr(cs, "state", None)
    for key in ("running", "waiting", "terminated"):
        st = getattr(state, key, None) if state is not None else None
        if st is not None:
            return key, getattr(st, "reason", None) or None
    return None, None


def _pod_ui(pod: Any) -> Dict[str, Any]:
    name, _created = _pod_meta(pod)
    spec, st = getattr(pod, "spec", None), getattr(pod, "status", None)
    containers: List[Dict[str, Any]] = []
    restarts = 0
    for cs in (getattr(st, "container_statuses", None) or []):
        state, reason = _container_state(cs)
        count = getattr(cs, "restart_count", None) or 0
        restarts += count
        containers.append(prune({
            "name": getattr(cs, "name", None),
            "ready": getattr(cs, "ready", None),
            "state": state,
            "restartCount": count,
            "reason": reason,
        }))
    msg = getattr(st, "message", None)
    return prune({
        "name": name,
        "phase": getattr(st, "phase", None),
        "node": getattr(spec, "node_name", None) or None,
        "podIP": getattr(st, "pod_ip", None) or None,
        "startTime": _ts(getattr(st, "start_time", None)),
        "restarts": restarts,
        "message": msg if isinstance(msg, str) and msg else None,
        "containers": containers,
    })


def _clean_line(line: str) -> str:
    return _CTRL_RE.sub("", line)[:MAX_LINE]


def _event_ui(ev: Any) -> Dict[str, Any]:
    obj = getattr(ev, "involved_object", None)
    first = getattr(ev, "first_timestamp", None) or getattr(ev, "event_time", None)
    last = (getattr(ev, "last_timestamp", None) or getattr(ev, "event_time", None)
            or getattr(ev, "first_timestamp", None))
    kind, oname = getattr(obj, "kind", None), getattr(obj, "name", None)
    return prune({
        "type": getattr(ev, "type", None),
        "reason": getattr(ev, "reason", None),
        "message": getattr(ev, "message", None),
        "count": getattr(ev, "count", None) or 1,
        "firstSeen": _ts(first),
        "lastSeen": _ts(last),
        "object": f"{kind}/{oname}" if kind and oname else None,
    })


def _default_pod(pods: List[Any]) -> Optional[Any]:
    """The newest running pod, else the newest pod."""
    def rank(p: Any) -> Tuple[int, str]:
        running = getattr(getattr(p, "status", None), "phase", None) == "Running"
        st = getattr(getattr(p, "status", None), "start_time", None) or _pod_meta(p)[1]
        return (1 if running else 0, _sort_key(st))
    return max(pods, key=rank) if pods else None


def _containers(pod: Any) -> List[str]:
    """Container names of a pod: main containers first, then init containers."""
    spec, st = getattr(pod, "spec", None), getattr(pod, "status", None)
    names: List[str] = []
    for source in (getattr(spec, "containers", None), getattr(st, "container_statuses", None),
                   getattr(spec, "init_containers", None), getattr(st, "init_container_statuses", None)):
        for c in source or []:
            if getattr(c, "name", None) and c.name not in names:
                names.append(c.name)
    return names


async def job_events_of(deps: Deps, ns: str, targets: List[Tuple[str, str]]) -> List[Any]:
    """Kubernetes events of the (kind, name) objects in ``ns``; raises HTTPException."""
    found: List[Any] = []
    for kind, oname in targets:
        selector = f"involvedObject.name={oname},involvedObject.kind={kind}"
        try:
            res = await run(deps.k8s_core.list_namespaced_event, ns, field_selector=selector)
        except Exception as exc:  # noqa: BLE001
            raise http_error(exc, f"list events of {kind}/{oname}") from exc
        for ev in (getattr(res, "items", None) or []):
            obj = getattr(ev, "involved_object", None)
            # Defend against a server that ignores the selector.
            if getattr(obj, "name", oname) == oname and getattr(obj, "kind", kind) == kind:
                found.append(ev)
    return found


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()
    JobName = Path(min_length=1, max_length=NAME_MAX, pattern=NAME_PATTERN)

    async def _job_pods(request: Request, name: str) -> Tuple[str, List[Any]]:
        _job, ns = await find_one(request, deps, PLURAL, name)
        try:
            res = await run(deps.k8s_core.list_namespaced_pod, ns, label_selector=f"{JOB_LABEL}={name}")
        except Exception as exc:  # noqa: BLE001
            raise http_error(exc, f"list pods of job {name}") from exc
        return ns, list(getattr(res, "items", None) or [])

    @router.get("/api/jobs/{name}/pods")
    @deps.limiter.limit("60/minute")
    async def job_pods(request: Request, name: str = JobName, _=Depends(deps.verify_auth)):
        _ns, pods = await _job_pods(request, name)
        return {"items": [_pod_ui(p) for p in pods]}

    @router.post("/api/jobs/{name}/resize")
    @deps.limiter.limit("10/minute")
    async def resize_job(request: Request, name: str = JobName, _=Depends(deps.verify_auth)):
        """Set spec.distributed.elastic.desiredNodes; the ai-operator resizes the job's Indexed Job."""
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="request body must be JSON")
        nodes = body.get("nodes") if isinstance(body, dict) else None
        if not isinstance(nodes, int) or isinstance(nodes, bool):
            raise HTTPException(status_code=400, detail="nodes must be an integer")
        job, ns = await find_one(request, deps, PLURAL, name)
        low, high = resize_bounds(job)
        if not low <= nodes <= high:
            raise HTTPException(status_code=400,
                                detail=f"nodes must be between minNodes ({low}) and distributed.nodes ({high})")
        patch = {"spec": {"distributed": {"elastic": {"desiredNodes": nodes}}}}
        updated = await patch_item(deps, PLURAL, name, patch, ns)
        current = ((updated.get("status") or {}).get("elastic") or {}).get("currentNodes")
        return {"name": name, "namespace": ns, "desiredNodes": nodes, "minNodes": low, "maxNodes": high,
                "currentNodes": current}

    @router.post("/api/jobs/{name}/keep-running")
    @deps.limiter.limit("10/minute")
    async def keep_running(request: Request, name: str = JobName, _=Depends(deps.verify_auth)):
        """Hold off idle reclaim and idleTimeout for some hours; resume a job that idle reclaim suspended."""
        try:
            raw = await request.body()
            body = json.loads(raw) if raw else {}
        except ValueError:
            raise HTTPException(status_code=400, detail="request body must be JSON")
        hours = body.get("hours", 4) if isinstance(body, dict) else None
        if not isinstance(hours, int) or isinstance(hours, bool) or not 1 <= hours <= MAX_KEEP_HOURS:
            raise HTTPException(status_code=400, detail=f"hours must be an integer from 1 to {MAX_KEEP_HOURS}")
        job, ns = await find_one(request, deps, PLURAL, name)
        phase = (job.get("status") or {}).get("phase")
        if phase in TERMINAL_PHASES:
            raise HTTPException(status_code=409, detail=f"job is {phase}")
        until = _ts(datetime.now(timezone.utc) + timedelta(hours=hours))
        patch: Dict[str, Any] = {"metadata": {"annotations": {KEEP_UNTIL: until, KEPT_BY: _caller(request)}}}
        # Only undo a suspension idle reclaim made, never one a user set.
        annotations = (job.get("metadata") or {}).get("annotations") or {}
        resumed = bool(annotations.get(IDLE_SUSPENDED) and (job.get("spec") or {}).get("suspend"))
        if resumed:
            patch["spec"] = {"suspend": False}
        await patch_item(deps, PLURAL, name, patch, ns)
        return {"name": name, "namespace": ns, "keepUntil": until, "resumed": resumed}

    async def _log_target(request: Request, name: str, pod: Optional[str],
                          container: Optional[str]) -> Tuple[str, Optional[Any], List[str], Optional[str]]:
        """(namespace, pod, its containers, chosen container); 404 for a pod or container that is not the job's."""
        ns, pods = await _job_pods(request, name)
        if pod is None:
            chosen = _default_pod(pods)
        else:
            chosen = next((p for p in pods if _pod_meta(p)[0] == pod), None)
            if chosen is None:
                raise HTTPException(status_code=404, detail=f"pod {pod}: Not Found")
        names = _containers(chosen) if chosen is not None else []
        if container is not None and container not in names:
            raise HTTPException(status_code=404, detail=f"container {container}: Not Found")
        return ns, chosen, names, container or (names[0] if names else None)

    async def _read_log(ns: str, pod_name: str, container: Optional[str], previous: bool,
                        **kwargs: Any) -> Tuple[List[str], Optional[str]]:
        """(lines, message). A container with no output to read yet is a message, not an error."""
        if container:
            kwargs["container"] = container
        if previous:
            kwargs["previous"] = True
        try:
            raw = await run(deps.k8s_core.read_namespaced_pod_log, pod_name, ns, timestamps=True, **kwargs)
        except ApiException as exc:
            if exc.status == 400:
                return [], ("there is no earlier instance of this container" if previous
                            else "container is not running yet")
            raise http_error(exc, f"read logs of pod {pod_name}") from exc
        except Exception as exc:  # noqa: BLE001
            raise http_error(exc, f"read logs of pod {pod_name}") from exc
        # Split on \n only (str.splitlines also splits on \r, \x0b, \x1c... which would gryviaate lines).
        lines = raw.split("\n") if isinstance(raw, str) else []
        if lines and lines[-1] == "":
            lines.pop()
        return lines, None

    PodName = Query(default=None, max_length=253)
    ContainerName = Query(default=None, max_length=NAME_MAX)

    @router.get("/api/jobs/{name}/logs")
    @deps.limiter.limit("60/minute")
    async def job_logs(request: Request, name: str = JobName,
                       pod: Optional[str] = PodName,
                       container: Optional[str] = ContainerName,
                       previous: bool = Query(default=False),
                       tail: int = Query(default=200, ge=1, le=2000),
                       _=Depends(deps.verify_auth)):
        ns, chosen, containers, container = await _log_target(request, name, pod, container)
        if chosen is None:
            return {"pod": None, "container": None, "containers": [], "lines": [], "truncated": False,
                    "message": "no pods yet"}
        pod_name = _pod_meta(chosen)[0]
        lines, message = await _read_log(ns, pod_name, container, previous, tail_lines=tail + 1)
        truncated = len(lines) > tail
        if truncated:
            lines = lines[-tail:]
        out: Dict[str, Any] = {"pod": pod_name, "container": container, "containers": containers,
                               "lines": [_clean_line(ln) for ln in lines], "truncated": truncated}
        if message:
            out["message"] = message
        return out

    @router.get("/api/jobs/{name}/logs/download")
    @deps.limiter.limit("10/minute")
    async def download_job_logs(request: Request, name: str = JobName,
                                pod: Optional[str] = PodName,
                                container: Optional[str] = ContainerName,
                                previous: bool = Query(default=False),
                                tail: int = Query(default=10000, ge=1, le=MAX_DOWNLOAD_LINES),
                                _=Depends(deps.verify_auth)):
        """The log as a text file: the last ``tail`` lines, at most MAX_DOWNLOAD_BYTES."""
        ns, chosen, _names, container = await _log_target(request, name, pod, container)
        if chosen is None:
            raise HTTPException(status_code=404, detail="no pods yet")
        pod_name = _pod_meta(chosen)[0]
        lines, message = await _read_log(ns, pod_name, container, previous, tail_lines=tail,
                                         limit_bytes=MAX_DOWNLOAD_BYTES)
        if message:
            raise HTTPException(status_code=409, detail=message)
        text = "".join(_CTRL_RE.sub("", ln) + "\n" for ln in lines)
        # Measured before control characters are removed, so it compares with what the kubelet counted.
        if sum(len(ln.encode("utf-8", "replace")) + 1 for ln in lines) >= MAX_DOWNLOAD_BYTES - 1:
            # The kubelet cuts at the byte limit from the end, so say that the newest lines are missing.
            text += "[gryvia] cut at 10 MiB; download fewer lines to get the newest ones\n"
        filename = "-".join(x for x in (pod_name, container) if x) + ".log"
        return PlainTextResponse(text, headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @router.get("/api/jobs/{name}/events")
    @deps.limiter.limit("60/minute")
    async def job_events(request: Request, name: str = JobName, _=Depends(deps.verify_auth)):
        ns, pods = await _job_pods(request, name)
        targets = [(KIND, name)] + [("Pod", _pod_meta(p)[0]) for p in pods[:MAX_EVENT_PODS]]
        events = [_event_ui(ev) for ev in await job_events_of(deps, ns, targets)]
        events.sort(key=lambda e: e.get("lastSeen") or "", reverse=True)
        return {"items": events[:MAX_EVENTS]}

    return router
