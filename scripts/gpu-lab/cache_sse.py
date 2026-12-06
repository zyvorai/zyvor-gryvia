"""Encode bounded OpenAI-style SSE data frames."""
import json
def frame(payload,max_bytes=1048576):
    raw=json.dumps(payload,ensure_ascii=True,allow_nan=False,separators=(",",":")).encode()
    if len(raw)>max_bytes:raise ValueError("frame too large")
    return b"data: "+raw+b"\n\n"
def done():
    return b"data: [DONE]\n\n"
