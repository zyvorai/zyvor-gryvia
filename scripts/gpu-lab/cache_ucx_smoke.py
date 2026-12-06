"""Loopback UCX GPU buffer smoke test; does not establish RDMA usage."""
import asyncio
from cache_ucx_transport import send,receive
async def main():
    import ucp
    import cupy
    done=asyncio.get_running_loop().create_future()
    async def handler(ep):
        try:
            target=cupy.empty(4096,dtype=cupy.int32)
            await receive(ep,target)
            if not bool(cupy.array_equal(target,cupy.arange(4096,dtype=cupy.int32))):raise RuntimeError("payload mismatch")
            if not done.done():done.set_result(True)
        except Exception as exc:
            if not done.done():done.set_exception(exc)
        finally:await ep.close()
    listener=ucp.create_listener(handler,port=0)
    try:
        ep=await ucp.create_endpoint("127.0.0.1",listener.port)
        try:
            await send(ep,cupy.arange(4096,dtype=cupy.int32))
            await asyncio.wait_for(done,30)
        finally:await ep.close()
    finally:listener.close()
    print("UCX GPU round-trip passed; RDMA path not verified")
if __name__=="__main__":asyncio.run(asyncio.wait_for(main(),60))
