"""Symmetric groupwise INT4 quantization reference implementation."""
import math
import struct

def quantize(values,group=64):
    if type(group) is not int or not 2<=group<=1024 or group%2 or not 1<=len(values)<=1048576:raise ValueError("invalid dimensions")
    scales=[]; packed=bytearray()
    for start in range(0,len(values),group):
        block=values[start:start+group]
        if any(not math.isfinite(x) or abs(x)>1e30 for x in block):raise ValueError("invalid value")
        scale=max(abs(x) for x in block)/7 or 1.0
        scales.append(scale)
        q=[max(-7,min(7,round(x/scale))) & 15 for x in block]
        if len(q)%2:q.append(0)
        packed.extend(q[i]|q[i+1]<<4 for i in range(0,len(q),2))
    return struct.pack(">II",len(values),group)+struct.pack(">"+"f"*len(scales),*scales)+packed

def dequantize(payload):
    if not isinstance(payload,bytes) or len(payload)<12:raise ValueError("invalid payload")
    n,g=struct.unpack(">II",payload[:8])
    if not 1<=n<=1048576 or not 2<=g<=1024 or g%2:raise ValueError("invalid dimensions")
    groups=(n+g-1)//g
    offset=8+4*groups
    if len(payload)!=offset+(n+1)//2:raise ValueError("invalid length")
    scales=struct.unpack(">"+"f"*groups,payload[8:offset])
    if any(not math.isfinite(s) or s<=0 for s in scales):raise ValueError("invalid scale")
    out=[]
    for i in range(n):
        q=(payload[offset+i//2]>>(4*(i%2)))&15
        if q==8:raise ValueError("invalid quantized value")
        out.append((q-16 if q>=8 else q)*scales[i//g])
    return out
