"""Local authenticated non-streaming OpenAI-compatible gateway."""
import json,hmac
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
def handler(tokens,upstream,limiter):
    if not tokens or any(len(t)<32 for t in tokens):raise ValueError("strong tokens required")
    class Handler(BaseHTTPRequestHandler):
        def reply(self,status,payload):
            data=json.dumps(payload,allow_nan=False).encode()
            self.send_response(status);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
        def do_POST(self):
            self.connection.settimeout(15)
            if self.path!="/v1/chat/completions":return self.reply(404,{"error":"not found"})
            auth=self.headers.get("Authorization","").encode()
            tenant=next((v for k,v in tokens.items() if hmac.compare_digest(auth,("Bearer "+k).encode())),None)
            if tenant is None:return self.reply(401,{"error":"unauthorized"})
            if not limiter.allow(tenant):return self.reply(429,{"error":"rate limited"})
            try:
                n=int(self.headers.get("Content-Length","0"))
                if not 0<n<=1048576 or self.headers.get("Transfer-Encoding"):raise ValueError()
                body=json.loads(self.rfile.read(n))
                if not isinstance(body,dict) or not isinstance(body.get("model"),str) or not isinstance(body.get("messages"),list) or body.get("stream"):raise ValueError()
            except (ValueError,TimeoutError):return self.reply(400,{"error":"invalid request"})
            try:result=upstream(tenant,body)
            except Exception:return self.reply(502,{"error":"upstream unavailable"})
            return self.reply(200,result)
        def log_message(self,*args):pass
    return Handler
def serve(tokens,upstream,limiter,port=8080):
    with ThreadingHTTPServer(("127.0.0.1",port),handler(tokens,upstream,limiter)) as server:server.serve_forever()
