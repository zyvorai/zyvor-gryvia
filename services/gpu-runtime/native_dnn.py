"""Optional cuDNN FP32 channel softmax on contiguous row-major matrices."""
import ctypes as C

class Dnn:
    def __init__(self):
        for name in ("libcudnn.so.9","libcudnn.so.8","libcudnn.so"):
            try:
                self.lib=C.CDLL(name)
                break
            except OSError:
                continue
        else:
            raise RuntimeError("cuDNN unavailable")
        p=C.c_void_p
        i=C.c_int
        try:
            self.bind("cudnnCreate",[C.POINTER(p)])
            self.bind("cudnnDestroy",[p])
            self.bind("cudnnSetStream",[p,p])
            self.bind("cudnnCreateTensorDescriptor",[C.POINTER(p)])
            self.bind("cudnnSetTensor4dDescriptor",[p,i,i,i,i,i,i])
            self.bind("cudnnDestroyTensorDescriptor",[p])
            self.bind("cudnnSoftmaxForward",[p,i,i,p,p,p,p,p,p])
        except AttributeError as exc:
            raise RuntimeError("required cuDNN API unavailable") from exc
        self.handle=p()
        self.call("cudnnCreate",C.byref(self.handle))
    def bind(self,name,args):
        f=getattr(self.lib,name)
        f.argtypes=args
        f.restype=C.c_int
    def call(self,name,*args):
        status=getattr(self.lib,name)(*args)
        if status: raise RuntimeError(f"{name}: cuDNN status {status}")
    def softmax(self,src,dst,rows,cols,stream=None):
        if not self.handle: raise RuntimeError("cuDNN closed")
        p=C.c_void_p
        self.call("cudnnSetStream",self.handle,stream)
        desc=p()
        self.call("cudnnCreateTensorDescriptor",C.byref(desc))
        try:
            # NCHW, float32, N=rows C=cols H=W=1.
            self.call("cudnnSetTensor4dDescriptor",desc,0,0,rows,cols,1,1)
            alpha,beta=C.c_float(1),C.c_float(0)
            # ACCURATE=1, MODE_CHANNEL=1.
            self.call("cudnnSoftmaxForward",self.handle,1,1,C.byref(alpha),desc,p(src),C.byref(beta),desc,p(dst))
        finally:
            self.call("cudnnDestroyTensorDescriptor",desc)
    def close(self):
        if self.handle:
            self.call("cudnnDestroy",self.handle)
            self.handle=None
