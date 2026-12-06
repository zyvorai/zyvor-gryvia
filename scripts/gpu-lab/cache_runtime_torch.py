"""PyTorch bridge to the runtime-neutral distributed cache."""
from cache_torch import export_tensor,import_tensor
from cache_async import Upload

class TorchRuntimeCache:
    def __init__(self,runtime):
        self.runtime=runtime
    def put(self,identity,tensor):
        dtype,shape,data=export_tensor(tensor)
        return self.runtime.put(identity,dtype,shape,data)
    def get(self,identity,health,now,shape,device="cpu"):
        data=self.runtime.get(identity,health,now,shape)
        if data is None:return None
        return import_tensor(identity["dtype"],shape,data,device)
    def upload(self,identity,health,now,shape,device="cuda"):
        data=self.runtime.get(identity,health,now,shape)
        if data is None:return None
        return Upload(identity["dtype"],shape,data,device)
