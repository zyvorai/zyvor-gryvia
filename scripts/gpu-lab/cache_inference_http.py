"""OpenAI-compatible inference endpoint adapter, not a native KV connector."""
import json
import urllib.request
import urllib.parse
class Inference:
    def __init__(self,origin,token,timeout=60,max_bytes=8*1024*1024):
        p=urllib.parse.urlsplit(origin)
        if p.scheme!="https" or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ("","/"):raise ValueError("invalid origin")
        if not isinstance(token,str) or not token or "\r" in token or "\n" in token or not 1<=timeout<=300 or not 1<=max_bytes<=67108864:raise ValueError("invalid configuration")
        self.origin=origin.rstrip("/");self.token=token;self.timeout=timeout;self.max_bytes=max_bytes
    def chat(self,model,messages,max_tokens=256):
        if not isinstance(model,str) or not model or not isinstance(messages,list) or type(max_tokens) is not int or not 1<=max_tokens<=131072:raise ValueError("invalid request")
        body=json.dumps(dict(model=model,messages=messages,max_tokens=max_tokens,stream=False)).encode()
        if len(body)>self.max_bytes:raise ValueError("request too large")
        req=urllib.request.Request(self.origin+"/v1/chat/completions",data=body,headers={"Authorization":"Bearer "+self.token,"Content-Type":"application/json"})
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args,**kwargs):return None
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=self.timeout) as response:
            data=response.read(self.max_bytes+1)
        if len(data)>self.max_bytes:raise ValueError("response too large")
        return json.loads(data)
