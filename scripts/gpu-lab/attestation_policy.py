"""Admission policy for authenticated verifier claims, not a hardware verifier."""
import hmac
import hashlib
import json
import math

def admit(payload, signature, key, *, nonce, gpu_uuid, audience, now, allowed_measurements, consume_nonce, max_age=120):
    def valid_time(x):
        return type(x) in (int,float) and math.isfinite(x) and x>=0
    if not isinstance(key,bytes) or len(key)<32 or not isinstance(payload,bytes) or len(payload)>65536:
        return False
    if not isinstance(signature,bytes) or not hmac.compare_digest(hmac.digest(key,payload,"sha256"),signature):
        return False
    def unique(pairs):
        result={}
        for k,v in pairs:
            if k in result: raise ValueError("duplicate claim")
            result[k]=v
        return result
    try:
        claims=json.loads(payload,object_pairs_hook=unique)
        if not isinstance(claims,dict):
            return False
        if not all(isinstance(x,str) and x for x in (nonce,gpu_uuid,audience)):
            return False
        if claims.get("schema")!="gryvia.verifier-claims/v1" or claims.get("nonce")!=nonce or claims.get("gpu_uuid")!=gpu_uuid or claims.get("audience")!=audience:
            return False
        issued=claims.get("issued_at")
        expires=claims.get("expires_at")
        if not all(valid_time(x) for x in (issued,expires,now,max_age)) or max_age<=0 or not issued<=now<expires or now-issued>max_age or expires-issued>max_age:
            return False
        if claims.get("verified") is not True or claims.get("debug_enabled") is not False or claims.get("confidential_mode") is not True:
            return False
        measurement=claims.get("measurement")
        if not isinstance(measurement,str) or measurement not in allowed_measurements:
            return False
        # Caller must provide an atomic, durable, shared consume-once implementation.
        return consume_nonce(nonce) is True
    except (ValueError,TypeError,UnicodeError,RecursionError):
        return False
