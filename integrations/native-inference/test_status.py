import unittest
from status import rollout

class RolloutTests(unittest.TestCase):
    def test_lifecycle(self):
        d={"metadata":{"generation":2},"spec":{"replicas":1},"status":{"observedGeneration":1}}
        self.assertEqual(rollout(d)["phase"],"Pending")
        d["status"]["observedGeneration"]=2
        self.assertEqual(rollout(d)["phase"],"Progressing")
        d["status"].update(readyReplicas=1,updatedReplicas=1,availableReplicas=1,replicas=1)
        self.assertEqual(rollout(d)["phase"],"Ready")
        d["status"]["conditions"]=[{"type":"Progressing","status":"False","reason":"ProgressDeadlineExceeded"}]
        self.assertEqual(rollout(d)["phase"],"Degraded")
    def test_stopped(self):
        self.assertEqual(rollout({"metadata":{"generation":1},"spec":{"replicas":0},"status":{"observedGeneration":1}})["phase"],"Stopped")
