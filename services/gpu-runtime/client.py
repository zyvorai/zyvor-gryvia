"""Explicit tensor RPC client with verified TLS."""
import json
import ssl
from urllib.parse import urlsplit
from urllib.request import Request, urlopen, build_opener, HTTPSHandler, HTTPRedirectHandler

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

class Client:
    def __init__(self, endpoint, token, ca_file=None):
        url=urlsplit(endpoint)
        if url.scheme!="https" or not url.hostname or url.username or url.password or url.path not in ("","/") or url.query or url.fragment:
            raise ValueError("HTTPS origin required")
        self.endpoint=endpoint.rstrip("/")+"/v1/tensor"
        self.token=token
        self.opener=build_opener(NoRedirect(),HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)))
    def execute(self,op,**fields):
        data=json.dumps(dict(fields,op=op),allow_nan=False).encode()
        req=Request(self.endpoint,data=data,headers={"Content-Type":"application/json","Authorization":"Bearer "+self.token})
        with self.opener.open(req,timeout=30) as response:
            raw=response.read(4194305)
            if len(raw)>4194304: raise ValueError("response too large")
            return json.loads(raw)
