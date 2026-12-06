"""Capacity offer filtering; no payment or reservation side effects."""
from decimal import Decimal
def offers(rows,*,vendor,count,now,max_rate):
    if type(count) is not int or count<=0:raise ValueError("invalid count")
    cap=Decimal(str(max_rate))
    if not cap.is_finite() or cap<0:raise ValueError("invalid rate")
    out=[]
    for r in rows:
        rate=Decimal(str(r["rate"]))
        if rate.is_finite() and 0<=rate<=cap and r["vendor"]==vendor and r["available"]>=count and r["expires_at"]>now:
            out.append((rate,r["id"]))
    return [i for _,i in sorted(out)]
