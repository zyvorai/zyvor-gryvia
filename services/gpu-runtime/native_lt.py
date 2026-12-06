"""Optional cuBLASLt row-major GEMM using transposed column-major views."""
import ctypes as C

class Lt:
    def __init__(self):
        for name in ("libcublasLt.so.13","libcublasLt.so.12","libcublasLt.so.11","libcublasLt.so"):
            try:
                self.lib=C.CDLL(name)
                break
            except OSError:
                continue
        else:
            raise RuntimeError("cuBLASLt unavailable")
        p,i,u=C.c_void_p,C.c_int,C.c_uint64
        for name,args in (
            ("cublasLtCreate",[C.POINTER(p)]),
            ("cublasLtDestroy",[p]),
            ("cublasLtMatmulDescCreate",[C.POINTER(p),i,i]),
            ("cublasLtMatmulDescDestroy",[p]),
            ("cublasLtMatmulDescSetAttribute",[p,i,p,C.c_size_t]),
            ("cublasLtMatrixLayoutCreate",[C.POINTER(p),i,u,u,C.c_int64]),
            ("cublasLtMatrixLayoutDestroy",[p]),
            ("cublasLtMatmul",[p,p,p,p,p,p,p,p,p,p,p,p,p,p,C.c_size_t,p]),
        ):
            f=getattr(self.lib,name)
            f.argtypes=args
            f.restype=i
        self.handle=p()
        self.call("cublasLtCreate",C.byref(self.handle))
    def call(self,name,*args):
        status=getattr(self.lib,name)(*args)
        if status:
            raise RuntimeError(f"{name}: cuBLASLt status {status}")
    def matmul(self,a,b,out,m,n,k,dtype,stream=None,epilogue="default",bias=None):
        if not self.handle: raise RuntimeError("cuBLASLt closed")
        p=C.c_void_p
        kind={"fp32":0,"fp16":2,"bf16":14}[dtype]
        descs=[]
        def create(kindname,*args):
            d=p()
            self.call("cublasLt"+kindname+"Create",C.byref(d),*args)
            descs.append((kindname,d))
            return d
        try:
            op=create("MatmulDesc",68,0)
            modes={"default":1,"relu":2,"bias":4,"relu_bias":6,"gelu":32,"gelu_bias":36}
            if epilogue not in modes or (bias is not None)!=("bias" in epilogue):
                raise ValueError("invalid epilogue or bias")
            if epilogue!="default":
                value=C.c_uint32(modes[epilogue])
                self.call("cublasLtMatmulDescSetAttribute",op,7,C.byref(value),C.sizeof(value))
            if bias is not None:
                value=p(bias)
                self.call("cublasLtMatmulDescSetAttribute",op,8,C.byref(value),C.sizeof(value))
            # Row-major A*B = column-major B^T*A^T.
            bl=create("MatrixLayout",kind,n,k,n)
            al=create("MatrixLayout",kind,k,m,k)
            cl=create("MatrixLayout",0,n,m,n)
            alpha,beta=C.c_float(1),C.c_float(0)
            # Null algorithm requests library selection, with no external workspace.
            self.call("cublasLtMatmul",self.handle,op,C.byref(alpha),
                      p(b),bl,p(a),al,C.byref(beta),p(out),cl,p(out),cl,None,None,0,stream)
        finally:
            for kindname,d in reversed(descs):
                self.call("cublasLt"+kindname+"Destroy",d)
    def close(self):
        if self.handle:
            self.call("cublasLtDestroy",self.handle)
            self.handle=None
