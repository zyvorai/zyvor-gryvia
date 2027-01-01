# Copyright 2027 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Job timeline: ``GET /api/jobs/{name}/timeline``.

Every entry comes from something the cluster reports: the job's creation time, status, conditions and idle history,
its pods, and Kubernetes events. Nothing is inferred: a step nobody recorded is missing, and an entry without a
recorded time has ``time: null``. Events expire (by default after an hour), so an old job shows mostly status.
"""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Request

from .common import Deps, run
from .jobs import JOB_LABEL, KIND, MAX_EVENT_PODS, PLURAL, _ts, job_events_of
from .jobview import WAITING_PHASES
from .uiutil import NAME_MAX, NAME_PATTERN, find_one, prune
from .why import condition, explain, is_waiting

MAX_ENTRIES = 200
# Normal events worth a place on the timeline; every Warning event is included.
EVENT_REASONS = {"Scheduled", "SuccessfulCreate", "Preempted", "Killing", "FabricAwarePlacement"}
# Already told by status.idleHistory.
IDLE_EVENT_REASONS = {"IdleGPU", "IdleGPUSuspended"}
IDLE_ACTIONS = {
    "Warned": ("Idle GPU warning", "warn"), "Suspended": ("Suspended: idle GPUs", "warn"),
    "Resumed": ("Resumed", "info"), "Kept": ("Kept running", "info"),
    "Recovered": ("GPUs busy again", "ok"), "Cancelled": ("Cancelled: idle GPUs", "bad"),
}
FINISHED = {
    "Succeeded": ("finished", "Finished", "ok"), "Failed": ("failed", "Failed", "bad"),
    "Cancelled": ("cancelled", "Cancelled", "warn"), "Preempted": ("preempted", "Preempted", "warn"),
}


def entry(stage: str, title: str, time: Any = None, detail: Optional[str] = None, tone: str = "info",
          source: str = "status", obj: Optional[str] = None) -> Dict[str, Any]:
    out = prune({"stage": stage, "title": title, "detail": detail or None, "tone": tone, "source": source,
                 "object": obj})
    out["time"] = _ts(time)
    return out


def queue_entries(job: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for kind, label in (("KueueAdmitted", "Kueue"), ("NativeAdmitted", "the native queue")):
        cond = condition(job, kind)
        if cond and cond.get("status") == "True":
            out.append(entry("admitted", f"Admitted by {label}", cond.get("lastTransitionTime"), cond.get("message")))
        elif cond and kind == "KueueAdmitted":
            out.append(entry("queued", "Queued in Kueue", cond.get("lastTransitionTime"), cond.get("message")))
    native = condition(job, "NativeQueued")
    if native and native.get("status") == "True":
        out.append(entry("queued", "Queued in the native queue", native.get("lastTransitionTime"),
                         native.get("message")))
    if not out and (job.get("status") or {}).get("phase") == "Queued":
        out.append(entry("queued", "Queued", detail=(job.get("status") or {}).get("message")))
    return out


def pod_entries(pods: List[Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for pod in pods:
        name, st = pod.metadata.name, pod.status
        node = getattr(pod.spec, "node_name", None)
        for c in getattr(st, "conditions", None) or []:
            if c.type == "PodScheduled" and c.status == "True":
                out.append(entry("scheduled", "Pod scheduled", getattr(c, "last_transition_time", None),
                                 f"on node {node}" if node else None, source="pod", obj=f"Pod/{name}"))
        for cs in [*(getattr(st, "init_container_statuses", None) or []),
                   *(getattr(st, "container_statuses", None) or [])]:
            restarts = getattr(cs, "restart_count", None) or 0
            running = getattr(getattr(cs, "state", None), "running", None)
            started = getattr(running, "started_at", None)
            if started is not None:
                out.append(entry("started", "Container started", started, f"container {cs.name}", tone="ok",
                                 source="pod", obj=f"Pod/{name}"))
            if not restarts:
                continue
            last = getattr(getattr(cs, "last_state", None), "terminated", None)
            why = ""
            if last is not None:
                why = f"; last exit: {getattr(last, 'reason', None) or 'unknown'}"
                if getattr(last, "exit_code", None) is not None:
                    why += f" (code {last.exit_code})"
            out.append(entry("restarted", "Container restarted", getattr(last, "finished_at", None),
                             f"container {cs.name} restarted {restarts} time{'s' if restarts != 1 else ''}{why}",
                             tone="warn", source="pod", obj=f"Pod/{name}"))
    return out


def status_entries(job: Dict[str, Any]) -> List[Dict[str, Any]]:
    status, md = job.get("status") or {}, job.get("metadata") or {}
    phase = status.get("phase") or "Pending"
    out = [entry("submitted", "Submitted", md.get("creationTimestamp"), source="job")]
    out += queue_entries(job)
    placed = condition(job, "Scheduled")
    if placed and placed.get("status") == "True":
        out.append(entry("scheduled", "Placement chosen", placed.get("lastTransitionTime"), placed.get("message")))
    if status.get("startTime") and phase != "Rejected":
        out.append(entry("started", "Job started", status["startTime"], tone="ok"))
    recovered = condition(job, "RecoveredFromNodeLoss")
    if recovered and recovered.get("status") == "True":
        out.append(entry("restarted", "Recovered from a lost node", recovered.get("lastTransitionTime"),
                         recovered.get("message"), tone="warn"))
    retries = status.get("retries") or 0
    if retries:
        out.append(entry("restarted", "Pod failures", detail=f"{retries} failed pod{'s' if retries != 1 else ''} "
                         "counted by the workload", tone="warn"))
    history = status.get("idleHistory") or []
    for h in history:
        title, tone = IDLE_ACTIONS.get(h.get("action"), (f"Idle GPU: {h.get('action')}", "info"))
        detail = h.get("message")
        if h.get("by"):
            detail = f"{detail + ' ' if detail else ''}(by {h['by']})"
        out.append(entry("idle", title, h.get("time"), detail, tone=tone))
    idle = condition(job, "IdleGPU")
    if not history and idle and idle.get("status") == "True":
        out.append(entry("idle", "Idle GPU warning", idle.get("lastTransitionTime"), idle.get("message"), tone="warn"))
    if phase == "Rejected":
        rejected = condition(job, "Rejected") or {}
        out.append(entry("rejected", "Rejected", rejected.get("lastTransitionTime"),
                         rejected.get("message") or status.get("message"), tone="bad"))
    elif phase in FINISHED:
        stage, title, tone = FINISHED[phase]
        out.append(entry(stage, title, status.get("completionTime"), status.get("message"), tone=tone))
    return out


def waiting_entry(job: Dict[str, Any], pods: List[Any]) -> Optional[Dict[str, Any]]:
    """What the job and its pods say is holding it back right now (the why panel also looks at the nodes)."""
    phase = (job.get("status") or {}).get("phase") or ""
    if phase == "Rejected" or not is_waiting(job, pods):
        return None
    main, _also = explain(job, pods, None, None, None)
    title = "Waiting" if main["category"] == "Unknown" else f"Waiting: {main['title']}"
    detail = main["detail"]
    if main["category"] == "Unknown":
        detail = (job.get("status") or {}).get("message") or "The job and its pods do not say why."
    return entry("waiting", title, detail=detail, tone="warn")


def event_entries(events: List[Any], since: Optional[str], have_idle_history: bool) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for ev in events:
        reason, kind = getattr(ev, "reason", None) or "", getattr(ev, "type", None)
        if kind != "Warning" and reason not in EVENT_REASONS:
            continue
        if have_idle_history and reason in IDLE_EVENT_REASONS:
            continue
        when = _ts(getattr(ev, "last_timestamp", None) or getattr(ev, "event_time", None)
                   or getattr(ev, "first_timestamp", None))
        # An earlier object of the same name can leave events behind.
        if since and when and when < since:
            continue
        obj = getattr(ev, "involved_object", None)
        count = getattr(ev, "count", None) or 1
        message = getattr(ev, "message", None)
        if count > 1:
            message = f"{message or ''} (seen {count} times)".strip()
        out.append(entry("event", reason or "Event", when, message, tone="warn" if kind == "Warning" else "info",
                         source="event", obj=f"{getattr(obj, 'kind', '')}/{getattr(obj, 'name', '')}"))
    return out


def ordered(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Oldest first; entries without a recorded time last. Over the cap the oldest are dropped, never "submitted"."""
    items = sorted(items, key=lambda e: (e["time"] is None, e["time"] or ""))
    if len(items) <= MAX_ENTRIES:
        return items
    first = [e for e in items if e["stage"] == "submitted"]
    rest = [e for e in items if e["stage"] != "submitted"]
    return first + rest[-(MAX_ENTRIES - len(first)):]


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()

    @router.get("/api/jobs/{name}/timeline")
    @deps.limiter.limit("60/minute")
    async def timeline(request: Request, name: str = Path(min_length=1, max_length=NAME_MAX, pattern=NAME_PATTERN),
                       _=Depends(deps.verify_auth)):
        job, ns = await find_one(request, deps, PLURAL, name)
        status = job.get("status") or {}
        notes: List[str] = []
        pods: List[Any] = []
        try:
            res = await run(deps.k8s_core.list_namespaced_pod, ns, label_selector=f"{JOB_LABEL}={name}")
            pods = list(getattr(res, "items", None) or [])
        except Exception:  # noqa: BLE001 - a missing input only narrows the timeline
            notes.append("Could not read the job's pods.")
        # The workload is a batch Job named like the job, or a StatefulSet "<name>-training".
        targets = [(KIND, name), ("Job", name), ("StatefulSet", f"{name}-training")]
        targets += [("Pod", p.metadata.name) for p in pods[:MAX_EVENT_PODS]]
        events: List[Any] = []
        try:
            events = await job_events_of(deps, ns, targets)
        except HTTPException:
            notes.append("Could not read Kubernetes events.")
        if len(pods) > MAX_EVENT_PODS:
            notes.append(f"Events are read for the first {MAX_EVENT_PODS} of {len(pods)} pods.")

        items = status_entries(job) + pod_entries(pods)
        items += event_entries(events, _ts((job.get("metadata") or {}).get("creationTimestamp")),
                               bool(status.get("idleHistory")))
        waiting = waiting_entry(job, pods)
        if waiting:
            items.append(waiting)
        phase = status.get("phase") or "Pending"
        return {"name": name, "namespace": ns, "phase": phase, "waiting": bool(waiting) or phase in WAITING_PHASES,
                "observedAt": _ts(datetime.now(timezone.utc)), "items": ordered(items), "notes": notes}

    return router
