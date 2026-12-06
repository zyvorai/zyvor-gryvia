import base64
import ctypes as C
import unittest
from native_nccl import Nccl,UniqueId,plan

class TestNccl(unittest.TestCase):
    def test_plan(self):
        self.assertEqual(plan("all_reduce",5,3),(5,5))
        self.assertEqual(plan("all_gather",5,3),(5,15))
        self.assertEqual(plan("reduce_scatter",5,3),(15,5))
    def test_limits(self):
        for args in (("bad",1,2),("all_reduce",True,2),("all_reduce",1,1),("broadcast",1,2,2),("all_gather",1048576,64)):
            with self.assertRaises(ValueError): plan(*args)
    def test_identifier(self):
        self.assertEqual(C.sizeof(UniqueId),128)
        n=Nccl.__new__(Nccl)
        n.comm=C.c_void_p()
        with self.assertRaises(ValueError): n.init(base64.b64encode(b"bad").decode(),2,0)
    def test_dispatch(self):
        n=Nccl.__new__(Nccl)
        n.comm=C.c_void_p(9)
        calls=[]
        n.call=lambda name,*args:calls.append((name,args))
        for op,name in (("all_reduce","ncclAllReduce"),("broadcast","ncclBroadcast"),("all_gather","ncclAllGather"),("reduce_scatter","ncclReduceScatter")):
            n.collective(op,100,200,4,None)
            self.assertEqual(calls[-1][0],name)
            self.assertEqual(calls[-1][1][2:4],(4,7))
