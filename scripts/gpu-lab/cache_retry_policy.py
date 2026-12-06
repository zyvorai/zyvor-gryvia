"""Bounded retry delays with injectable jitter."""
def delay(attempt,*,base=.25,maximum=30,jitter=.5):
    if type(attempt) is not int or not 0<=attempt<=100 or not 0<base<=maximum or not 0<=jitter<=1:raise ValueError("invalid retry")
    return min(maximum,base*2**attempt)*(.5+.5*jitter)
