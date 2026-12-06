"""Bounded streaming artifact digest verification."""
import hashlib,hmac,re
def verify(stream,digest,max_bytes):
    if not re.fullmatch("[a-f0-9]{64}",digest) or type(max_bytes) is not int or max_bytes<0:raise ValueError("invalid manifest")
    h=hashlib.sha256();total=0
    while True:
        chunk=stream.read(min(1048576,max_bytes-total+1))
        if not chunk:break
        total+=len(chunk)
        if total>max_bytes:raise ValueError("artifact too large")
        h.update(chunk)
    return hmac.compare_digest(h.hexdigest(),digest)
