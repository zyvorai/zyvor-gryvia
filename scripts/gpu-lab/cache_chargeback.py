"""Deterministic GPU usage chargeback in decimal currency units."""
from decimal import Decimal
def charge(gpus,seconds,hourly_rate):
    if type(gpus) is not int or type(seconds) is not int or min(gpus,seconds)<0:raise ValueError("invalid usage")
    rate=Decimal(str(hourly_rate))
    if not rate.is_finite() or rate<0:raise ValueError("invalid rate")
    hours=Decimal(gpus)*Decimal(seconds)/3600
    return {"gpu_hours":str(hours),"cost":str(hours*rate)}
