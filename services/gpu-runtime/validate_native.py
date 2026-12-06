"""Physical CUDA smoke test. No CPU fallback. Run on a dedicated NVIDIA GPU."""
import argparse
import base64
import json
import math
import struct
import time
from native_cuda import Driver, NativeEngine

def validate(ordinal=0, mixed=False, int8=False, dnn=False, lt=False):
    e=NativeEngine(Driver(ordinal), 1024*1024)
    results={}
    def call(op,**kw): return e.execute(dict(kw,op=op))
    def alloc(data):
        h=call("allocate",bytes=len(data))["handle"]
        call("write",handle=h,data=base64.b64encode(data).decode("ascii"))
        return h
    def read(h,n): return base64.b64decode(call("read",handle=h,bytes=n)["data"])
    def check(name,actual,expected):
        if len(actual)!=len(expected) or any(not math.isclose(a,b,rel_tol=1e-5,abs_tol=1e-5) for a,b in zip(actual,expected)):
            raise RuntimeError(name+" correctness failure")
        results[name]="passed"
    try:
        s=call("stream_create")["handle"]
        a=alloc(struct.pack("<4f",1,2,3,4))
        b=alloc(struct.pack("<4f",5,6,7,8))
        c=alloc(bytes(16))
        start=call("event_create")["handle"]
        end=call("event_create")["handle"]
        call("event_record",handle=start,stream=s)
        call("vector_add",a=a,b=b,out=c,count=4,stream=s)
        call("event_record",handle=end,stream=s)
        check("ptx_vector_add",struct.unpack("<4f",read(c,16)),[6,8,10,12])
        elapsed=call("event_elapsed",start=start,end=end)["milliseconds"]
        if not math.isfinite(elapsed) or elapsed<0: raise RuntimeError("invalid event timing")
        results["event_ms"]=elapsed
        g=call("graph_create",steps=[dict(op="vector_add",a=a,b=b,out=c,count=4)])["handle"]
        call("graph_launch",handle=g)
        check("graph_replay",struct.unpack("<4f",read(c,16)),[6,8,10,12])
        call("graph_destroy",handle=g)
        call("matmul",a=a,b=b,out=c,m=2,n=2,k=2,stream=s)
        check("sgemm",struct.unpack("<4f",read(c,16)),[19,22,43,50])
        data=b"gryvia-native-dma"
        h=alloc(bytes(len(data)))
        ticket=call("upload_async",handle=h,stream=s,data=base64.b64encode(data).decode("ascii"))["ticket"]
        call("transfer_wait",ticket=ticket)
        ticket=call("download_async",handle=h,stream=s,bytes=len(data))["ticket"]
        if base64.b64decode(call("transfer_wait",ticket=ticket)["data"])!=data:
            raise RuntimeError("DMA mismatch")
        results["dma"]="passed"
        for dtype in (["fp32","fp16","bf16"] if mixed else ["fp32"]):
            def encode(values):
                if dtype=="fp32": return struct.pack("<"+"f"*len(values),*values)
                if dtype=="fp16": return struct.pack("<"+"e"*len(values),*values)
                return b"".join(struct.pack("<H",struct.unpack("<I",struct.pack("<f",v))[0]>>16) for v in values)
            x=alloc(encode([1,2,3,4]*2))
            y=alloc(encode([5,6,7,8]*2))
            z=alloc(bytes(32))
            call("gemm_batched",a=x,b=y,out=z,m=2,n=2,k=2,batch=2,dtype=dtype,stream=s)
            check(dtype+"_batch",struct.unpack("<8f",read(z,32)),[19,22,43,50]*2)
            if lt:
                call("lt_matmul",a=x,b=y,out=z,m=2,n=2,k=2,dtype=dtype,stream=s)
                check("lt_"+dtype,struct.unpack("<4f",read(z,16)),[19,22,43,50])
        if lt:
            x=alloc(struct.pack("<4f",1,2,3,4))
            y=alloc(struct.pack("<4f",5,6,7,8))
            z=alloc(bytes(16))
            bias=alloc(struct.pack("<2f",-20,1))
            for mode,expected in (("bias",[-1,23,23,51]),("relu_bias",[0,23,23,51])):
                call("lt_matmul",a=x,b=y,out=z,m=2,n=2,k=2,epilogue=mode,bias=bias,stream=s)
                check("lt_"+mode,struct.unpack("<4f",read(z,16)),expected)
        if int8:
            x=alloc(bytes([1]*16)); y=alloc(bytes([2]*16)); z=alloc(bytes(64))
            call("gemm_batched",a=x,b=y,out=z,m=4,n=4,k=4,batch=1,dtype="int8",stream=s)
            check("int8_batch",struct.unpack("<16i",read(z,64)),[8]*16)
        if dnn:
            x=alloc(struct.pack("<4f",0,0,0,0)); z=alloc(bytes(16))
            call("softmax",src=x,out=z,rows=2,cols=2,stream=s)
            check("cudnn_softmax",struct.unpack("<4f",read(z,16)),[0.5]*4)
            x=alloc(struct.pack("<4f",-1,2,-3,4))
            call("activation",src=x,out=z,count=4,mode="relu",stream=s)
            check("cudnn_relu",struct.unpack("<4f",read(z,16)),[0,2,0,4])
            for mode,expected in (("max",4),("average",0.5)):
                call("pooling",src=x,out=z,shape=[1,1,2,2],window=[2,2],stride=[2,2],mode=mode,stream=s)
                check("cudnn_pool_"+mode,struct.unpack("<f",read(z,4)),[expected])
            x=alloc(struct.pack("<9f",*range(1,10)))
            w=alloc(struct.pack("<4f",1,1,1,1))
            call("convolution",src=x,weights=w,out=z,shape=[1,1,3,3],filters=[1,1,2,2],stream=s)
            check("cudnn_convolution",struct.unpack("<4f",read(z,16)),[12,16,24,28])
        for h in list(e.buffers): call("free",handle=h)
        if call("status")["used_bytes"]!=0: raise RuntimeError("allocation accounting mismatch")
        return results
    finally:
        e.close()

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--ordinal",type=int,default=0)
    p.add_argument("--mixed",action="store_true")
    p.add_argument("--int8",action="store_true")
    p.add_argument("--dnn",action="store_true")
    p.add_argument("--lt",action="store_true")
    args=p.parse_args()
    start=time.monotonic()
    result=validate(args.ordinal,args.mixed,args.int8,args.dnn,args.lt)
    print(json.dumps({"schema":"gryvia.native-validation/v1","elapsed_seconds":time.monotonic()-start,"checks":result},allow_nan=False))

if __name__=="__main__": main()
