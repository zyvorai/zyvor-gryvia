"""Optional UCX-Py GPU buffer transport on an established endpoint."""
def validate(array):
    import cupy
    if not isinstance(array,cupy.ndarray) or not array.flags.c_contiguous or not 0<array.nbytes<=268435456:
        raise ValueError("invalid GPU buffer")
async def send(endpoint,array):
    import cupy
    validate(array)
    cupy.cuda.get_current_stream().synchronize()
    await endpoint.send(array)
async def receive(endpoint,array):
    validate(array)
    await endpoint.recv(array)
    return array
