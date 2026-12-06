"""Experimental HTTPS cache service with static tenant credentials."""
import argparse
import hashlib
import hmac
import json
import re
import ssl
from http.server import HTTPServer, BaseHTTPRequestHandler
from cache_store import CacheStore
from cache_sqlite import SQLiteCache

def handler(store, credentials, metrics_token=None):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)
        def log_message(self, *args):
            pass
        def tenant(self):
            auth=self.headers.get("Authorization","")
            if not auth.startswith("Bearer "):return None
            token=auth[7:].encode()
            for tenant,secret in credentials.items():
                if hmac.compare_digest(token,secret.encode()):return tenant
            return None
        def reply(self,status,data=b"",content_type="application/octet-stream"):
            self.send_response(status)
            self.send_header("Content-Length",str(len(data)))
            self.send_header("Content-Type",content_type)
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            if data:self.wfile.write(data)
        def do_GET(self):
            if self.path=="/metrics":
                auth=self.headers.get("Authorization","").encode()
                if not metrics_token or not hmac.compare_digest(auth,("Bearer "+metrics_token).encode()):
                    return self.reply(401)
                if not hasattr(store,"metrics"):return self.reply(404)
                return self.reply(200,store.metrics().encode(),"text/plain; version=0.0.4")
            tenant=self.tenant()
            if tenant is None:return self.reply(401)
            match=re.fullmatch(r"/cache/([0-9a-f]{64})",self.path)
            if not match:return self.reply(404)
            data=store.get(tenant,match[1])
            return self.reply(404) if data is None else self.reply(200,data)
        def do_PUT(self):
            tenant=self.tenant()
            if tenant is None:return self.reply(401)
            match=re.fullmatch(r"/cache/([0-9a-f]{64})",self.path)
            if not match:return self.reply(404)
            lengths=self.headers.get_all("Content-Length",[])
            if self.headers.get("Transfer-Encoding") or len(lengths)!=1 or not re.fullmatch(r"[0-9]{1,10}",lengths[0]):
                return self.reply(400)
            size=int(lengths[0])
            if not 0<size<=min(store.tenant_capacity,64*1024*1024):return self.reply(413)
            data=self.rfile.read(size)
            if len(data)!=size or hashlib.sha256(data).hexdigest()!=match[1]:return self.reply(400)
            store.put(tenant,data)
            return self.reply(201)
    return Handler

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bind",default="127.0.0.1")
    p.add_argument("--port",type=int,default=8443)
    p.add_argument("--cert",required=True)
    p.add_argument("--key",required=True)
    p.add_argument("--credentials",required=True)
    p.add_argument("--database")
    p.add_argument("--ttl-seconds",type=int)
    p.add_argument("--capacity-mib",type=int,default=256)
    p.add_argument("--tenant-capacity-mib",type=int,default=64)
    p.add_argument("--metrics-token-file")
    a=p.parse_args()
    with open(a.credentials) as f:credentials=json.load(f)
    if not isinstance(credentials,dict) or not credentials or any(not isinstance(k,str) or not k or len(k)>256 or not isinstance(v,str) or len(v)<32 for k,v in credentials.items()) or len(set(credentials.values()))!=len(credentials):
        p.error("unique tenant tokens of at least 32 characters required")
    metrics_token=None
    if a.metrics_token_file:
        with open(a.metrics_token_file) as f:metrics_token=f.read().strip()
        if len(metrics_token)<32 or metrics_token in credentials.values():
            p.error("metrics token must be separate and at least 32 characters")
    if not 1<=a.tenant_capacity_mib<=a.capacity_mib<=16384:
        p.error("invalid capacity")
    if a.ttl_seconds is not None and (not a.database or not 1<=a.ttl_seconds<=31536000):
        p.error("TTL requires a database and valid expiration")
    capacity=a.capacity_mib*1048576
    tenant_capacity=a.tenant_capacity_mib*1048576
    store=SQLiteCache(a.database,capacity,tenant_capacity,ttl_seconds=a.ttl_seconds) if a.database else CacheStore(capacity,tenant_capacity)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(a.cert,a.key)
    class Server(HTTPServer):
        def get_request(self):
            sock,addr=super().get_request()
            sock.settimeout(10)
            try:return ctx.wrap_socket(sock,server_side=True),addr
            except BaseException:
                sock.close()
                raise
    try:
        with Server((a.bind,a.port),handler(store,credentials,metrics_token)) as server:
            server.serve_forever()
    finally:
        if isinstance(store,SQLiteCache):store.close()

if __name__=="__main__":main()
