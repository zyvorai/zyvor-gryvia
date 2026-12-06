"""Single-tenant authenticated TLS tensor RPC; no arbitrary code execution."""
import hmac
import json
import os
import ssl
from http.server import BaseHTTPRequestHandler, HTTPServer
from engine import Engine
from lease import Lease

def handler(engine, token):
    class API(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)
        def reply(self,status,body):
            data=json.dumps(body,allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(data)))
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(data)
        def do_POST(self):
            if self.path!="/v1/tensor":
                return self.reply(404,{"error":"not found"})
            if not hmac.compare_digest(self.headers.get("Authorization","").encode(),("Bearer "+token).encode()):
                return self.reply(401,{"error":"unauthorized"})
            try:
                size=int(self.headers.get("Content-Length","0"))
                if not 0<size<=1048576 or self.headers.get_content_type()!="application/json":
                    raise ValueError("invalid request")
                req=json.loads(self.rfile.read(size))
                if not isinstance(req,dict): raise ValueError("object required")
                return self.reply(200,engine.execute(req))
            except (ValueError,KeyError,TypeError,OverflowError):
                return self.reply(400,{"error":"invalid operation or budget exceeded"})
            except RuntimeError:
                return self.reply(503,{"error":"execution failed"})
    return API

def main():
    token=os.environ["GRYVIA_RUNTIME_TOKEN"]
    if len(token)<32: raise ValueError("token too short")
    device=os.environ.get("GRYVIA_DEVICE","cuda:0")
    if device=="cpu" and os.environ.get("GRYVIA_ALLOW_CPU")!="1":
        raise ValueError("CPU mode must be explicitly enabled")
    budget=int(os.environ["GRYVIA_BUFFER_BYTES"])
    backend=os.environ.get("GRYVIA_RUNTIME_BACKEND","torch")
    if backend=="native-cuda":
        from native_cuda import Driver, NativeEngine
        engine=NativeEngine(Driver(int(os.environ.get("GRYVIA_CUDA_ORDINAL","0"))),budget)
    elif backend=="torch":
        import torch
        engine=Engine(torch,device,budget)
    else:
        raise ValueError("unsupported backend")
    worker=engine
    engine=Lease(worker,int(os.environ.get("GRYVIA_LEASE_SECONDS","3600")))
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version=ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(os.environ["GRYVIA_TLS_CERT"],os.environ["GRYVIA_TLS_KEY"])
    server=HTTPServer(("127.0.0.1",int(os.environ.get("GRYVIA_PORT","8443"))),handler(engine,token))
    server.socket=context.wrap_socket(server.socket,server_side=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if hasattr(worker,"close"):
            worker.close()

if __name__=="__main__": main()
