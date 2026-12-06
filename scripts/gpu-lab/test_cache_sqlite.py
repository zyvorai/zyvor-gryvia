import tempfile
import unittest
from pathlib import Path
from cache_sqlite import SQLiteCache

class SQLiteTests(unittest.TestCase):
    def test_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"cache.db"
            s=SQLiteCache(path,8,4)
            d=s.put("a",b"abcd")
            s.close()
            s=SQLiteCache(path,8,4)
            try:
                self.assertEqual(s.get("a",d),b"abcd")
                self.assertIsNone(s.get("b",d))
                s.put("a",b"efgh")
                self.assertIsNone(s.get("a",d))
                self.assertIn("gryvia_cache_bytes 4",s.metrics())
            finally:s.close()
if __name__=="__main__":unittest.main()
