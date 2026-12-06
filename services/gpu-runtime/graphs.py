"""Capture trusted vector kernels only; retain referenced GPU buffers."""
import uuid

class Graphs:
    def __init__(self,driver,buffers):
        self.driver=driver
        self.buffers=buffers
        self.items={}
    def create(self,steps):
        if not isinstance(steps,list) or not 1<=len(steps)<=32 or len(self.items)>=32:
            raise ValueError("graph limit")
        refs=set()
        calls=[]
        total=0
        for step in steps:
            if not isinstance(step,dict) or step.get("op")!="vector_add":
                raise ValueError("unsupported graph operation")
            n=step["count"]
            if type(n) is not int or not 1<=n<=16777216:
                raise ValueError("invalid count")
            total+=n
            if total>16777216:
                raise ValueError("graph work limit")
            handles=[step[x] for x in ("a","b","out")]
            records=[self.buffers[h] for h in handles]
            if any(size<n*4 for _,size in records):
                raise ValueError("buffer too small")
            refs.update(handles)
            calls.append((*[ptr for ptr,_ in records],n))
        native=self.driver.graph_create(calls)
        handle=uuid.uuid4().hex
        self.items[handle]=(native,refs)
        return {"handle":handle,"steps":len(calls)}
    def launch(self,handle):
        self.driver.graph_launch(self.items[handle][0])
        return {"completed":True}
    def destroy(self,handle):
        self.driver.graph_destroy(self.items[handle][0])
        del self.items[handle]
        return {"destroyed":True}
    def references(self,handle):
        return any(handle in refs for _,refs in self.items.values())
    def close(self):
        for handle in list(self.items):
            self.destroy(handle)
