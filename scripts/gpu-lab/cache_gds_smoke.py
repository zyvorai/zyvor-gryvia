"""Explicit GPU file round-trip; does not prove direct storage mode."""
import tempfile
from pathlib import Path
from cache_gds import transfer
def main():
    import cupy
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)/"gpu.bin"
        source=cupy.arange(4096,dtype=cupy.int32)
        target=cupy.empty_like(source)
        transfer(path,source,write=True)
        transfer(path,target)
        if not bool(cupy.array_equal(source,target)):raise RuntimeError("payload mismatch")
        print("GPU file round-trip passed; direct path not verified")
if __name__=="__main__":main()
