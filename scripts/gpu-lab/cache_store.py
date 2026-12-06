"""Thread-safe in-memory cache backend; not a network server."""
from collections import OrderedDict
from threading import RLock
import hashlib

class CacheStore:
    def __init__(self, capacity, tenant_capacity):
        if type(capacity) is not int or type(tenant_capacity) is not int or not 0<tenant_capacity<=capacity:
            raise ValueError("invalid capacity")
        self.capacity=capacity
        self.tenant_capacity=tenant_capacity
        self.entries=OrderedDict()
        self.total=0
        self.usage={}
        self.lock=RLock()

    def _remove(self,key):
        data=self.entries.pop(key)
        self.total-=len(data)
        tenant=key[0]
        self.usage[tenant]-=len(data)
        if not self.usage[tenant]:del self.usage[tenant]

    def put(self,tenant,data):
        if not isinstance(tenant,str) or not tenant or len(tenant)>256 or not isinstance(data,bytes) or not 0<len(data)<=self.tenant_capacity:
            raise ValueError("invalid cache entry")
        digest=hashlib.sha256(data).hexdigest()
        key=(tenant,digest)
        with self.lock:
            if key in self.entries:
                self.entries.move_to_end(key)
                return digest
            while self.usage.get(tenant,0)+len(data)>self.tenant_capacity:
                self._remove(next(k for k in self.entries if k[0]==tenant))
            while self.total+len(data)>self.capacity:
                self._remove(next(iter(self.entries)))
            self.entries[key]=data
            self.total+=len(data)
            self.usage[tenant]=self.usage.get(tenant,0)+len(data)
        return digest

    def get(self,tenant,digest):
        with self.lock:
            key=(tenant,digest)
            if key not in self.entries:return None
            self.entries.move_to_end(key)
            return self.entries[key]
