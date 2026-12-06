"""Cooperative deadline wrapper; blocking reads still need socket timeouts."""
import time
def bounded(source,seconds,max_chunks=100000,clock=time.monotonic):
    if seconds<=0 or max_chunks<1:raise ValueError("invalid limits")
    end=clock()+seconds
    try:
        for i,event in enumerate(source):
            if clock()>=end or i>=max_chunks:raise TimeoutError("stream budget exhausted")
            yield event
    finally:
        close=getattr(source,"close",None)
        if close:close()
