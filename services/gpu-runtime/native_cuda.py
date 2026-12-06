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
        self.bind("cuStreamCreate",[C.POINTER(C.c_void_p),C.c_uint])
        self.bind("cuStreamDestroy_v2",[C.c_void_p])
        self.bind("cuStreamSynchronize",[C.c_void_p])
        self.bind("cuEventCreate",[C.POINTER(C.c_void_p),C.c_uint])
        self.bind("cuEventDestroy_v2",[C.c_void_p])
        self.bind("cuEventRecord",[C.c_void_p,C.c_void_p])
        self.bind("cuEventSynchronize",[C.c_void_p])
        self.bind("cuEventElapsedTime",[C.POINTER(C.c_float),C.c_void_p,C.c_void_p])
        self.bind("cuMemHostAlloc",[C.POINTER(C.c_void_p),C.c_size_t,C.c_uint])
        self.bind("cuMemFreeHost",[C.c_void_p])
        self.bind("cuMemcpyHtoDAsync_v2",[C.c_uint64,C.c_void_p,C.c_size_t,C.c_void_p])
        self.bind("cuMemcpyDtoHAsync_v2",[C.c_void_p,C.c_uint64,C.c_size_t,C.c_void_p])
        self.bind("cuEventQuery",[C.c_void_p])
        self.module=None
        self.blas=None
        self.dnn=None
        self.lt=None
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
    def host_alloc(self,size):
        self.current()
        host=C.c_void_p()
        self.call("cuMemHostAlloc",C.byref(host),size,0)
        return host
    def host_free(self,host):
        self.current()
        self.call("cuMemFreeHost",host)
    def host_write(self,host,data):
        C.memmove(host,data,len(data))
    def host_read(self,host,size):
        return C.string_at(host,size)
    def copy_async(self,ptr,host,size,stream,upload):
        self.current()
        if upload:
            self.call("cuMemcpyHtoDAsync_v2",ptr,host,size,stream)
        else:
            self.call("cuMemcpyDtoHAsync_v2",host,ptr,size,stream)
    def event_ready(self,event):
        self.current()
        code=self.lib.cuEventQuery(event)
        if code==600:
            return False
        if code:
            raise RuntimeError(f"cuEventQuery failed: CUDA error {code}")
        return True
    def vector_function(self):
        from kernels import VECTOR_ADD
        self.current()
        if not self.module:
            module=C.c_void_p()
            self.call("cuModuleLoadData",C.byref(module),C.cast(C.create_string_buffer(VECTOR_ADD),C.c_void_p))
            self.module=module
        fn=C.c_void_p()
        self.call("cuModuleGetFunction",C.byref(fn),self.module,b"vector_add")
        return fn
    def enqueue_add(self,fn,a,b,out,n,stream):
        values=[C.c_uint64(a),C.c_uint64(b),C.c_uint64(out),C.c_uint32(n)]
        args=(C.c_void_p*4)(*[C.cast(C.byref(v),C.c_void_p) for v in values])
        self.call("cuLaunchKernel",fn,(n+255)//256,1,1,256,1,1,0,stream,args,None)
    def add(self,a,b,out,n,stream=None):
        self.enqueue_add(self.vector_function(),a,b,out,n,stream)
        if stream is None:
            self.call("cuCtxSynchronize")
        else:
            self.call("cuStreamSynchronize",stream)
    def graph_create(self,calls):
        self.current()
        ptr=C.c_void_p
        # CUDA 11.4+ flags-based instantiation; fail explicitly on older drivers.
        try:
            self.bind("cuStreamBeginCapture_v2",[ptr,C.c_int])
            self.bind("cuStreamEndCapture",[ptr,C.POINTER(ptr)])
            self.bind("cuGraphInstantiateWithFlags",[C.POINTER(ptr),ptr,C.c_uint64])
            self.bind("cuGraphDestroy",[ptr])
            self.bind("cuGraphExecDestroy",[ptr])
            self.bind("cuGraphLaunch",[ptr,ptr])
        except AttributeError as exc:
            raise RuntimeError("CUDA graph APIs unavailable") from exc
        fn=self.vector_function()
        stream=self.stream_create()
        graph=ptr()
        executable=ptr()
        capturing=False
        try:
            self.call("cuStreamBeginCapture_v2",stream,0)
            capturing=True
            for args in calls:
                self.enqueue_add(fn,*args,stream)
            capturing=False
            self.call("cuStreamEndCapture",stream,C.byref(graph))
            self.call("cuGraphInstantiateWithFlags",C.byref(executable),graph,0)
            return executable
        finally:
            if capturing:
                # End invalidated capture before destroying its stream.
                self.lib.cuStreamEndCapture(stream,C.byref(graph))
            if graph:
                self.call("cuGraphDestroy",graph)
            self.stream_destroy(stream)
    def graph_launch(self,executable):
        self.current()
        self.call("cuGraphLaunch",executable,None)
        self.synchronize()
    def graph_destroy(self,executable):
        self.current()
        self.call("cuGraphExecDestroy",executable)
    def matmul(self,a,b,out,m,n,k,stream=None):
        from native_blas import Blas
        self.current()
        if self.blas is None:
            self.blas=Blas()
        self.blas.matmul(a,b,out,m,n,k,stream)
        if stream is None:
            self.synchronize()
        else:
            self.stream_sync(stream)
    def gemm_batched(self,a,b,out,m,n,k,batch,dtype,stream=None):
        from native_blas import Blas
        self.current()
        if self.blas is None:
            self.blas=Blas()
        self.blas.gemm_batched(a,b,out,m,n,k,batch,dtype,stream)
        if stream is None:
            self.synchronize()
        else:
            self.stream_sync(stream)
    def softmax(self,src,out,rows,cols,stream=None):
        from native_dnn import Dnn
        self.current()
        if self.dnn is None:
            self.dnn=Dnn()
        self.dnn.softmax(src,out,rows,cols,stream)
        if stream is None:
            self.synchronize()
        else:
            self.stream_sync(stream)
    def dnn_operation(self,op,args,stream):
        from native_dnn import Dnn
        self.current()
        if self.dnn is None:
            self.dnn=Dnn()
        getattr(self.dnn,op)(*args,stream)
        if stream is None:
            self.synchronize()
        else:
            self.stream_sync(stream)
    def lt_matmul(self,a,b,out,m,n,k,dtype,stream=None,epilogue="default",bias=None):
        from native_lt import Lt
        self.current()
        if self.lt is None:
            self.lt=Lt()
        self.lt.matmul(a,b,out,m,n,k,dtype,stream,epilogue,bias)
        if stream is None:
            self.synchronize()
        else:
            self.stream_sync(stream)
    def stream_create(self):
        self.current()
        stream=C.c_void_p()
        self.call("cuStreamCreate",C.byref(stream),1)
        return stream
    def stream_destroy(self,stream):
        self.current()
        self.call("cuStreamDestroy_v2",stream)
    def stream_sync(self,stream):
        self.current()
        self.call("cuStreamSynchronize",stream)
    def event_create(self):
        self.current()
        event=C.c_void_p()
        self.call("cuEventCreate",C.byref(event),0)
        return event
    def event_destroy(self,event):
        self.current()
        self.call("cuEventDestroy_v2",event)
    def event_record(self,event,stream):
        self.current()
        self.call("cuEventRecord",event,stream)
    def event_sync(self,event):
        self.current()
        self.call("cuEventSynchronize",event)
    def event_elapsed(self,start,end):
        self.current()
        elapsed=C.c_float()
        self.call("cuEventElapsedTime",C.byref(elapsed),start,end)
        return elapsed.value
    def synchronize(self):
        self.current()
        self.call("cuCtxSynchronize")
    def close(self):
        if self.ctx:
            self.current()
            if self.blas is not None:
                self.synchronize()
                self.blas.close()
                self.blas=None
            if self.dnn is not None:
                self.synchronize()
                self.dnn.close()
                self.dnn=None
            if self.lt is not None:
                self.synchronize()
                self.lt.close()
                self.lt=None
            self.call("cuCtxDestroy_v2",self.ctx)
            self.ctx=None

class NativeEngine:
    def __init__(self,driver,budget):
        if type(budget) is not int or not 1<=budget<=2**40:
            raise ValueError("invalid budget")
        self.driver,self.limit=driver,budget
        self.used=0
        self.buffers={}
        self.streams={}
        self.events={}
        self.recorded=set()
        from transfers import Transfers
        self.transfers=Transfers(driver,self.buffers,self.streams)
        from graphs import Graphs
        self.graphs=Graphs(driver,self.buffers)
        self.lock=threading.RLock()
        self.closed=False
    def execute(self,r):
        with self.lock:
            if self.closed: raise RuntimeError("engine closed")
            op=r["op"]
            if op=="status":
                return {"backend":"cuda-driver","used_bytes":self.used,"limit_bytes":self.limit,
                        "pending_transfers":len(self.transfers.pending),"pinned_bytes":self.transfers.used}
            if op in ("upload_async","download_async","transfer_poll","transfer_wait"):
                return self.transfers.execute(r)
            # Conservative fence: while DMA is pending, prohibit operations that
            # could mutate/free its source, destination or stream.
            if self.transfers.pending and op not in ("stream_create","event_create"):
                raise ValueError("collect pending transfers first")
            if op=="graph_create": return self.graphs.create(r["steps"])
            if op=="graph_launch": return self.graphs.launch(r["handle"])
            if op=="graph_destroy": return self.graphs.destroy(r["handle"])
            if op=="stream_create":
                if len(self.streams)>=64: raise ValueError("stream limit")
                handle=uuid.uuid4().hex
                self.streams[handle]=self.driver.stream_create()
                return {"handle":handle}
            if op in ("stream_destroy","stream_sync"):
                handle=r["handle"]
                stream=self.streams[handle]
                self.driver.stream_sync(stream)
                if op=="stream_destroy":
                    self.driver.stream_destroy(stream)
                    del self.streams[handle]
                return {"ok":True}
            if op=="event_create":
                if len(self.events)>=256: raise ValueError("event limit")
                handle=uuid.uuid4().hex
                self.events[handle]=self.driver.event_create()
                return {"handle":handle}
            if op=="event_record":
                handle=r["handle"]
                stream=self.streams[r["stream"]] if "stream" in r else None
                self.driver.event_record(self.events[handle],stream)
                self.recorded.add(handle)
                return {"ok":True}
            if op=="event_sync":
                handle=r["handle"]
                if handle not in self.recorded: raise ValueError("event not recorded")
                self.driver.event_sync(self.events[handle])
                return {"ok":True}
            if op=="event_destroy":
                handle=r["handle"]
                self.driver.event_destroy(self.events[handle])
                del self.events[handle]
                self.recorded.discard(handle)
                return {"ok":True}
            if op=="event_elapsed":
                start,end=r["start"],r["end"]
                if start not in self.recorded or end not in self.recorded:
                    raise ValueError("event not recorded")
                self.driver.event_sync(self.events[start])
                self.driver.event_sync(self.events[end])
                return {"milliseconds":self.driver.event_elapsed(self.events[start],self.events[end])}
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
            if op=="convolution":
                from native_dnn_plan import convolution_plan
                src,sn=self.buffers[r["src"]]
                weights,wn=self.buffers[r["weights"]]
                out,on=self.buffers[r["out"]]
                if out in (src,weights):
                    raise ValueError("separate convolution output required")
                shape,filters=r["shape"],r["filters"]
                stride,padding,dilation=r.get("stride",[1,1]),r.get("padding",[0,0]),r.get("dilation",[1,1])
                groups=r.get("groups",1)
                output=convolution_plan(shape,filters,stride,padding,dilation,groups,sn,wn,on)
                stream=self.streams[r["stream"]] if "stream" in r else None
                self.driver.dnn_operation("convolution",(src,weights,out,shape,filters,output,stride,padding,dilation,groups),stream)
                return {"shape":output,"dtype":"fp32"}
            if op in ("activation","pooling"):
                src,sn=self.buffers[r["src"]]
                out,on=self.buffers[r["out"]]
                if src==out:
                    raise ValueError("separate output required")
                mode=r["mode"]
                if op=="activation":
                    count=r["count"]
                    if type(count) is not int or not 1<=count<=16777216 or mode not in ("relu","sigmoid","tanh") or min(sn,on)<count*4:
                        raise ValueError("invalid activation")
                    args=(src,out,count,mode)
                    shape=[count]
                else:
                    from native_dnn_plan import pooling_plan
                    shape,window,stride,result=pooling_plan(r["shape"],r["window"],r["stride"],mode,sn,on)
                    args=(src,out,shape,window,stride,result,mode)
                    shape=result
                stream=self.streams[r["stream"]] if "stream" in r else None
                self.driver.dnn_operation(op,args,stream)
                return {"shape":shape,"dtype":"fp32"}
            if op=="softmax":
                rows,cols=r["rows"],r["cols"]
                if any(type(x) is not int or not 1<=x<=65536 for x in (rows,cols)) or rows*cols>16777216:
                    raise ValueError("invalid softmax dimensions")
                src,sn=self.buffers[r["src"]]
                out,on=self.buffers[r["out"]]
                if src==out or min(sn,on)<rows*cols*4:
                    raise ValueError("invalid softmax buffers")
                stream=self.streams[r["stream"]] if "stream" in r else None
                self.driver.softmax(src,out,rows,cols,stream)
                return {"shape":[rows,cols],"dtype":"fp32"}
            if op=="gemm_batched":
                m,n,k,batch=(r[x] for x in ("m","n","k","batch"))
                dtype=r["dtype"]
                if not isinstance(dtype,str) or dtype not in ("fp32","fp16","bf16","int8"):
                    raise ValueError("unsupported input dtype")
                if any(type(x) is not int or not 1<=x<=4096 for x in (m,n,k)) or type(batch) is not int or not 1<=batch<=128 or m*n*k*batch>134217728:
                    raise ValueError("batched operation too large")
                a,an=self.buffers[r["a"]]
                b,bn=self.buffers[r["b"]]
                out,on=self.buffers[r["out"]]
                if dtype=="int8" and (n%4 or k%4):
                    raise ValueError("INT8 requires n and k divisible by four")
                width={"fp32":4,"fp16":2,"bf16":2,"int8":1}[dtype]
                if out in (a,b) or an<batch*m*k*width or bn<batch*k*n*width or on<batch*m*n*4:
                    raise ValueError("invalid batch buffers")
                stream=self.streams[r["stream"]] if "stream" in r else None
                self.driver.gemm_batched(a,b,out,m,n,k,batch,dtype,stream)
                return {"shape":[batch,m,n],"dtype":"int32" if dtype=="int8" else "fp32"}
            if op=="lt_matmul":
                m,n,k=(r[x] for x in ("m","n","k"))
                dtype=r.get("dtype","fp32")
                if dtype not in ("fp32","fp16","bf16") or any(type(x) is not int or not 1<=x<=4096 for x in (m,n,k)) or m*n*k>134217728:
                    raise ValueError("invalid Lt matrix operation")
                a,an=self.buffers[r["a"]]
                b,bn=self.buffers[r["b"]]
                out,on=self.buffers[r["out"]]
                width=4 if dtype=="fp32" else 2
                if out in (a,b) or an<m*k*width or bn<k*n*width or on<m*n*4:
                    raise ValueError("invalid Lt matrix buffers")
                stream=self.streams[r["stream"]] if "stream" in r else None
                epilogue=r.get("epilogue","default")
                if epilogue not in ("default","relu","gelu","bias","relu_bias","gelu_bias"):
                    raise ValueError("invalid Lt epilogue")
                needs_bias=epilogue in ("bias","relu_bias","gelu_bias")
                if needs_bias!=("bias" in r):
                    raise ValueError("invalid Lt bias argument")
                bias=None
                if needs_bias:
                    bias,bias_size=self.buffers[r["bias"]]
                    if bias==out or bias_size<n*4:
                        raise ValueError("invalid Lt bias buffer")
                if epilogue=="default":
                    self.driver.lt_matmul(a,b,out,m,n,k,dtype,stream)
                else:
                    self.driver.lt_matmul(a,b,out,m,n,k,dtype,stream,epilogue,bias)
                return {"shape":[m,n],"dtype":"fp32"}
            if op=="matmul":
                m,n,k=(r[x] for x in ("m","n","k"))
                if any(type(x) is not int or not 1<=x<=4096 for x in (m,n,k)) or m*n*k>134217728:
                    raise ValueError("matrix operation too large")
                a,an=self.buffers[r["a"]]
                b,bn=self.buffers[r["b"]]
                out,on=self.buffers[r["out"]]
                if out in (a,b) or an<m*k*4 or bn<k*n*4 or on<m*n*4:
                    raise ValueError("invalid matrix buffers")
                stream=self.streams[r["stream"]] if "stream" in r else None
                self.driver.matmul(a,b,out,m,n,k,stream)
                return {"shape":[m,n]}
            if op=="vector_add":
                n=r["count"]
                if type(n) is not int or not 1<=n<=16777216:
                    raise ValueError("invalid vector length")
                a,an=self.buffers[r["a"]]
                b,bn=self.buffers[r["b"]]
                out,on=self.buffers[r["out"]]
                if min(an,bn,on)<n*4:
                    raise ValueError("buffer too small")
                if "stream" in r:
                    self.driver.add(a,b,out,n,self.streams[r["stream"]])
                else:
                    self.driver.add(a,b,out,n)
                return {"count":n}
            if op not in ("free","write","read"): raise ValueError("unsupported operation")
            ptr,n=self.buffers[r["handle"]]
            if op=="free":
                if self.graphs.references(r["handle"]): raise ValueError("buffer retained by graph")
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
                self.transfers.close()
                self.graphs.close()
                self.driver.close()
                self.closed=True
                self.buffers.clear()
                self.streams.clear()
                self.events.clear()
                self.recorded.clear()
                self.used=0
