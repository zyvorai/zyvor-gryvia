"""Bounded tensor execution inside one dedicated GPU worker process."""
import math
import threading
import uuid

class Engine:
    def __init__(self, torch, device, limit_bytes):
        if type(limit_bytes) is not int or limit_bytes < 4:
            raise ValueError("invalid budget")
        if device != "cpu" and not device.startswith("cuda:") and device != "mps":
            raise ValueError("unsupported device")
        self.torch, self.device, self.limit = torch, device, limit_bytes
        self.buffers = {}
        self.used = 0
        self.lock = threading.RLock()

    def size(self, shape):
        if not isinstance(shape,list) or not 1 <= len(shape) <= 2 or any(type(x) is not int or x <= 0 for x in shape):
            raise ValueError("invalid shape")
        size = math.prod(shape)*4
        if size > self.limit or self.used + size > self.limit:
            raise ValueError("buffer budget exceeded")
        return size

    def save(self, tensor, size):
        key = uuid.uuid4().hex
        self.buffers[key] = (tensor,size)
        self.used += size
        return {"handle":key,"bytes":size}

    def execute(self, req):
        with self.lock:
            with self.torch.no_grad():
                return self._execute(req)

    def _execute(self, req):
        op = req["op"]
        if op == "status":
            return {"device":self.device,"used_bytes":self.used,"limit_bytes":self.limit}
        if op == "allocate":
            shape = req["shape"]
            size = self.size(shape)
            tensor = self.torch.zeros(shape,dtype=self.torch.float32,device=self.device)
            return self.save(tensor,size)
        if op == "upload":
            shape = req["shape"]
            size = self.size(shape)
            values = req["values"]
            if not isinstance(values,list) or len(values)!=size//4 or any(type(x) not in (float,int) or not math.isfinite(x) or abs(x)>3.4e38 for x in values):
                raise ValueError("invalid tensor values")
            tensor = self.torch.tensor(values,dtype=self.torch.float32,device=self.device).reshape(shape)
            return self.save(tensor,size)
        if op == "free":
            _,size = self.buffers.pop(req["handle"])
            self.used -= size
            return {"freed":True}
        if op == "download":
            tensor,_ = self.buffers[req["handle"]]
            if tensor.numel()>65536:
                raise ValueError("download limit exceeded")
            values = tensor.detach().cpu().flatten().tolist()
            if not all(math.isfinite(x) for x in values):
                raise ValueError("nonfinite result")
            return {"shape":list(tensor.shape),"values":values}
        if op in ("add","matmul"):
            a,_ = self.buffers[req["a"]]
            b,_ = self.buffers[req["b"]]
            if op=="add":
                if a.shape!=b.shape: raise ValueError("shape mismatch")
                size=self.size(list(a.shape))
                return self.save(a+b,size)
            if a.ndim!=2 or b.ndim!=2 or a.shape[1]!=b.shape[0]:
                raise ValueError("shape mismatch")
            if a.shape[0]*a.shape[1]*b.shape[1]>100_000_000:
                raise ValueError("operation too large")
            size=self.size([a.shape[0],b.shape[1]])
            return self.save(a@b,size)
        raise ValueError("unsupported operation")
