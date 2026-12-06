import json
import unittest
from reconcile import reconcile

class ReconcileTests(unittest.TestCase):
    def test_order_and_scope(self):
        calls=[]
        reconcile(dict(name="demo",namespace="ai",model="org/model",image="engine@sha256:"+"a"*64),lambda args,**kw:calls.append((args,kw)))
        self.assertEqual([json.loads(k["input"])["kind"] for _,k in calls],["NetworkPolicy","Deployment","Service"])
        for args,kw in calls:
            self.assertEqual(args[:3],["kubectl","--namespace","ai"])
            self.assertTrue(kw["check"])
            self.assertNotIn("--force-conflicts",args)
    def test_stop_on_failure(self):
        calls=[]
        def fail(args,**kw):
            calls.append(args)
            raise RuntimeError("apply failed")
        with self.assertRaises(RuntimeError):
            reconcile(dict(name="demo",namespace="ai",model="org/model",image="engine@sha256:"+"a"*64),fail)
        self.assertEqual(len(calls),1)
