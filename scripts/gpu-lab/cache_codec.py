"""Optional bounded compression for cache clients."""
import zlib
import hashlib

def encode(data):
    if not isinstance(data,bytes) or not 0<len(data)<=64*1024*1024:raise ValueError("invalid payload")
    compressed=zlib.compress(data,level=3)
    return (b"Z"+compressed) if len(compressed)<len(data) else (b"R"+data)

def decode(payload,digest,limit=64*1024*1024):
    if not isinstance(payload,bytes) or not payload or not 1<=limit<=64*1024*1024 or len(payload)>limit+1:raise ValueError("invalid envelope")
    if payload[:1]==b"R":data=payload[1:]
    elif payload[:1]==b"Z":
        d=zlib.decompressobj()
        try:data=d.decompress(payload[1:],limit+1)
        except zlib.error as e:raise ValueError("invalid compressed payload") from e
        if not d.eof or d.unused_data or d.unconsumed_tail:raise ValueError("invalid compressed stream")
    else:raise ValueError("unknown codec")
    if len(data)>limit or hashlib.sha256(data).hexdigest()!=digest:raise ValueError("integrity or size failure")
    return data
