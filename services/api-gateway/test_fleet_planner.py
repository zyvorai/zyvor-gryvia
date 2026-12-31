# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0
import json
import unittest
from datetime import datetime, timedelta, timezone

import fleet_planner as p


class FleetTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 31, tzinfo=timezone.utc)
        self.obs = dict(resource=p.RESOURCE, observedAt=self.now.isoformat(), devices=4,
                        minFreeMiB=10000, maxTemperatureC=60, maxPowerW=200,
                        totalPowerW=500, degradedDevices=0, failedDevices=0)

    def node(self, name="a", **kwargs):
        return dict(metadata=dict(name=name, annotations={p.OBSERVATION: json.dumps(self.obs)}),
                    spec=kwargs, status=dict(allocatable={p.RESOURCE: "4"},
                                             conditions=[dict(type="Ready", status="True")]))

    def pod(self, uid, status="Running", **kwargs):
        def container(n):
            return dict(resources=dict(requests={p.RESOURCE: str(n)}))
        return dict(metadata=dict(uid=uid), status=dict(phase=status),
                    spec=dict(nodeName="a", containers=[container(1)],
                              initContainers=[dict(container(1), restartPolicy="Always"), container(2)],
                              **kwargs))

    def test_live_accounting_includes_init_sidecars_and_pending(self):
        got = p.live_fleet([self.node()], [self.pod("a", "Pending"), self.pod("b", "Succeeded")], self.now)
        self.assertEqual(got["boundRequests"], 3)
        self.assertEqual(got["readyUncordonedUnrequested"], 1)
        self.assertEqual(got["observedNodes"], 1)
        self.assertEqual(got["nodes"][0]["health"], "normal-thermal")

    def test_cordon_and_stale_dont_claim_schedulable_capacity(self):
        self.obs["observedAt"] = (self.now-timedelta(seconds=121)).isoformat()
        got = p.live_fleet([self.node(unschedulable=True)], [], self.now)
        self.assertEqual(got["readyUncordonedUnrequested"], 0)
        self.assertEqual(got["nodes"][0]["health"], "unknown")

    def test_mig_and_missing_field_observation_unknown(self):
        node = self.node()
        node["status"]["allocatable"]["nvidia.com/mig-1g.10gb"] = "1"
        self.assertIsNone(p.live_fleet([node], [], self.now)["nodes"][0]["observation"])
        del self.obs["totalPowerW"]
        self.assertIsNone(p.live_fleet([self.node()], [], self.now)["nodes"][0]["observation"])

    def test_live_overcommit_and_duplicate_pod(self):
        got = p.live_fleet([self.node()], [self.pod("a"), self.pod("b")], self.now)
        self.assertEqual(got["nodes"][0]["overrequested"], 2)
        self.assertEqual(got["nodes"][0]["unrequested"], 0)
        with self.assertRaises(ValueError):
            p.live_fleet([self.node()], [self.pod("a"), self.pod("a")], self.now)

    def test_limits_overhead_and_nonrestartable_init(self):
        pod = dict(spec=dict(containers=[dict(resources=dict(limits={p.RESOURCE: "2"}))],
                             initContainers=[dict(resources=dict(requests={p.RESOURCE: "5"}))],
                             overhead={p.RESOURCE: "1"}))
        self.assertEqual(p.pod_gpu_request(pod), 6)

    def test_risk_evidence_and_counter_reset(self):
        samples = [dict(timestamp=i*60, temperature_c=60+i*5,
                        ecc_uncorrected_total=0, xid_events_total=0) for i in range(3)]
        got = p.risk(samples)
        self.assertEqual(got["state"], "watch")
        self.assertEqual(got["secondsToThermalThreshold"], 180)
        self.assertIsNone(got["failureProbability"])
        samples[-1]["ecc_uncorrected_total"] = 1
        self.assertEqual(p.risk(samples)["state"], "critical-evidence")
        samples[0]["ecc_uncorrected_total"] = 2
        with self.assertRaises(ValueError):
            p.risk(samples)

    def test_no_risk_in_flat_trend_and_gap_rejected(self):
        samples = [dict(timestamp=i*60, temperature_c=50,
                        ecc_uncorrected_total=0, xid_events_total=0) for i in range(3)]
        self.assertEqual(p.risk(samples)["state"], "no-evidence-in-window")
        samples[-1]["timestamp"] = 500
        with self.assertRaises(ValueError):
            p.risk(samples)

    def test_forecast_includes_queued_and_reserve(self):
        samples = [dict(timestamp=i*60, allocated=2+i, queued=i) for i in range(3)]
        got = p.forecast(samples, capacity=8, horizon_seconds=120, reserve=1)
        self.assertEqual(got["projectedDemand"], 10)
        self.assertEqual(got["targetCapacity"], 11)
        self.assertEqual(got["additionalCapacity"], 3)

    def test_forecast_does_not_recommend_shrink_from_short_decline(self):
        samples = [dict(timestamp=i*60, allocated=6-i, queued=0) for i in range(3)]
        self.assertEqual(p.forecast(samples, 8)["projectedDemand"], 6)


class RebalanceTests(unittest.TestCase):
    def node(self, name, used, state="healthy", **kwargs):
        n = dict(id=name, pool="h100", capacity=4, used=used, state=state, power_w=300,
                 power_limit_w=700, drain_allowed=True, destination_allowed=True, inventory_complete=True)
        return dict(n, **kwargs)

    def workload(self, uid, node, gpus=1, allowed=None, **kwargs):
        return dict(dict(uid=uid, node=node, gpus=gpus, estimated_incremental_w=100,
                         allowed_nodes=allowed or ["target"], disruption_allowed=True,
                         checkpoint=dict(verified=True, workload_uid=uid, sha256="a"*64, created_at=950)),
                    **kwargs)

    def test_evacuate_risk_and_fence_receiving_nodes(self):
        nodes = [self.node("risk", 1, "at-risk"), self.node("target", 1)]
        jobs = [self.workload("w", "risk"), self.workload("t", "target", allowed=["risk"])]
        got = p.rebalance(nodes, jobs, 1000)
        self.assertEqual(len(got["plans"]), 1)
        self.assertEqual(got["plans"][0]["purpose"], "risk-evacuation")
        self.assertEqual(got["plans"][0]["moves"][0]["destination"], "target")
        self.assertEqual(got["destinationHeadroom"]["target"], 2)

    def test_all_or_nothing_when_power_or_capacity_insufficient(self):
        nodes = [self.node("risk", 2, "at-risk"), self.node("target", 2, power_limit_w=450, drain_allowed=False)]
        jobs = [self.workload("a", "risk"), self.workload("b", "risk")]
        got = p.rebalance(nodes, jobs, 1000)
        self.assertEqual(got["plans"], [])
        self.assertEqual(got["destinationHeadroom"]["target"], 2)
        self.assertEqual(got["blocked"][0]["reason"], "no complete compatible destination plan")

    def test_stale_or_wrong_checkpoint_blocks(self):
        nodes = [self.node("risk", 1, "at-risk"), self.node("target", 0, drain_allowed=False)]
        for checkpoint in (dict(verified=True, workload_uid="other", sha256="a"*64, created_at=950),
                           dict(verified=True, workload_uid="w", sha256="a"*64, created_at=0),
                           dict(verified=False, workload_uid="w", sha256="a"*64, created_at=950)):
            self.assertFalse(p.rebalance(nodes, [self.workload("w", "risk", checkpoint=checkpoint)],
                                         1000, checkpoint_max_age=100)["plans"])

    def test_no_inventory_or_incompatible_pool(self):
        nodes = [self.node("risk", 2, "at-risk"), self.node("target", 0, pool="a100", drain_allowed=False)]
        self.assertFalse(p.rebalance(nodes, [self.workload("w", "risk")], 1000)["plans"])
        self.assertFalse(p.rebalance(nodes, [self.workload("w", "risk", gpus=2)], 1000)["plans"])

    def test_consolidation_savings_only_conditional(self):
        nodes = [self.node("source", 1), self.node("target", 0, drain_allowed=False)]
        got = p.rebalance(nodes, [self.workload("w", "source")], 1000, reserve_per_node=1)
        self.assertEqual(got["plans"][0]["estimatedGpuDrawDeltaIfSourcePoweredOffW"], -200)
        self.assertEqual(got["mode"], "dry-run")


if __name__ == "__main__":
    unittest.main()
