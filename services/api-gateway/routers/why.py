# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Why is a job waiting, and what would unblock it.

``GET /api/jobs/{name}/why`` answers for every backend (Kueue, KAI, the native queue, built-in placement) from
what the cluster says right now: the job's status (including ``status.queueExplanation``), its pods, the nodes and
the reservation it names. A cause is only reported when one of those shows it; otherwise the answer is that the
cause is unknown, and there is no suggested action.
"""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

from .common import Deps, get_item, list_items, run
from .jobview import PLURAL, WAITING_PHASES, load_jobs, name_of, ns_of, num, spec_of, status_of, total_gpus
from .queue import waiting_order
from .uiutil import NAME_MAX, NAME_PATTERN

JOB_LABEL = "gryvia.io/job"
GPU_RESOURCE = "nvidia.com/gpu"
RESERVATION_KEY = "gryvia.io/reservation"
RESERVED_TAINT = "gryvia.io/reserved"
RESERVED_LABEL = "gryvia.io/reserved-for"
IMAGE_REASONS = ("ImagePullBackOff", "ErrImagePull", "InvalidImageName", "ErrImageNeverPull")

Cause = Dict[str, Any]


def cause(category: str, title: str, detail: Optional[str] = None, action: Optional[str] = None) -> Cause:
    return {"category": category, "title": title, "detail": detail or None, "action": action}


def condition(job: Dict[str, Any], kind: str) -> Optional[Dict[str, Any]]:
    return next((c for c in status_of(job).get("conditions") or [] if c.get("type") == kind), None)


def _distributed(job: Dict[str, Any]) -> Dict[str, Any]:
    d = spec_of(job).get("distributed") or {}
    return d if d.get("enabled") else {}


def gpus_per_node(job: Dict[str, Any]) -> int:
    """GPUs each pod asks for (the operator's getGPUsPerPod)."""
    gpus = int(num(spec_of(job).get("gpus")))
    dist = _distributed(job)
    if dist:
        return int(num(dist.get("gpusPerNode"))) or (1 if gpus else 0)
    return max(0, gpus)


def nodes_needed(job: Dict[str, Any]) -> int:
    dist = _distributed(job)
    if not dist:
        return 1
    minimum = num((dist.get("elastic") or {}).get("minNodes"))
    return int(minimum or num(dist.get("nodes")) or 1)


def backend_of(job: Dict[str, Any], pods: List[Any]) -> str:
    if status_of(job).get("phase") == "Rejected":
        return "admission"
    kueue = condition(job, "KueueAdmitted")
    if kueue and kueue.get("reason") != "LocalQueueNotFound":
        return "kueue"
    if condition(job, "NativeQueued") or condition(job, "NativeAdmitted"):
        return "native"
    scheduled = (condition(job, "Scheduled") or {}).get("message") or ""
    if "KAI" in scheduled or any(getattr(p.spec, "scheduler_name", None) == "kai-scheduler" for p in pods):
        return "kai"
    if "Kueue" in scheduled:
        return "kueue"
    return "builtin"


# -- causes read from the job and its pods ----------------------------------------------------------------------

def rejection(job: Dict[str, Any]) -> Cause:
    cond = condition(job, "Rejected") or {}
    reason = cond.get("reason") or ""
    detail = cond.get("message") or status_of(job).get("message")
    known = {
        "BudgetExceeded": ("Budget", "Rejected by a budget: it will not start",
                           "Ask an administrator to raise the budget, or wait for the budget period to end, "
                           "then submit the job again."),
        "QuotaExceeded": ("Quota", "Rejected by quota: it will not start",
                          "Request fewer GPUs or ask an administrator to raise the quota, then submit the job again."),
        "GpuTypeNotAllowed": ("GpuTypeNotAllowed", "The GPU type is not allowed: it will not start",
                              "Submit the job again with an allowed GPU type."),
        "PreflightBlocked": ("Preflight", "No node pool can hold this job: it will not start",
                             "Change the resource request so that it fits a node pool and submit again."),
    }
    category, title, action = known.get(reason, ("Rejected", "Rejected: it will not start", None))
    return cause(category, title, detail, action)


def image_pull(pods: List[Any]) -> Optional[Cause]:
    for pod in pods:
        st = pod.status
        for cs in [*(st.init_container_statuses or []), *(st.container_statuses or [])]:
            waiting = getattr(cs.state, "waiting", None) if cs.state else None
            if waiting is None or waiting.reason not in IMAGE_REASONS:
                continue
            detail = f"Pod {pod.metadata.name}, container {cs.name}: {waiting.reason}"
            if waiting.message:
                detail += f": {waiting.message}"
            return cause("ImagePull", "The container image cannot be pulled", detail,
                         "Check that the image name and tag exist and that the namespace has a pull secret "
                         "for its registry.")
    return None


def unschedulable_message(job: Dict[str, Any], pods: List[Any]) -> Optional[str]:
    """What a scheduler says it cannot do, or None when none has reported a failure."""
    ready = condition(job, "Ready") or {}
    if ready.get("reason") == "Unschedulable" and ready.get("status") == "False":
        return ready.get("message")
    for pod in pods:
        for c in pod.status.conditions or []:
            if c.type == "PodScheduled" and c.status == "False" and c.reason == "Unschedulable":
                return c.message or "Unschedulable"
    scheduled = condition(job, "Scheduled") or {}
    if scheduled.get("reason") == "SchedulingFailed" and scheduled.get("status") == "False":
        return scheduled.get("message") or "SchedulingFailed"
    return None


# -- causes read from the nodes ---------------------------------------------------------------------------------

def _count(value: Any) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


def _node_gpus(node: Any, resource: str) -> int:
    allocatable = (node.status.allocatable if node.status else None) or {}
    if resource == GPU_RESOURCE:
        labelled = _count((node.metadata.labels or {}).get("gryvia.io/gpu-count"))
        if labelled:
            return labelled
    return _count(allocatable.get(resource))


def _used_gpus(pods: List[Any]) -> Dict[str, int]:
    used: Dict[str, int] = {}
    for pod in pods:
        node = pod.spec.node_name
        if not node or pod.status.phase in ("Succeeded", "Failed"):
            continue
        for c in pod.spec.containers or []:
            res = c.resources
            value = ((res.requests or {}).get(GPU_RESOURCE) if res else None)
            if value is None and res:
                value = (res.limits or {}).get(GPU_RESOURCE)
            used[node] = used.get(node, 0) + _count(value)
    return used


def _ready(node: Any) -> bool:
    return any(c.type == "Ready" and c.status == "True" for c in (node.status.conditions or []))


def _tolerates(tolerations: List[Dict[str, Any]], taint: Any) -> bool:
    for t in tolerations:
        if t.get("effect") and t["effect"] != taint.effect:
            continue
        if t.get("key") and t["key"] != taint.key:
            continue
        if t.get("operator") == "Exists" or (t.get("key") and (t.get("value") or "") == (taint.value or "")):
            return True
    return False


def node_cause(job: Dict[str, Any], nodes: List[Any], cluster_pods: Optional[List[Any]], needed: int,
               reservation: Optional[Dict[str, Any]]) -> Tuple[Optional[Cause], bool]:
    """(cause, blocking). ``blocking`` causes stop the job whatever a queue or scheduler says; a cause that is
    not blocking (the GPUs are busy) only explains a failure a scheduler reported. ``cluster_pods`` None means
    the pods could not be read, so free GPUs are not judged."""
    per = gpus_per_node(job)
    if per == 0 or needed <= 0:
        return None, False
    spec = spec_of(job)
    gpu_type = spec.get("gpuType") or ""
    mig = spec.get("migProfile")
    resource = f"nvidia.com/mig-{mig}" if mig else GPU_RESOURCE
    labels = lambda n: n.metadata.labels or {}  # noqa: E731

    pool = list(nodes)
    if gpu_type and gpu_type != "any":
        pool = [n for n in pool if labels(n).get("gryvia.io/gpu") == gpu_type]
        if not pool:
            present = sorted({labels(n)["gryvia.io/gpu"] for n in nodes if labels(n).get("gryvia.io/gpu")})
            have = f"Types on the cluster: {', '.join(present)}." if present else "No node carries a GPU type label."
            return cause("NoGpuType", f"No node has GPU type {gpu_type}", have,
                         "Submit with a GPU type the cluster has, or ask an administrator to add such a node."), True
    pool = [n for n in pool if _node_gpus(n, resource) > 0]
    if not pool:
        return cause("NoGpuNodes", f"No matching node offers {resource}", f"{len(nodes)} node(s) checked.",
                     "Ask an administrator to add a GPU node or check the GPU device plugin."), True

    selector = dict(spec.get("nodeSelector") or {})
    if spec.get("network") in ("rdma", "sriov"):
        selector[f"gryvia.io/{spec['network']}"] = "true"
    matching = [n for n in pool if all(labels(n).get(k) == v for k, v in selector.items())]
    if not matching:
        wanted = ", ".join(f"{k}={v}" for k, v in sorted(selector.items()))
        return cause("NoMatchingNode", "No GPU node matches the job's node selector", f"Required labels: {wanted}.",
                     "Remove or change the node selector or network setting of the job."), True

    tolerations = list(spec.get("tolerations") or [])
    reserved = reservation if reservation and reservation.get("applied") else None
    if reserved:
        matching = [n for n in matching if labels(n).get(RESERVED_LABEL) == reserved["name"]]
        if not matching:
            state = reserved.get("state") or "unknown"
            detail = f"Reservation {reserved['name']} is {state}"
            if reserved.get("startTime"):
                detail += f" (scheduled start {reserved['startTime']})"
            return cause("ReservationNotActive", "No node of the reservation can take this job yet",
                         detail + "; no matching node carries its label.",
                         "Wait for the reservation to become active, or remove it from the job."), True
        tolerations.append({"key": RESERVED_TAINT, "operator": "Exists"})

    open_nodes, taints = [], []
    for n in matching:
        blocking = [t for t in (n.spec.taints or [])
                    if t.effect in ("NoSchedule", "NoExecute") and not _tolerates(tolerations, t)]
        if blocking:
            taints.extend(blocking)
        else:
            open_nodes.append(n)
    if len(open_nodes) < needed and taints:
        if all(t.key == RESERVED_TAINT for t in taints):
            names = sorted({labels(n).get(RESERVED_LABEL) for n in matching if labels(n).get(RESERVED_LABEL)})
            return cause("ReservedNodes", "The matching nodes are held by a reservation",
                         f"{len(open_nodes)} of {len(matching)} matching node(s) are not reserved; {needed} needed. "
                         f"Reservation(s): {', '.join(names) or 'unnamed'}.",
                         "Wait for the reservation to end, or use it if it belongs to you "
                         f"(annotation {RESERVATION_KEY})."), True
        keys = ", ".join(sorted({t.key for t in taints}))
        return cause("TaintedNodes", "The matching nodes are tainted", f"Untolerated taint(s): {keys}.",
                     "Ask an administrator about these taints."), True

    # Too few nodes is only reported when the nodes themselves, not the request, fall short.
    big = [n for n in open_nodes if _node_gpus(n, resource) >= per]
    if len(big) < needed:
        largest = max((_node_gpus(n, resource) for n in open_nodes), default=0)
        return cause("NodeTooSmall", "No set of nodes is large enough for this job",
                     f"Needs {needed} node(s) with {per} GPU(s) each; {len(big)} matching node(s) have that many "
                     f"(largest has {largest}).",
                     "Request fewer GPUs per node or fewer nodes, or ask an administrator to add nodes."), True
    usable = [n for n in big if _ready(n) and not n.spec.unschedulable]
    if len(usable) < needed:
        return cause("NodesUnavailable", "Matching nodes are not ready or cordoned",
                     f"{len(usable)} of {len(big)} suitable node(s) are ready and schedulable; {needed} needed.",
                     "Ask an administrator to restore or uncordon the nodes."), True

    share = ((job.get("metadata") or {}).get("annotations") or {}).get("gryvia.io/gpu-share")
    if mig or share or cluster_pods is None:  # slices and shares are not counted from pod requests
        return None, False
    used = _used_gpus(cluster_pods)
    free = [n for n in usable if _node_gpus(n, resource) - used.get(n.metadata.name, 0) >= per]
    if len(free) < needed:
        where = f" in reservation {reserved['name']}" if reserved else ""
        return cause("NoFreeGpus", f"The GPUs{where} are in use",
                     f"Needs {needed} node(s) with {per} free GPU(s); {len(free)} of {len(usable)} suitable "
                     "node(s) have that many now.",
                     "Wait for running jobs to finish, or request fewer GPUs per node."), False
    return None, False


# -- causes read from the queue ---------------------------------------------------------------------------------

def queue_cause(job: Dict[str, Any], backend: str) -> Optional[Cause]:
    st = status_of(job)
    if st.get("phase") != "Queued":
        return None
    exp = st.get("queueExplanation") or {}
    native = condition(job, "NativeQueued") or {}
    category = exp.get("category") or native.get("reason") or ""
    message = exp.get("message") or native.get("message") or st.get("message")

    if category == "QuotaExhausted" and backend == "native":
        return cause("QuotaExhausted", "The queue's GPU limit is reached", message,
                     "Wait for jobs in this queue to finish, request fewer GPUs, or ask an administrator to raise "
                     "the queue's limit or allow borrowing.")
    if category == "QuotaExhausted":
        borrowers = [b.get("clusterQueue") for b in exp.get("borrowers") or [] if b.get("clusterQueue")]
        nominal, asked = int(num(exp.get("nominal"))), total_gpus(job)
        if borrowers:
            action = (f"Queues borrowing from the cohort: {', '.join(borrowers)}. Wait for their jobs to finish, or "
                      "ask an administrator whether this queue may reclaim the capacity by preemption.")
        elif nominal and not exp.get("cohort") and asked > nominal:
            action = f"The job asks for {asked} GPUs and the queue's quota is {nominal}: request fewer or raise it."
        else:
            action = ("Wait for jobs in this queue to finish, request fewer GPUs, or ask an administrator to raise "
                      "the quota.")
        return cause("QuotaExhausted", "Not enough quota in the queue", message, action)

    known = {
        "InsufficientCapacity": ("Not enough free GPUs for the whole job",
                                 "Wait for running jobs to finish, or request fewer GPUs."),
        "WaitingForQueueOrder": ("Another job is ahead in the queue order",
                                 "Wait for it to start, or ask for a higher priority."),
        "NativeQueueUnknown": ("The queue is not configured",
                               "Use a configured queue name, or ask an administrator to add this one."),
        "NativePolicyUnavailable": ("The queue policy cannot be read",
                                    "Ask an administrator to check ConfigMap "
                                    "gryvia-system/gryvia-native-scheduler."),
        "WaitingForWorkload": ("Kueue has not created the Workload",
                               "Ask an administrator to check that Kueue is installed and running."),
        "AdmissionChecksPending": ("Quota is reserved; admission checks are pending",
                                   "See which check is pending with kubectl describe workload."),
        "Evicted": ("Evicted and requeued",
                    "No action needed: it is queued again. Ask an administrator if it keeps being evicted."),
    }
    if category in known:
        title, action = known[category]
        return cause(category, title, message, action)
    if message:
        return cause("Queued", "Held in the queue", message)
    return None


# -- the answer -------------------------------------------------------------------------------------------------

def reservation_name(job: Dict[str, Any]) -> str:
    md = job.get("metadata") or {}
    return ((md.get("annotations") or {}).get(RESERVATION_KEY)
            or (md.get("labels") or {}).get(RESERVATION_KEY) or "").strip()


def is_waiting(job: Dict[str, Any], pods: List[Any]) -> bool:
    phase = status_of(job).get("phase") or ""
    if phase in WAITING_PHASES or phase == "Rejected":
        return True
    return phase == "Running" and image_pull(pods) is not None


def explain(job: Dict[str, Any], pods: List[Any], nodes: Optional[List[Any]], cluster_pods: Optional[List[Any]],
            reservation: Optional[Dict[str, Any]]) -> Tuple[Cause, List[Cause]]:
    """The main cause of a waiting job, plus other things the cluster shows that are also in its way."""
    backend = backend_of(job, pods)
    if backend == "admission":
        return rejection(job), []

    found: List[Cause] = []
    pull = image_pull(pods)
    if pull:
        found.append(pull)

    node, blocking = None, False
    placed = sum(1 for p in pods if p.spec.node_name)
    if nodes is not None:
        node, blocking = node_cause(job, nodes, cluster_pods, nodes_needed(job) - placed, reservation)
    if node and blocking:
        found.append(node)

    queued = queue_cause(job, backend)
    if queued:
        found.append(queued)

    scheduler = unschedulable_message(job, pods)
    if node and not blocking:
        found.append(node)
    elif scheduler and not node:
        found.append(cause("Unschedulable", "The scheduler cannot place it", scheduler))

    ignored = condition(job, "Reservation")
    if ignored and ignored.get("status") == "False":
        found.append(cause("ReservationIgnored", "The reservation is not applied", ignored.get("message"),
                           "Fix the reservation name or ownership."))

    # A scheduler that reported nothing does not make busy GPUs or an ignored reservation the cause.
    weak = {"ReservationIgnored"} | (set() if scheduler else {"NoFreeGpus"})
    main = next((c for c in found if c["category"] not in weak), None)
    if main is None:
        main = cause("Unknown", "Cause unknown",
                     status_of(job).get("message") or "Nothing in the job, its pods or the nodes shows why.")
    return main, [c for c in found if c is not main]


def jobs_ahead(jobs: List[Dict[str, Any]], job: Dict[str, Any], now: datetime) -> Optional[Dict[str, Any]]:
    """Waiting jobs of the same queue that come first (higher priority, then older)."""
    rows = waiting_order(jobs, now)
    mine = next((r for r in rows if (r["namespace"], r["name"]) == (ns_of(job), name_of(job))), None)
    if mine is None:
        return None

    def line(r: Dict[str, Any]) -> Tuple[str, str]:
        cluster_queue = (r.get("queueExplanation") or {}).get("clusterQueue")
        return ("clusterQueue", cluster_queue) if cluster_queue else ("queue", r["queue"])

    kind, queue = line(mine)
    ahead = [r for r in rows[:mine["position"]] if line(r) == (kind, queue)]
    return {"jobs": len(ahead), "gpus": sum(r["gpus"] for r in ahead), "queue": queue}


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()

    async def _read(what: str, notes: List[str], fn: Any, *args: Any, **kwargs: Any) -> Optional[List[Any]]:
        try:
            res = await run(fn, *args, **kwargs)
        except Exception:  # noqa: BLE001 - a missing input only narrows the answer
            notes.append(f"Could not read {what}; causes that depend on them are not checked.")
            return None
        return list(getattr(res, "items", None) or [])

    async def _reservation(job: Dict[str, Any], notes: List[str]) -> Optional[Dict[str, Any]]:
        name = reservation_name(job)
        if not name:
            return None
        try:
            obj = await get_item(deps, "gryviareservations", name)
        except HTTPException as exc:
            if exc.status_code != 404:
                notes.append(f"Could not read reservation {name}.")
            return None
        return {"name": name, "state": (obj.get("status") or {}).get("state"),
                "startTime": (spec_of(obj).get("schedule") or {}).get("startTime"),
                "applied": (condition(job, "Reservation") or {}).get("status") == "True"}

    @router.get("/api/jobs/{name}/why")
    @deps.limiter.limit("60/minute")
    async def why(request: Request, name: str = Path(min_length=1, max_length=NAME_MAX, pattern=NAME_PATTERN),
                  namespace: Optional[str] = Query(default=None, max_length=NAME_MAX, pattern=NAME_PATTERN),
                  _=Depends(deps.verify_auth)):
        matches = [j for j in await load_jobs(request, deps)
                   if name_of(j) == name and (namespace is None or ns_of(j) == namespace)]
        if not matches:
            raise HTTPException(status_code=404, detail=f"{PLURAL}/{name}: Not Found")
        job = next((j for j in matches if ns_of(j) == deps.job_namespace), matches[0])
        ns, phase = ns_of(job), status_of(job).get("phase") or "Pending"
        notes: List[str] = []
        out: Dict[str, Any] = {"name": name, "namespace": ns, "phase": phase, "requestedGpus": total_gpus(job),
                               "observedAt": datetime.now(timezone.utc).isoformat(), "notes": notes,
                               "waiting": False, "backend": None, "cause": None, "also": [], "queue": None,
                               "jobsAhead": None}
        if phase in ("Succeeded", "Failed", "Cancelled", "Preempted"):
            return out

        pods = await _read("the job's pods", notes, deps.k8s_core.list_namespaced_pod, ns,
                           label_selector=f"{JOB_LABEL}={name}") or []
        out["backend"] = backend_of(job, pods)
        out["waiting"] = is_waiting(job, pods)
        if not out["waiting"]:
            return out

        nodes, cluster_pods = None, None
        if phase != "Rejected" and gpus_per_node(job) > 0:
            nodes = await _read("the nodes", notes, deps.k8s_core.list_node)
            cluster_pods = await _read("the cluster's pods", notes, deps.k8s_core.list_pod_for_all_namespaces)
        out["cause"], out["also"] = explain(job, pods, nodes, cluster_pods, await _reservation(job, notes))
        if phase == "Queued":
            out["queue"] = status_of(job).get("queueExplanation")
        if phase in WAITING_PHASES:
            out["jobsAhead"] = jobs_ahead(await list_items(deps, PLURAL), job, datetime.now(timezone.utc))
        return out

    return router
