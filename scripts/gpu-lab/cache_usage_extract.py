"""Validate backend-reported usage; never estimate missing token counts."""
def usage(event):
    row=event.get("usage")
    if row is None:return None
    if not isinstance(row,dict):raise ValueError("invalid usage")
    a,b=row.get("prompt_tokens"),row.get("completion_tokens")
    if any(type(x) is not int or not 0<=x<=10**9 for x in (a,b)):raise ValueError("invalid token count")
    total=row.get("total_tokens",a+b)
    if type(total) is not int or total!=a+b:raise ValueError("invalid total")
    return {"prompt_tokens":a,"completion_tokens":b,"total_tokens":total}
