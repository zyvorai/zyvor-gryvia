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
    def activation(self,src,dst,count,mode,stream=None):
        p=C.c_void_p
        i=C.c_int
        self.bind("cudnnCreateActivationDescriptor",[C.POINTER(p)])
        self.bind("cudnnSetActivationDescriptor",[p,i,i,C.c_double])
        self.bind("cudnnDestroyActivationDescriptor",[p])
        self.bind("cudnnActivationForward",[p,p,p,p,p,p,p,p])
        self.call("cudnnSetStream",self.handle,stream)
        tensor,activation=p(),p()
        self.call("cudnnCreateTensorDescriptor",C.byref(tensor))
        try:
            self.call("cudnnSetTensor4dDescriptor",tensor,0,0,1,count,1,1)
            self.call("cudnnCreateActivationDescriptor",C.byref(activation))
            try:
                self.call("cudnnSetActivationDescriptor",activation,{"sigmoid":0,"relu":1,"tanh":2}[mode],1,0.0)
                alpha,beta=C.c_float(1),C.c_float(0)
                self.call("cudnnActivationForward",self.handle,activation,C.byref(alpha),tensor,p(src),C.byref(beta),tensor,p(dst))
            finally:
                self.call("cudnnDestroyActivationDescriptor",activation)
        finally:
            self.call("cudnnDestroyTensorDescriptor",tensor)

    def pooling(self,src,dst,shape,window,stride,output,mode,stream=None):
        p=C.c_void_p
        i=C.c_int
        self.bind("cudnnCreatePoolingDescriptor",[C.POINTER(p)])
        self.bind("cudnnSetPooling2dDescriptor",[p,i,i,i,i,i,i,i,i])
        self.bind("cudnnDestroyPoolingDescriptor",[p])
        self.bind("cudnnPoolingForward",[p,p,p,p,p,p,p,p])
        self.call("cudnnSetStream",self.handle,stream)
        x,y,pool=p(),p(),p()
        self.call("cudnnCreateTensorDescriptor",C.byref(x))
        try:
            self.call("cudnnCreateTensorDescriptor",C.byref(y))
            try:
                self.call("cudnnCreatePoolingDescriptor",C.byref(pool))
                try:
                    self.call("cudnnSetTensor4dDescriptor",x,0,0,*shape)
                    self.call("cudnnSetTensor4dDescriptor",y,0,0,*output)
                    self.call("cudnnSetPooling2dDescriptor",pool,{"max":0,"average":2}[mode],1,*window,0,0,*stride)
                    alpha,beta=C.c_float(1),C.c_float(0)
                    self.call("cudnnPoolingForward",self.handle,pool,C.byref(alpha),x,p(src),C.byref(beta),y,p(dst))
                finally:
                    self.call("cudnnDestroyPoolingDescriptor",pool)
            finally:
                self.call("cudnnDestroyTensorDescriptor",y)
        finally:
            self.call("cudnnDestroyTensorDescriptor",x)

    def convolution(self,src,weights,dst,shape,filters,output,stride,padding,dilation,groups,stream=None):
        p,i=C.c_void_p,C.c_int
        for name,args in (
            ("cudnnCreateFilterDescriptor",[C.POINTER(p)]),
            ("cudnnSetFilter4dDescriptor",[p,i,i,i,i,i,i]),
            ("cudnnDestroyFilterDescriptor",[p]),
            ("cudnnCreateConvolutionDescriptor",[C.POINTER(p)]),
            ("cudnnSetConvolution2dDescriptor",[p,i,i,i,i,i,i,i,i]),
            ("cudnnSetConvolutionGroupCount",[p,i]),
            ("cudnnDestroyConvolutionDescriptor",[p]),
            ("cudnnGetConvolutionForwardWorkspaceSize",[p,p,p,p,p,i,C.POINTER(C.c_size_t)]),
            ("cudnnConvolutionForward",[p,p,p,p,p,p,p,i,p,C.c_size_t,p,p,p]),
        ):
            self.bind(name,args)
        self.call("cudnnSetStream",self.handle,stream)
        descriptors=[]
        def create(kind):
            desc=p()
            self.call("cudnnCreate"+kind+"Descriptor",C.byref(desc))
            descriptors.append((kind,desc))
            return desc
        try:
            x=create("Tensor")
            y=create("Tensor")
            f=create("Filter")
            conv=create("Convolution")
            self.call("cudnnSetTensor4dDescriptor",x,0,0,*shape)
            self.call("cudnnSetTensor4dDescriptor",y,0,0,*output)
            self.call("cudnnSetFilter4dDescriptor",f,0,0,*filters)
            # Cross-correlation, FP32 compute, implicit GEMM algorithm.
            self.call("cudnnSetConvolution2dDescriptor",conv,*padding,*stride,*dilation,1,0)
            self.call("cudnnSetConvolutionGroupCount",conv,groups)
            workspace=C.c_size_t()
            self.call("cudnnGetConvolutionForwardWorkspaceSize",self.handle,x,f,conv,y,0,C.byref(workspace))
            if workspace.value:
                raise RuntimeError("zero-workspace convolution unavailable")
            alpha,beta=C.c_float(1),C.c_float(0)
            self.call("cudnnConvolutionForward",self.handle,C.byref(alpha),x,p(src),f,p(weights),conv,0,None,0,C.byref(beta),y,p(dst))
        finally:
            for kind,desc in reversed(descriptors):
                self.call("cudnnDestroy"+kind+"Descriptor",desc)

    def close(self):
        if self.handle:
            self.call("cudnnDestroy",self.handle)
            self.handle=None
