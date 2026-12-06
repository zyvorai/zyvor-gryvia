"""Exact decimal token billing with separate input and output rates."""
from decimal import Decimal
def bill(input_tokens,output_tokens,input_rate,output_rate):
    if any(type(n) is not int or n<0 for n in (input_tokens,output_tokens)):raise ValueError("invalid tokens")
    a,b=map(lambda x:Decimal(str(x)),(input_rate,output_rate))
    if any(not x.is_finite() or x<0 for x in (a,b)):raise ValueError("invalid rate")
    return str((a*input_tokens+b*output_tokens)/1000000)
