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

def convolution_plan(shape,filters,stride,padding,dilation,groups,src_bytes,filter_bytes,dst_bytes):
    shape=dims(shape,4)
    filters=dims(filters,4)
    stride=dims(stride,2)
    dilation=dims(dilation,2)
    if not isinstance(padding,list) or len(padding)!=2 or any(type(x) is not int or not 0<=x<=4096 for x in padding):
        raise ValueError("invalid padding")
    n,c,h,w=shape
    k,fc,kh,kw=filters
    if type(groups) is not int or not 1<=groups<=1024 or c%groups or k%groups or fc!=c//groups:
        raise ValueError("invalid convolution groups")
    eh=(kh-1)*dilation[0]+1
    ew=(kw-1)*dilation[1]+1
    if eh>h+2*padding[0] or ew>w+2*padding[1]:
        raise ValueError("filter exceeds padded input")
    output=[n,k,(h+2*padding[0]-eh)//stride[0]+1,(w+2*padding[1]-ew)//stride[1]+1]
    sizes=[math.prod(x) for x in (shape,filters,output)]
    if max(sizes)>16777216 or sizes[2]*fc*kh*kw>134217728:
        raise ValueError("convolution workload too large")
    if any(cap<size*4 for cap,size in zip((src_bytes,filter_bytes,dst_bytes),sizes)):
        raise ValueError("convolution buffer too small")
    return output
