"""Validate zero-padding NCHW pooling before invoking the driver."""
import math

def dims(value,length):
    if not isinstance(value,list) or len(value)!=length or any(type(x) is not int or not 1<=x<=65536 for x in value):
        raise ValueError("invalid dimensions")
    return value

def pooling_plan(shape,window,stride,mode,src_bytes,dst_bytes):
    shape=dims(shape,4)
    window=dims(window,2)
    stride=dims(stride,2)
    if mode not in ("max","average"):
        raise ValueError("unsupported pooling mode")
    n,c,h,w=shape
    kh,kw=window
    sh,sw=stride
    if kh>h or kw>w:
        raise ValueError("window exceeds input")
    output=[n,c,(h-kh)//sh+1,(w-kw)//sw+1]
    elements=math.prod(shape)
    result=math.prod(output)
    if elements>16777216 or result*kh*kw>134217728:
        raise ValueError("pooling workload too large")
    if src_bytes<elements*4 or dst_bytes<result*4:
        raise ValueError("pooling buffer too small")
    return shape,window,stride,output
