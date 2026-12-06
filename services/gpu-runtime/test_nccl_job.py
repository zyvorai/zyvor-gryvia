import unittest
from nccl_job import render
from nccl_rank import handler
from http.server import HTTPServer
from urllib.request import Request,urlopen
from urllib.error import HTTPError
import threading
import json

class JobTest(unittest.TestCase):
    def args(self):
        return dict(namespace="tenant-a",name="nccl-demo",image="registry/runtime@sha256:"+"a"*64,secret="nccl-secret",world=2,deadline=120)
    def test_indexed(self):
        service,policy,job=render(**self.args())["items"]
        self.assertEqual(service["spec"]["clusterIP"],"None")
        self.assertEqual(policy["spec"]["ingress"][0]["from"][0]["podSelector"]["matchLabels"],service["spec"]["selector"])
        self.assertEqual(job["spec"]["completionMode"],"Indexed")
        self.assertEqual(job["spec"]["parallelism"],2)
        spec=job["spec"]["template"]["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertEqual(spec["containers"][0]["resources"]["limits"]["nvidia.com/gpu"],"1")
        self.assertEqual(spec["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"][0]["topologyKey"],"kubernetes.io/hostname")
    def test_invalid(self):
        for key,value in (("world",1),("world",True),("image","foo:latest"),("deadline",1),("count",20000),("name","bad/name")):
            args=self.args()
            args[key]=value
            with self.assertRaises(ValueError): render(**args)
    def test_authentication(self):
        token="secret"*8
        server=HTTPServer(("127.0.0.1",0),handler("test-id",token))
        t=threading.Thread(target=server.serve_forever,daemon=True)
        t.start()
        try:
            url=f"http://127.0.0.1:{server.server_port}/v1/id"
            with self.assertRaises(HTTPError) as e: urlopen(url,timeout=2)
            self.assertEqual(e.exception.code,403)
            with urlopen(Request(url,headers={"Authorization":"Bearer "+token}),timeout=2) as r:
                self.assertEqual(json.load(r),{"uid":"test-id"})
        finally:
            server.shutdown()
            server.server_close()
            t.join()
