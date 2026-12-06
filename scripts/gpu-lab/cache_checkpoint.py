"""Atomic local checkpoint files with digest verification and size bounds."""
import hashlib
import os
import tempfile
from pathlib import Path
import re
class Checkpoints:
    def __init__(self,root,max_bytes=64*1024*1024):
        if type(max_bytes) is not int or max_bytes<1:raise ValueError("invalid size")
        self.root=Path(root);self.root.mkdir(mode=0o700,parents=True,exist_ok=True);self.max_bytes=max_bytes
    def save(self,data):
        if not isinstance(data,bytes) or len(data)>self.max_bytes:raise ValueError("invalid checkpoint")
        digest=hashlib.sha256(data).hexdigest()
        fd,path=tempfile.mkstemp(dir=self.root)
        try:
            with os.fdopen(fd,"wb") as f:
                f.write(data);f.flush();os.fsync(f.fileno())
            os.replace(path,self.root/digest)
            dfd=os.open(self.root,os.O_RDONLY)
            try:os.fsync(dfd)
            finally:os.close(dfd)
        finally:
            if os.path.exists(path):os.unlink(path)
        return digest
    def load(self,digest):
        if not isinstance(digest,str) or not re.fullmatch("[0-9a-f]{64}",digest):raise ValueError("invalid digest")
        fd=os.open(self.root/digest,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,"rb") as f:data=f.read(self.max_bytes+1)
        if len(data)>self.max_bytes or hashlib.sha256(data).hexdigest()!=digest:raise ValueError("invalid checkpoint")
        return data
