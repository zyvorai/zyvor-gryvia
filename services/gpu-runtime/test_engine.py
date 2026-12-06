import unittest
import torch
from engine import Engine

class EngineTest(unittest.TestCase):
    def setUp(self):
        self.e=Engine(torch,"cpu",128)
    def call(self,op,**kw):
        return self.e.execute(dict(kw,op=op))
    def upload(self,values,shape):
        return self.call("upload",values=values,shape=shape)["handle"]
    def test_matmul(self):
        a=self.upload([1,2,3,4],[2,2])
        b=self.upload([1,0,0,1],[2,2])
        c=self.call("matmul",a=a,b=b)["handle"]
        self.assertEqual(self.call("download",handle=c)["values"],[1,2,3,4])
    def test_budget_and_free(self):
        a=self.call("allocate",shape=[32])["handle"]
        with self.assertRaises(ValueError): self.call("allocate",shape=[1])
        self.call("free",handle=a)
        self.assertEqual(self.call("status")["used_bytes"],0)
    def test_add(self):
        a=self.upload([1,2],[2])
        c=self.call("add",a=a,b=a)["handle"]
        self.assertEqual(self.call("download",handle=c)["values"],[2,4])
    def test_invalid(self):
        for shape in ([0],[True],[1,1,1]):
            with self.assertRaises(ValueError): self.call("allocate",shape=shape)
        with self.assertRaises(ValueError): self.call("upload",shape=[1],values=[float("inf")])
        with self.assertRaises(ValueError): self.call("shell",command="echo")
    def test_result_budget(self):
        a=self.call("allocate",shape=[16])["handle"]
        b=self.call("allocate",shape=[16])["handle"]
        with self.assertRaises(ValueError): self.call("add",a=a,b=b)
