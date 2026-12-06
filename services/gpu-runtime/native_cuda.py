"""Dedicated-process CUDA Driver API byte buffers. No arbitrary kernel loading."""
import ctypes as C
import base64
import threading
import uuid

class Driver:
    def __init__(self, ordinal=0):
        self.lib=C.CDLL("libcuda.so.1")
        self.bind("cuInit",[C.c_uint])
        self.bind("cuDeviceGet",[C.POINTER(C.c_int),C.c_int])
        self.bind("cuCtxCreate_v2",[C.POINTER(C.c_void_p),C.c_uint,C.c_int])
        self.bind("cuCtxSetCurrent",[C.c_void_p])
        self.bind("cuCtxDestroy_v2",[C.c_void_p])
        self.bind("cuMemAlloc_v2",[C.POINTER(C.c_uint64),C.c_size_t])
        self.bind("cuMemFree_v2",[C.c_uint64])
        self.bind("cuMemcpyHtoD_v2",[C.c_uint64,C.c_void_p,C.c_size_t])
        self.bind("cuMemcpyDtoH_v2",[C.c_void_p,C.c_uint64,C.c_size_t])
        self.bind("cuMemsetD8_v2",[C.c_uint64,C.c_ubyte,C.c_size_t])
        self.bind("cuModuleLoadData",[C.POINTER(C.c_void_p),C.c_void_p])
        self.bind("cuModuleGetFunction",[C.POINTER(C.c_void_p),C.c_void_p,C.c_char_p])
        self.bind("cuLaunchKernel",[C.c_void_p]+[C.c_uint]*7+[C.c_void_p,C.POINTER(C.c_void_p),C.c_void_p])
        self.bind("cuCtxSynchronize",[])
        self.module=None
        self.call("cuInit",0)
        device=C.c_int()
        self.call("cuDeviceGet",C.byref(device),ordinal)
        self.ctx=C.c_void_p()
        self.call("cuCtxCreate_v2",C.byref(self.ctx),0,device)
    def bind(self,name,args):
        fn=getattr(self.lib,name)
        fn.argtypes=args
        fn.restype=C.c_int
    def call(self,name,*args):
        code=getattr(self.lib,name)(*args)
        if code: raise RuntimeError(f"{name} failed: CUDA error {code}")
    def current(self):
        if not self.ctx: raise RuntimeError("driver closed")
        self.call("cuCtxSetCurrent",self.ctx)
    def alloc(self,size):
        self.current()
        ptr=C.c_uint64()
        self.call("cuMemAlloc_v2",C.byref(ptr),size)
        try:
            self.call("cuMemsetD8_v2",ptr,0,size)
        except Exception:
            self.call("cuMemFree_v2",ptr)
            raise
        return ptr.value
    def free(self,ptr):
        self.current()
        self.call("cuMemFree_v2",ptr)
    def write(self,ptr,data):
        self.current()
        buf=C.create_string_buffer(data)
        self.call("cuMemcpyHtoD_v2",ptr,buf,len(data))
    def read(self,ptr,size):
        self.current()
        buf=C.create_string_buffer(size)
        self.call("cuMemcpyDtoH_v2",buf,ptr,size)
        return buf.raw
    def add(self,a,b,out,n):
        from kernels import VECTOR_ADD
        self.current()
        if not self.module:
            module=C.c_void_p()
            self.call("cuModuleLoadData",C.byref(module),C.cast(C.create_string_buffer(VECTOR_ADD),C.c_void_p))
            self.module=module
        fn=C.c_void_p()
        self.call("cuModuleGetFunction",C.byref(fn),self.module,b"vector_add")
        values=[C.c_uint64(a),C.c_uint64(b),C.c_uint64(out),C.c_uint32(n)]
        args=(C.c_void_p*4)(*[C.cast(C.byref(v),C.c_void_p) for v in values])
        self.call("cuLaunchKernel",fn,(n+255)//256,1,1,256,1,1,0,None,args,None)
        self.call("cuCtxSynchronize")
    def synchronize(self):
        self.current()
        self.call("cuCtxSynchronize")
    def close(self):
        if self.ctx:
            self.current()
            self.call("cuCtxDestroy_v2",self.ctx)
            self.ctx=None

class NativeEngine:
    def __init__(self,driver,budget):
        if type(budget) is not int or not 1<=budget<=2**40:
            raise ValueError("invalid budget")
        self.driver,self.limit=driver,budget
        self.used=0
        self.buffers={}
        self.lock=threading.RLock()
        self.closed=False
    def execute(self,r):
        with self.lock:
            if self.closed: raise RuntimeError("engine closed")
            op=r["op"]
            if op=="status": return {"backend":"cuda-driver","used_bytes":self.used,"limit_bytes":self.limit}
            if op=="allocate":
                n=r["bytes"]
                if type(n) is not int or not 1<=n<=self.limit-self.used:
                    raise ValueError("budget exceeded")
                if len(self.buffers)>=4096: raise ValueError("handle limit")
                ptr=self.driver.alloc(n)
                h=uuid.uuid4().hex
                self.buffers[h]=(ptr,n)
                self.used+=n
                return {"handle":h,"bytes":n}
            if op=="synchronize":
                self.driver.synchronize()
                return {"synchronized":True}
            if op=="vector_add":
                n=r["count"]
                if type(n) is not int or not 1<=n<=16777216:
                    raise ValueError("invalid vector length")
                a,an=self.buffers[r["a"]]
                b,bn=self.buffers[r["b"]]
                out,on=self.buffers[r["out"]]
                if min(an,bn,on)<n*4:
                    raise ValueError("buffer too small")
                self.driver.add(a,b,out,n)
                return {"count":n}
            if op not in ("free","write","read"): raise ValueError("unsupported operation")
            ptr,n=self.buffers[r["handle"]]
            if op=="free":
                self.driver.free(ptr)
                del self.buffers[r["handle"]]
                self.used-=n
                return {"freed":True}
            offset=r.get("offset",0)
            if type(offset) is not int or not 0<=offset<n: raise ValueError("invalid offset")
            if op=="write":
                data=base64.b64decode(r["data"],validate=True)
                if not 1<=len(data)<=min(n-offset,65536): raise ValueError("invalid write size")
                self.driver.write(ptr+offset,data)
                return {"written":len(data)}
            size=r["bytes"]
            if type(size) is not int or not 1<=size<=min(n-offset,65536): raise ValueError("invalid read size")
            return {"data":base64.b64encode(self.driver.read(ptr+offset,size)).decode("ascii")}
    def close(self):
        with self.lock:
            if not self.closed:
                self.driver.close()
                self.closed=True
                self.buffers.clear()
                self.used=0
