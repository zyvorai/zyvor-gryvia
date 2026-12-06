"""Sequential replica fallback; credentials and origins must be administrator configured."""
import hashlib
import math
import time
import urllib.parse
from cache_transfer import fetch

def retrieve(digest, peers, *, budget=15, max_bytes=64*1024*1024, reader=fetch, clock=time.monotonic):
    if not isinstance(digest,str) or len(digest)!=64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("invalid digest")
    if not 1<=len(peers)<=16 or not math.isfinite(budget) or not 0<budget<=120 or not 0<max_bytes<=64*1024*1024:
        raise ValueError("invalid limits")
    validated=[]
    seen=set()
    for origin,token in peers:
        u=urllib.parse.urlsplit(origin)
        if u.scheme!="https" or not u.hostname or u.username or u.password or u.path not in ("","/") or u.query or u.fragment:
            raise ValueError("invalid origin")
        key=(u.hostname.lower(),u.port or 443)
        if key in seen or not isinstance(token,str) or len(token)<32:
            raise ValueError("invalid peer")
        seen.add(key)
        validated.append(("https://"+u.netloc,token))
    deadline=clock()+budget
    for origin,token in validated:
        remaining=deadline-clock()
        if remaining<=0:break
        try:
            data=reader(origin+"/cache/"+digest,trusted_origin=origin,token=token,digest=digest,max_bytes=max_bytes,timeout=min(remaining,5))
            if clock()>deadline:break
            if isinstance(data,bytes) and 0<len(data)<=max_bytes and hashlib.sha256(data).hexdigest()==digest:
                return data
        except (OSError,ValueError):
            continue
    return None
