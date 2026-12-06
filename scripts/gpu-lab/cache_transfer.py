"""Bounded authenticated HTTPS cache fetch; caller supplies trusted endpoint."""
import hashlib
import hmac
import ssl
import urllib.request
import urllib.parse

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def fetch(url, *, trusted_origin, token, digest, max_bytes=64*1024*1024, timeout=15):
    u=urllib.parse.urlsplit(url)
    origin=urllib.parse.urlsplit(trusted_origin)
    if u.scheme!="https" or origin.scheme!="https" or u.netloc!=origin.netloc or u.username or u.password or u.fragment:
        raise ValueError("untrusted cache endpoint")
    if not 0<max_bytes<=256*1024*1024:
        raise ValueError("invalid size limit")
    if len(digest)!=64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("invalid digest")
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    req=urllib.request.Request(url,headers={"Authorization":"Bearer "+token,"Accept-Encoding":"identity"})
    with opener.open(req,timeout=timeout) as response:
        data=response.read(max_bytes+1)
    if len(data)>max_bytes or not hmac.compare_digest(hashlib.sha256(data).hexdigest(),digest):
        raise ValueError("cache integrity or size failure")
    return data
