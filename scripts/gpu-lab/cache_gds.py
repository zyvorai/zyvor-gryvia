"""Optional KvikIO GPU file I/O; direct path depends on runtime configuration."""
import os
def transfer(path,array,*,write=False,offset=0):
    import cupy
    import kvikio
    if not isinstance(array,cupy.ndarray) or not array.flags.c_contiguous or not 0<array.nbytes<=268435456:raise ValueError("invalid GPU buffer")
    if type(offset) is not int or offset<0 or offset%4096 or array.nbytes%4096:raise ValueError("unaligned I/O")
    if write and offset:raise ValueError("writes require offset zero")
    cupy.cuda.get_current_stream().synchronize()
    with kvikio.CuFile(os.fspath(path),"w" if write else "r") as f:
        count=(f.pwrite(array,file_offset=offset) if write else f.pread(array,file_offset=offset)).get()
    if count!=array.nbytes:raise IOError("short GPU I/O")
    return count
