"""Optional cuBLAS FP32 GEMM, using the caller's current CUDA context."""
import ctypes as C

class Blas:
    def __init__(self):
        for soname in ("libcublas.so.13","libcublas.so.12","libcublas.so.11","libcublas.so"):
            try:
                self.lib=C.CDLL(soname)
                break
            except OSError:
                continue
        else:
            raise RuntimeError("cuBLAS library not available")
        ptr=C.c_void_p
        i=C.c_int
        f=C.POINTER(C.c_float)
        self.bind("cublasCreate_v2",[C.POINTER(ptr)])
        self.bind("cublasDestroy_v2",[ptr])
        self.bind("cublasSetStream_v2",[ptr,ptr])
        self.bind("cublasSgemm_v2",[ptr,i,i,i,i,i,f,ptr,i,ptr,i,f,ptr,i])
        self.handle=ptr()
        self.call("cublasCreate_v2",C.byref(self.handle))

    def bind(self,name,args):
        fn=getattr(self.lib,name)
        fn.argtypes=args
        fn.restype=C.c_int

    def call(self,name,*args):
        status=getattr(self.lib,name)(*args)
        if status:
            raise RuntimeError(f"{name} failed: cuBLAS status {status}")

    def matmul(self,a,b,out,m,n,k,stream=None):
        if not self.handle:
            raise RuntimeError("cuBLAS closed")
        self.call("cublasSetStream_v2",self.handle,stream)
        alpha,beta=C.c_float(1),C.c_float(0)
        # Row-major C=A*B is column-major C^T=B^T*A^T.
        self.call("cublasSgemm_v2",self.handle,0,0,n,m,k,
                  C.byref(alpha),C.c_void_p(b),n,C.c_void_p(a),k,
                  C.byref(beta),C.c_void_p(out),n)

    def close(self):
        if self.handle:
            self.call("cublasDestroy_v2",self.handle)
            self.handle=None
