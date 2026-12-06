"""Local authenticated OpenAI-compatible gateway."""
import json,hmac
from cache_gateway_guard import Rejected
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
def handler(tokens,upstream,limiter,metrics=None,streaming=None,permissions=None,readiness=None):
    if not tokens or any(len(t)<32 for t in tokens):raise ValueError("strong tokens required")
    class Handler(BaseHTTPRequestHandler):
        def reply(self,status,payload):
            data=json.dumps(payload,allow_nan=False).encode()
            self.send_response(status);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
        def do_GET(self):
            if self.path=="/readyz" and readiness is not None:
                ok=readiness.ready()
                return self.reply(200 if ok else 503,{"ready":ok})
            if self.path=="/v1/models" and permissions is not None:
                from cache_model_catalog import catalog
                auth=self.headers.get("Authorization","").encode()
                tenant=next((v for k,v in tokens.items() if hmac.compare_digest(auth,("Bearer "+k).encode())),None)
                if tenant is None:return self.reply(401,{"error":"unauthorized"})
                if not limiter.allow(tenant):return self.reply(429,{"error":"rate limited"})
                return self.reply(200,catalog(tenant,permissions))
            if self.path=="/healthz":return self.reply(200,{"status":"alive"})
            if self.path=="/metrics" and metrics is not None:
                data=metrics.render().encode()
                self.send_response(200);self.send_header("Content-Type","text/plain; version=0.0.4");self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data);return
            return self.reply(404,{"error":"not found"})
        def do_POST(self):
            self.connection.settimeout(15)
            if self.path!="/v1/chat/completions":return self.reply(404,{"error":"not found"})
            auth=self.headers.get("Authorization","").encode()
            tenant=next((v for k,v in tokens.items() if hmac.compare_digest(auth,("Bearer "+k).encode())),None)
            if tenant is None:return self.reply(401,{"error":"unauthorized"})
            if not limiter.allow(tenant):return self.reply(429,{"error":"rate limited"})
            try:
                lengths=self.headers.get_all("Content-Length",[])
                if len(lengths)!=1:raise ValueError()
                n=int(lengths[0])
                if not 0<n<=1048576 or self.headers.get("Transfer-Encoding"):raise ValueError()
                raw=self.rfile.read(n)
                if len(raw)!=n:raise ValueError()
                body=json.loads(raw)
                if not isinstance(body,dict) or not isinstance(body.get("model"),str) or not isinstance(body.get("messages"),list) or type(body.get("stream",False)) is not bool:raise ValueError()
            except (ValueError,TimeoutError):return self.reply(400,{"error":"invalid request"})
            if body.get("stream"):
                if streaming is None:return self.reply(400,{"error":"streaming disabled"})
                return self.stream_reply(tenant,body)
            try:result=upstream(tenant,body)
            except Rejected as exc:return self.reply(exc.status,{"error":str(exc)})
            except Exception:return self.reply(502,{"error":"upstream unavailable"})
            return self.reply(200,result)
        def stream_reply(self,tenant,body):
            started=False
            try:
                with streaming(tenant,body) as source:
                    first=next(source,None)
                    self.send_response(200)
                    self.send_header("Content-Type","text/event-stream")
                    self.send_header("Cache-Control","no-cache")
                    self.send_header("Connection","close")
                    self.end_headers();started=True;self.close_connection=True
                    def send(event):
                        self.wfile.write(b"data: "+json.dumps(event,allow_nan=False).encode()+b"\n\n")
                        self.wfile.flush()
                    if first is not None:send(first)
                    for event in source:send(event)
                    self.wfile.write(b"data: [DONE]\n\n");self.wfile.flush()
            except (BrokenPipeError,ConnectionResetError,TimeoutError):
                self.close_connection=True
            except Rejected as exc:
                if not started:return self.reply(exc.status,{"error":str(exc)})
            except Exception:
                if not started:return self.reply(502,{"error":"upstream unavailable"})
                self.close_connection=True
        def log_message(self,*args):pass
    return Handler
def serve(tokens,upstream,limiter,port=8080,metrics=None):
    with ThreadingHTTPServer(("127.0.0.1",port),handler(tokens,upstream,limiter,metrics,streaming,permissions,readiness)) as server:server.serve_forever()
