import unittest
from deployment import render
from lease import Lease

class DeploymentTest(unittest.TestCase):
    def args(self):
        return dict(namespace="tenant-a",lease="worker-a",image="repo/runtime@sha256:"+"a"*64,secret="runtime-secret",resource="nvidia.com/mig-1g.10gb",budget=4096,ttl=60)
    def test_restricted_job(self):
        job=render(**self.args())
        spec=job["spec"]["template"]["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertEqual(job["spec"]["activeDeadlineSeconds"],60)
        self.assertEqual(spec["containers"][0]["resources"]["limits"]["nvidia.com/mig-1g.10gb"],"1")
        self.assertTrue(spec["containers"][0]["securityContext"]["readOnlyRootFilesystem"])
    def test_validation(self):
        for key,value in (("image","repo:latest"),("namespace","../other"),("ttl",0),("resource","cpu"),("budget",True),("resource","gpu.intel.com/i915")):
            args=self.args()
            args[key]=value
            with self.assertRaises(ValueError):
                render(**args)

class LeaseTest(unittest.TestCase):
    def test_expiry(self):
        class Engine:
            def execute(self,req): return req
        now=[100]
        lease=Lease(Engine(),10,lambda:now[0])
        self.assertEqual(lease.execute({"op":"status"}),{"op":"status"})
        now[0]=110
        with self.assertRaises(RuntimeError): lease.execute({})
        now[0]=100
        with self.assertRaises(RuntimeError): lease.execute({})
    def test_expires_during_execution(self):
        now=[0]
        class Engine:
            def execute(self,req):
                now[0]=10
                return req
        lease=Lease(Engine(),5,lambda:now[0])
        with self.assertRaises(RuntimeError): lease.execute({})
