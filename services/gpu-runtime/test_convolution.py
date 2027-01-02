import unittest
from native_dnn_plan import convolution_plan
from native_cuda import NativeEngine
from test_dnn_ops import Driver

class ConvolutionTest(unittest.TestCase):
    def test_grouped_dilated(self):
        self.assertEqual(convolution_plan([2,4,7,7],[8,2,3,3],[2,2],[1,1],[2,2],2,4096,4096,4096),[2,8,3,3])
    def test_invalid(self):
        args=([1,2,4,4],[4,1,3,3],[1,1],[0,0],[1,1],2,128,144,64)
        # groups, dilation, padding, then each of the three buffer capacities too small
        for index,value in ((5,3),(4,[8,8]),(3,[-1,0]),(6,1),(7,1),(8,1)):
            bad=list(args)
            bad[index]=value
            with self.assertRaises(ValueError): convolution_plan(*bad)
    def test_dispatch(self):
        e=NativeEngine(Driver(),256)
        a,b,c=[e.execute({"op":"allocate","bytes":64})["handle"] for _ in range(3)]
        req=dict(op="convolution",src=a,weights=b,out=c,shape=[1,1,4,4],filters=[1,1,2,2])
        self.assertEqual(e.execute(req),{"shape":[1,1,3,3],"dtype":"fp32"})
        self.assertEqual(e.driver.invocation[0],"convolution")
        with self.assertRaises(ValueError): e.execute(dict(req,out=a))
