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

    def gemm_batched(self,a,b,out,m,n,k,batch,dtype,stream=None):
        if not self.handle:
            raise RuntimeError("cuBLAS closed")
        # CUDA_R_32F=0, CUDA_R_16F=2, CUDA_R_16BF=14;
        # CUBLAS_COMPUTE_32F=68, CUBLAS_GEMM_DEFAULT=-1.
        kind={"fp32":0,"fp16":2,"bf16":14,"int8":3}[dtype]
        integer=dtype=="int8"
        output_kind=10 if integer else 0  # CUDA_R_32I
        compute_kind=72 if integer else 68  # CUBLAS_COMPUTE_32I
        ptr=C.c_void_p
        i=C.c_int
        stride=C.c_longlong
        try:
            self.bind("cublasGemmStridedBatchedEx",
                      [ptr,i,i,i,i,i,ptr,ptr,i,i,stride,
                       ptr,i,i,stride,ptr,ptr,i,i,stride,i,i,i])
        except AttributeError as exc:
            raise RuntimeError("cuBLAS batched GEMM unavailable") from exc
        self.call("cublasSetStream_v2",self.handle,stream)
        alpha,beta=C.c_float(1),C.c_float(0)
        if integer:
            alpha,beta=C.c_int32(1),C.c_int32(0)
        # Contiguous row-major inputs; strides are elements.
        self.call("cublasGemmStridedBatchedEx",self.handle,0,0,n,m,k,
                  C.byref(alpha),ptr(b),kind,n,k*n,
                  ptr(a),kind,k,m*k,C.byref(beta),
                  ptr(out),output_kind,n,m*n,batch,compute_kind,-1)

    def close(self):
        if self.handle:
            self.call("cublasDestroy_v2",self.handle)
            self.handle=None
