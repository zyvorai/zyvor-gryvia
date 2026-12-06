"""Trusted rank bootstrap using TLS and a shared per-job bearer secret."""
import os
import ssl
import json
import hmac
import time
import threading
from pathlib import Path
from http.server import HTTPServer,BaseHTTPRequestHandler
from urllib.request import Request,build_opener,HTTPSHandler,HTTPRedirectHandler,ProxyHandler
from native_nccl import Nccl
from validate_nccl import rank_worker

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def handler(uid,token):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path!="/v1/id" or not hmac.compare_digest(self.headers.get("Authorization","").encode(),("Bearer "+token).encode()):
                self.send_error(403)
                return
            data=json.dumps({"uid":uid}).encode()
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return Handler

def fetch_id(host,token,ca,timeout=90):
    context=ssl.create_default_context(cafile=str(ca))
    opener=build_opener(ProxyHandler({}),NoRedirect(),HTTPSHandler(context=context))
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        try:
            req=Request("https://"+host+":8443/v1/id",headers={"Authorization":"Bearer "+token})
            with opener.open(req,timeout=3) as r:
                raw=r.read(1025)
                if len(raw)>1024: raise ValueError("oversized response")
                return json.loads(raw)["uid"]
        except OSError:
            time.sleep(1)
    raise RuntimeError("rendezvous timed out")

def main():
    rank=int(os.environ["NCCL_RANK"])
    world=int(os.environ["NCCL_WORLD"])
    count=int(os.environ["NCCL_COUNT"])
    if not 2<=world<=8 or not 0<=rank<world or not 1<=count<=16384:
        raise ValueError("invalid rank configuration")
    root=Path("/rendezvous")
    token=(root/"token").read_text().strip()
    if len(token)<32 or not token.isascii(): raise ValueError("invalid token")
    job=os.environ["NCCL_JOB"]
    ns=os.environ["NCCL_NAMESPACE"]
    host=f"{job}-0.{job}.{ns}.svc"
    server=None
    if rank==0:
        uid=Nccl().unique_id()
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version=ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(root/"tls.crt",root/"tls.key")
        server=HTTPServer(("0.0.0.0",8443),handler(uid,token))
        server.socket=context.wrap_socket(server.socket,server_side=True)
        threading.Thread(target=server.serve_forever,daemon=True).start()
    else:
        uid=fetch_id(host,token,root/"ca.crt")
    try:
        rank_worker(rank,world,uid,count,device=0)
        print(json.dumps({"rank":rank,"world":world,"status":"passed"}),flush=True)
    finally:
        if server:
            server.shutdown()
            server.server_close()
if __name__=="__main__": main()
