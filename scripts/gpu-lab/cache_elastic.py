"""Checkpoint-aware elastic training resize policy."""
def resize(current,desired,minimum,maximum,checkpoint_verified):
    if any(type(x) is not int or x<1 for x in (current,desired,minimum,maximum)) or minimum>maximum:raise ValueError("invalid size")
    target=max(minimum,min(maximum,desired))
    return {"workers":target if checkpoint_verified is True else current,"blocked":target!=current and checkpoint_verified is not True}
