"""Deterministic single-unit bid ranking; no financial execution."""
def winner(bids,reserve,now):
    if type(reserve) is not int or reserve<0:raise ValueError("invalid reserve")
    valid=[b for b in bids if type(b["amount"]) is int and b["amount"]>=reserve and b["expires"]>now]
    if not valid:return None
    return min(valid,key=lambda b:(-b["amount"],b["created"],b["id"]))["id"]
