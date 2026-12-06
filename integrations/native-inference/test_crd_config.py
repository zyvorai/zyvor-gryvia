import unittest
from crd_config import config_from_resource,owned
from render import render

class CRDTests(unittest.TestCase):
    def resource(self):
        return {"apiVersion":"inference.gryvia.io/v1alpha1","kind":"InferenceWorkload","metadata":{"name":"demo","namespace":"ai","uid":"uid-1"},"spec":{"model":"org/model","image":"engine@sha256:"+"a"*64}}
    def test_config_owner(self):
        r=self.resource()
        d,_=render(**config_from_resource(r,"ai"))
        self.assertEqual(owned(r,d)["metadata"]["ownerReferences"][0]["uid"],"uid-1")
    def test_namespace(self):
        with self.assertRaises(ValueError):
            config_from_resource(self.resource(),"other")
    def test_deleting(self):
        r=self.resource()
        r["metadata"]["deletionTimestamp"]="now"
        with self.assertRaises(ValueError):
            config_from_resource(r,"ai")
    def test_unknown_fields(self):
        r=self.resource()
        r["spec"]["command"]=["shell"]
        with self.assertRaises(ValueError):
            config_from_resource(r,"ai")
