"""Bounded pinned staging memory and event-backed transfer tickets."""
import base64
import uuid
from dataclasses import dataclass

@dataclass
class Ticket:
    host: object
    event: object
    size: int
    upload: bool
    stream: object

class Transfers:
    def __init__(self,driver,buffers,streams):
        self.driver=driver
        self.buffers=buffers
        self.streams=streams
        self.pending={}
        self.used=0
        self.poisoned=False

    def execute(self,r):
        if self.poisoned:
            raise RuntimeError("transfer engine failed; terminate worker")
        op=r["op"]
        if op in ("transfer_poll","transfer_wait"):
            key=r["ticket"]
            t=self.pending[key]
            if op=="transfer_poll" and not self.driver.event_ready(t.event):
                return {"ready":False}
            self.driver.event_sync(t.event)
            result={"ready":True,"bytes":t.size}
            if not t.upload:
                result["data"]=base64.b64encode(self.driver.host_read(t.host,t.size)).decode("ascii")
            self.release(key,t)
            return result
        if op not in ("upload_async","download_async"):
            raise ValueError("unsupported transfer")
        ptr,capacity=self.buffers[r["handle"]]
        stream=self.streams[r["stream"]]
        offset=r.get("offset",0)
        if type(offset) is not int or not 0<=offset<capacity:
            raise ValueError("invalid offset")
        upload=op=="upload_async"
        data=base64.b64decode(r["data"],validate=True) if upload else None
        size=len(data) if upload else r["bytes"]
        if type(size) is not int or not 1<=size<=min(65536,capacity-offset):
            raise ValueError("invalid transfer size")
        if len(self.pending)>=64 or self.used+size>4194304:
            raise ValueError("pinned staging limit")
        # Avoid cross-stream races: only one outstanding transfer per worker.
        if self.pending:
            raise ValueError("collect pending transfer first")
        event=self.driver.event_create()
        try:
            host=self.driver.host_alloc(size)
        except Exception:
            self.driver.event_destroy(event)
            raise
        key=uuid.uuid4().hex
        t=Ticket(host,event,size,upload,stream)
        self.pending[key]=t
        self.used+=size
        try:
            if upload:
                self.driver.host_write(host,data)
            self.driver.copy_async(ptr+offset,host,size,stream,upload)
            self.driver.event_record(event,stream)
        except Exception:
            # Preserve staging if completion cannot be established.
            self.poisoned=True
            raise
        return {"ticket":key,"bytes":size}

    def release(self,key,t):
        try:
            self.driver.event_destroy(t.event)
            self.driver.host_free(t.host)
        except Exception:
            self.poisoned=True
            raise
        del self.pending[key]
        self.used-=t.size

    def close(self):
        if self.poisoned:
            raise RuntimeError("terminate failed worker process without reuse")
        for key,t in list(self.pending.items()):
            self.driver.event_sync(t.event)
            self.release(key,t)
