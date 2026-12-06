"""Replicated checkpoint payloads with local verified recovery."""
import hashlib
class ReplicatedCheckpoint:
    def __init__(self,local,transport,acknowledged):
        self.local=local;self.transport=transport;self.acknowledged=acknowledged
    def save(self,data):
        digest=self.local.save(data)
        result=self.transport.put(data)
        if not self.acknowledged(result):raise IOError("checkpoint replication quorum not met")
        return digest
    def load(self,digest):
        try:return self.local.load(digest)
        except (OSError,ValueError):
            data=self.transport.get(digest)
            if not isinstance(data,bytes) or hashlib.sha256(data).hexdigest()!=digest:raise IOError("checkpoint unavailable")
            self.local.save(data)
            return data
