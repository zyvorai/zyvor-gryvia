"""Bounded tensor wire format with explicit little-endian dtype and shape."""
import json
import math
import struct

WIDTH={"float16":2,"bfloat16":2,"float32":4,"int8":1,"uint8":1,"float8_e4m3fn":1,"float8_e5m2":1,"float8_e4m3fnuz":1,"float8_e5m2fnuz":1}
LIMIT=64*1024*1024
def validate(dtype,shape):
    if dtype not in WIDTH or not isinstance(shape,(list,tuple)) or not 1<=len(shape)<=8 or any(type(n) is not int or not 1<=n<=LIMIT for n in shape):
        raise ValueError("invalid tensor metadata")
    size=math.prod(shape)*WIDTH[dtype]
    if size>LIMIT:raise ValueError("tensor too large")
    return size

def pack(dtype,shape,data):
    if not isinstance(data,bytes) or len(data)!=validate(dtype,shape):raise ValueError("invalid tensor bytes")
    header=json.dumps({"dtype":dtype,"shape":list(shape),"version":1},separators=(",",":")).encode()
    result=struct.pack(">I",len(header))+header+data
    if len(result)>LIMIT:raise ValueError("envelope too large")
    return result

def unpack(payload):
    if not isinstance(payload,bytes) or not 4<len(payload)<=LIMIT:raise ValueError("invalid envelope")
    n=struct.unpack(">I",payload[:4])[0]
    if not 1<=n<=4096 or 4+n>=len(payload):raise ValueError("invalid header")
    try:meta=json.loads(payload[4:4+n])
    except (UnicodeError,ValueError,RecursionError) as e:raise ValueError("invalid metadata") from e
    if not isinstance(meta,dict) or set(meta)!={"dtype","shape","version"} or meta["version"]!=1 or not isinstance(meta["dtype"],str):raise ValueError("invalid schema")
    data=payload[4+n:]
    if len(data)!=validate(meta["dtype"],meta["shape"]):raise ValueError("size mismatch")
    return meta,data
