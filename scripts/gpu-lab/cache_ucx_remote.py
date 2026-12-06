"""Opt-in cross-node GPU echo benchmark on a trusted isolated test network.
UCX endpoints here are not authenticated; never expose to untrusted networks.
"""
import argparse,asyncio,time,json
from cache_ucx_transport import send,receive
from cache_rdma_counters import snapshot,summarize
async def run(a):
    import cupy as cp
    import ucp
    if not 4096<=a.size<=268435456 or not 1<=a.iterations<=1000:raise ValueError("invalid benchmark")
    if a.server:
        done=asyncio.get_running_loop().create_future()
        async def handler(ep):
            try:
                buf=cp.empty(a.size,dtype=cp.uint8)
                for _ in range(a.iterations+3):
                    await receive(ep,buf);await send(ep,buf)
                if not done.done():done.set_result(True)
            except Exception as e:
                if not done.done():done.set_exception(e)
            finally:await ep.close()
        listener=ucp.create_listener(handler,port=a.port)
        try:
            print(json.dumps({"port":listener.port,"authenticated":False}),flush=True)
            await asyncio.wait_for(done,a.timeout)
        finally:listener.close()
    else:
        ep=await ucp.create_endpoint(a.host,a.port)
        try:
            src=cp.full(a.size,173,dtype=cp.uint8);dst=cp.empty_like(src)
            for _ in range(3):await send(ep,src);await receive(ep,dst)
            before=snapshot()
            start=time.perf_counter()
            for _ in range(a.iterations):await send(ep,src);await receive(ep,dst)
            cp.cuda.get_current_stream().synchronize()
            elapsed=time.perf_counter()-start
            fabric=summarize(before,snapshot())
            if not bool(cp.array_equal(src,dst)):raise RuntimeError("payload mismatch")
            print(json.dumps({"roundtrip_ms":elapsed*1000/a.iterations,"aggregate_GBps":2*a.size*a.iterations/elapsed/1e9,"rdma_verified":False,"fabric":fabric}))
        finally:await ep.close()
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--server",action="store_true");p.add_argument("--host",default="127.0.0.1")
    p.add_argument("--port",type=int,default=18888);p.add_argument("--size",type=int,default=16777216)
    p.add_argument("--iterations",type=int,default=20);p.add_argument("--timeout",type=int,default=120)
    p.add_argument("--isolated-test-network",action="store_true",required=True)
    a=p.parse_args()
    if not 1<=a.port<=65535 or not 1<=a.timeout<=3600:raise ValueError("invalid network configuration")
    asyncio.run(asyncio.wait_for(run(a),a.timeout))
if __name__=="__main__":main()
