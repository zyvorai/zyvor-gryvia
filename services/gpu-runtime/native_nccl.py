"""Operator-launched NCCL rank, isolated from the public tensor RPC."""
import ctypes as C
import base64

class UniqueId(C.Structure):
    _fields_=[("internal",C.c_char*128)]

class Nccl:
    def __init__(self):
        self.lib=C.CDLL("libnccl.so.2")
        p=C.c_void_p
        i=C.c_int
        self.bind("ncclGetUniqueId",[C.POINTER(UniqueId)])
        self.bind("ncclCommInitRank",[C.POINTER(p),i,UniqueId,i])
        self.bind("ncclCommDestroy",[p])
        self.bind("ncclCommAbort",[p])
        self.bind("ncclAllReduce",[p,p,C.c_size_t,i,i,p,p])
        self.bind("ncclBroadcast",[p,p,C.c_size_t,i,i,p,p])
        self.bind("ncclAllGather",[p,p,C.c_size_t,i,p,p])
        self.bind("ncclReduceScatter",[p,p,C.c_size_t,i,i,p,p])
        self.comm=p()
    def bind(self,name,args):
        f=getattr(self.lib,name)
        f.argtypes=args
        f.restype=C.c_int
    def call(self,name,*args):
        status=getattr(self.lib,name)(*args)
        if status: raise RuntimeError(f"{name}: NCCL status {status}")
    def unique_id(self):
        uid=UniqueId()
        self.call("ncclGetUniqueId",C.byref(uid))
        return base64.b64encode(C.string_at(C.byref(uid),128)).decode("ascii")
    def init(self,encoded,world,rank):
        if self.comm: raise RuntimeError("communicator already initialized")
        if type(world) is not int or not 2<=world<=64 or type(rank) is not int or not 0<=rank<world:
            raise ValueError("invalid rank or world")
        raw=base64.b64decode(encoded,validate=True)
        if len(raw)!=128: raise ValueError("invalid NCCL identifier")
        uid=UniqueId.from_buffer_copy(raw)
        self.call("ncclCommInitRank",C.byref(self.comm),world,uid,rank)
    def collective(self,op,src,dst,count,stream,root=0):
        if not self.comm: raise RuntimeError("communicator not initialized")
        if op=="all_reduce":
            self.call("ncclAllReduce",C.c_void_p(src),C.c_void_p(dst),count,7,0,self.comm,stream)
        elif op=="broadcast":
            self.call("ncclBroadcast",C.c_void_p(src),C.c_void_p(dst),count,7,root,self.comm,stream)
        elif op=="all_gather":
            self.call("ncclAllGather",C.c_void_p(src),C.c_void_p(dst),count,7,self.comm,stream)
        elif op=="reduce_scatter":
            self.call("ncclReduceScatter",C.c_void_p(src),C.c_void_p(dst),count,7,0,self.comm,stream)
        else:
            raise ValueError("unsupported collective")
    def close(self,abort=False):
        if self.comm:
            self.call("ncclCommAbort" if abort else "ncclCommDestroy",self.comm)
            self.comm=C.c_void_p()

def plan(op,count,world,root=0):
    if type(world) is not int or not 2<=world<=64:
        raise ValueError("invalid world")
    if type(count) is not int or not 1<=count<=1048576:
        raise ValueError("invalid collective count")
    if op not in ("all_reduce","broadcast","all_gather","reduce_scatter"):
        raise ValueError("unsupported collective")
    if type(root) is not int or not 0<=root<world:
        raise ValueError("invalid root")
    send=count*(world if op=="reduce_scatter" else 1)
    recv=count*(world if op=="all_gather" else 1)
    if max(send,recv)*4>64*1024*1024:
        raise ValueError("collective memory limit")
    return send,recv
