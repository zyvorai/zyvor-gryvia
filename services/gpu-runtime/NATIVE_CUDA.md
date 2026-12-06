# Native CUDA byte-buffer backend

Opt-in NVIDIA Linux driver backend using ctypes and libcuda.so.1. It creates one CUDA context, allocates and zeroes device memory, transfers bounded byte chunks, frees allocations and destroys its context on shutdown. Opaque handles never expose device addresses to callers. The logical budget is not hardware isolation or a bound on driver overhead. Dedicated GPU/MIG worker placement remains required.

Use GRYVIA_RUNTIME_BACKEND=native-cuda and GRYVIA_CUDA_ORDINAL=0 with the existing TLS server and lease configuration. RPC operations: status, allocate(bytes), write(handle,offset,data base64), read(handle,offset,bytes), free(handle). The existing client execute method supports these operations. Tensor operations remain available only in the default PyTorch backend. Fake-driver tests exercise bounds and lifecycle; real NVIDIA driver/hardware testing remains necessary. This does not load arbitrary kernels, intercept application CUDA calls, implement RDMA, or provide overcommit.

Built-in float32 vector addition: allocate three buffers of at least count*4 bytes, write little-endian float32 inputs, call vector_add(a,b,out,count), then read the result. synchronize waits for the context. Only the bundled PTX kernel is accepted; no user-supplied modules. Fake-driver tests do not validate PTX compilation or GPU execution.
