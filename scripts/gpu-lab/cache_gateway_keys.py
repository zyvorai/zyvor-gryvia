"""Thread-safe hashed API key registry with expiration and revocation."""
import hashlib,hmac,time
from threading import Lock
class Keys:
    def __init__(self,clock=time.time):
        self.clock=clock;self.rows={};self.lock=Lock()
    def add(self,id,token,tenant,models,expires):
        if not isinstance(token,str) or len(token)<32 or expires<=self.clock():raise ValueError("invalid key")
        digest=hashlib.sha256(token.encode()).digest()
        with self.lock:
            if id in self.rows or len(self.rows)>=10000:raise ValueError("duplicate key or capacity")
            self.rows[id]=(digest,tenant,frozenset(models),expires)
    def revoke(self,id):
        with self.lock:return self.rows.pop(id,None) is not None
    def authorize(self,token,model):
        digest=hashlib.sha256(token.encode()).digest()
        with self.lock:
            for expected,tenant,models,expires in self.rows.values():
                if hmac.compare_digest(digest,expected) and expires>self.clock() and model in models:return tenant
        return None
