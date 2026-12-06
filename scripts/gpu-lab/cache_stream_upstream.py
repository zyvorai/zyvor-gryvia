"""Fixed HTTPS origin SSE adapter with bounded parsing and cleanup."""
import json,urllib.request
from urllib.parse import urlsplit
from cache_gateway_upstream import NoRedirect
from cache_sse_reader import events
def adapter(origin,token,timeout=30):
    u=urlsplit(origin)
    if u.scheme!="https" or not u.hostname or u.username or u.password or u.path not in ("","/") or u.query or u.fragment:raise ValueError("invalid origin")
    opener=urllib.request.build_opener(NoRedirect())
    def call(tenant,body):
        payload=dict(body,stream=True)
        req=urllib.request.Request(origin.rstrip("/")+"/v1/chat/completions",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json","Accept":"text/event-stream","Authorization":"Bearer "+token},method="POST")
        with opener.open(req,timeout=timeout) as response:
            if response.headers.get_content_type()!="text/event-stream":raise ValueError("invalid content type")
            for event in events(response):
                if event==b"[DONE]":return
                value=json.loads(event)
                if not isinstance(value,dict):raise ValueError("invalid event")
                yield value
            raise ValueError("missing completion marker")
    return call
