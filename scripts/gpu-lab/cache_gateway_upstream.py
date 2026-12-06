"""Fixed-origin HTTPS inference adapter; no redirect following."""
import urllib.request,json
from urllib.parse import urlsplit
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None
def adapter(origin,token,timeout=30,max_bytes=4194304):
    u=urlsplit(origin)
    if u.scheme!="https" or not u.hostname or u.username or u.password or u.path not in ("","/") or u.query or u.fragment:raise ValueError("invalid origin")
    opener=urllib.request.build_opener(NoRedirect())
    def call(tenant,body):
        req=urllib.request.Request(origin.rstrip("/")+"/v1/chat/completions",data=json.dumps(body).encode(),headers={"Content-Type":"application/json","Authorization":"Bearer "+token},method="POST")
        with opener.open(req,timeout=timeout) as response:
            data=response.read(max_bytes+1)
            if len(data)>max_bytes:raise ValueError("response too large")
            result=json.loads(data)
            if not isinstance(result,dict):raise ValueError("invalid response")
            return result
    return call
