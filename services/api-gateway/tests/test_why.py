# Copyright 2027 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Why a job is waiting: one cause per situation, and "Unknown" when nothing shows it."""
from kubernetes import client

from conftest import FakeCore

from routers.why import explain, jobs_ahead
from test_queue import NOW, job


def node(name="n1", gpus=8, gpu_type="A100", ready=True, taints=None, labels=None, cordoned=False):
    return client.V1Node(
        metadata=client.V1ObjectMeta(name=name, labels={"gryvia.io/gpu": gpu_type, **(labels or {})}),
        spec=client.V1NodeSpec(taints=taints, unschedulable=cordoned),
        status=client.V1NodeStatus(allocatable={"nvidia.com/gpu": str(gpus)}, conditions=[
            client.V1NodeCondition(type="Ready", status="True" if ready else "False")]))


def pod(name="p", node_name=None, gpus=0, waiting=None, unschedulable=None, job_name="train"):
    statuses = None
    if waiting:
        statuses = [client.V1ContainerStatus(
            name="trainer", image="x", image_id="", ready=False, restart_count=0,
            state=client.V1ContainerState(waiting=client.V1ContainerStateWaiting(reason=waiting, message="denied")))]
    conditions = None
    if unschedulable:
        conditions = [client.V1PodCondition(type="PodScheduled", status="False", reason="Unschedulable",
                                            message=unschedulable)]
    return client.V1Pod(
        metadata=client.V1ObjectMeta(name=name, namespace="tenant-alpha", labels={"gryvia.io/job": job_name}),
        spec=client.V1PodSpec(node_name=node_name, containers=[client.V1Container(
            name="trainer", resources=client.V1ResourceRequirements(limits={"nvidia.com/gpu": str(gpus)}))]),
        status=client.V1PodStatus(phase="Pending", container_statuses=statuses, conditions=conditions))


def waiting_job(phase="Pending", gpus=4, gpu_type="A100", conditions=None, explanation=None, **kw):
    j = job("train", phase=phase, gpus=gpus, **kw)
    j["spec"]["gpuType"] = gpu_type
    if conditions:
        j["status"]["conditions"] = [{"type": t, "status": s, "reason": r, "message": m} for t, s, r, m in conditions]
    if explanation:
        j["status"]["queueExplanation"] = explanation
    return j


FAILED = [("Scheduled", "False", "SchedulingFailed", "no nodes meet the job requirements")]


def why(j, pods=(), nodes=(), cluster=(), reservation=None):
    return explain(j, list(pods), list(nodes), list(cluster), reservation)


def test_missing_gpu_type_wins_over_quota():
    j = waiting_job("Queued", gpu_type="H100", explanation={"category": "QuotaExhausted", "message": "insufficient"},
                    conditions=[("KueueAdmitted", "False", "Pending", "")])
    main, also = why(j, nodes=[node()])
    assert main["category"] == "NoGpuType" and "A100" in main["detail"]
    assert [c["category"] for c in also] == ["QuotaExhausted"]


def test_busy_gpus_are_the_cause_only_when_a_scheduler_failed():
    other = pod("other", node_name="n1", gpus=6, job_name="other")
    main, _ = why(waiting_job(conditions=FAILED), nodes=[node()], cluster=[other])
    assert main["category"] == "NoFreeGpus" and main["action"]

    main, also = why(waiting_job("Scheduling"), nodes=[node()], cluster=[other])
    assert main["category"] == "Unknown" and main["action"] is None
    assert [c["category"] for c in also] == ["NoFreeGpus"]


def test_unknown_is_said_and_scheduler_message_is_kept():
    main, _ = why(waiting_job(conditions=FAILED), nodes=[node()])
    assert main["category"] == "Unschedulable" and main["action"] is None
    main, _ = why(waiting_job("Scheduling"), pods=[pod(unschedulable="unbound PersistentVolumeClaims")],
                  nodes=[node()])
    assert main["detail"] == "unbound PersistentVolumeClaims"
    main, also = why(waiting_job("Scheduling"), nodes=[node()])
    assert main["category"] == "Unknown" and also == []


def test_node_causes():
    assert why(waiting_job(gpus=16), nodes=[node()])[0]["category"] == "NodeTooSmall"
    assert why(waiting_job(), nodes=[node(ready=False)])[0]["category"] == "NodesUnavailable"
    assert why(waiting_job(), nodes=[node(cordoned=True)])[0]["category"] == "NodesUnavailable"
    assert why(waiting_job(), nodes=[node(gpus=0)])[0]["category"] == "NoGpuNodes"
    reserved = [client.V1Taint(key="gryvia.io/reserved", value="team", effect="NoSchedule")]
    main, _ = why(waiting_job(), nodes=[node(taints=reserved, labels={"gryvia.io/reserved-for": "r1"})])
    assert main["category"] == "ReservedNodes" and "r1" in main["detail"]
    j = waiting_job()
    j["spec"]["nodeSelector"] = {"zone": "b"}
    assert why(j, nodes=[node()])[0]["category"] == "NoMatchingNode"


def test_reservation_not_active_and_ignored():
    applied = waiting_job(conditions=[("Reservation", "True", "Reserved", "")])
    res = {"name": "r1", "state": "scheduled", "startTime": "2027-01-01T00:00:00Z", "applied": True}
    main, _ = why(applied, nodes=[node()], reservation=res)
    assert main["category"] == "ReservationNotActive" and "2027-01-01" in main["detail"]

    ignored = waiting_job(conditions=[("Reservation", "False", "NotFound", "reservation \"x\" does not exist")])
    main, also = why(ignored, nodes=[node()])
    assert main["category"] == "Unknown" and also[0]["category"] == "ReservationIgnored"


def test_image_pull_and_rejection():
    main, _ = why(waiting_job("Scheduling"), pods=[pod(node_name="n1", gpus=4, waiting="ImagePullBackOff")],
                  nodes=[node()])
    assert main["category"] == "ImagePull" and "denied" in main["detail"]

    for reason, category in (("BudgetExceeded", "Budget"), ("QuotaExceeded", "Quota"), ("Odd", "Rejected")):
        main, _ = why(waiting_job("Rejected", conditions=[("Rejected", "True", reason, "over the limit")]))
        assert main["category"] == category and main["detail"] == "over the limit"


def test_queue_causes():
    kueue = [("KueueAdmitted", "False", "Pending", "")]
    borrowed = waiting_job("Queued", conditions=kueue, explanation={
        "category": "QuotaExhausted", "cohort": "c", "borrowers": [{"clusterQueue": "gryvia-b", "borrowed": 2}]})
    assert "gryvia-b" in why(borrowed, nodes=[node()])[0]["action"]

    small = waiting_job("Queued", gpus=8, conditions=kueue,
                        explanation={"category": "QuotaExhausted", "nominal": 2})
    assert "quota is 2" in why(small, nodes=[node()])[0]["action"]

    native = waiting_job("Queued", conditions=[("NativeQueued", "True", "WaitingForQueueOrder", "waiting behind x")])
    assert why(native, nodes=[node()])[0]["category"] == "WaitingForQueueOrder"


def test_jobs_ahead_counts_the_same_queue():
    q = {"clusterQueue": "gryvia-a", "category": "QuotaExhausted"}
    jobs = [waiting_job("Queued", created=5, explanation=q)]
    for name, gpus, explanation in (("first", 2, q), ("elsewhere", 4, {"clusterQueue": "gryvia-b"})):
        other = job(name, created=30, gpus=gpus)
        other["status"]["queueExplanation"] = explanation
        jobs.append(other)
    assert jobs_ahead(jobs, jobs[0], NOW) == {"jobs": 1, "gpus": 2, "queue": "gryvia-a"}


def test_endpoint(make_client, fake_k8s, monkeypatch):
    fake_k8s.add("gryviaaijobs", waiting_job("Queued", conditions=[("KueueAdmitted", "False", "Pending", "")],
                                             explanation={"category": "QuotaExhausted", "nominal": 8, "inUse": 8}),
                 "tenant-alpha")
    fake_k8s.add("gryviaaijobs", job("done", phase="Succeeded"), "tenant-alpha")
    monkeypatch.setattr(FakeCore, "list_node", lambda self: client.V1NodeList(items=[node()]))
    monkeypatch.setattr(FakeCore, "list_pod_for_all_namespaces",
                        lambda self: client.V1PodList(items=[]), raising=False)
    api = make_client("why")
    body = api.get("/api/jobs/train/why").json()
    assert body["backend"] == "kueue" and body["waiting"] is True
    assert body["cause"]["category"] == "QuotaExhausted" and body["queue"]["inUse"] == 8
    assert body["jobsAhead"]["jobs"] == 0
    assert api.get("/api/jobs/done/why").json()["waiting"] is False
    assert api.get("/api/jobs/nope/why").status_code == 404
    assert api.get("/api/jobs/train/why?namespace=other").status_code == 404
    other = make_client("why", role="tenant", tenants=["beta"])
    assert other.get("/api/jobs/train/why").status_code == 404
