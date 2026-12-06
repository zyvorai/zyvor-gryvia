import unittest
from cache_transfer_plan import chunks
class Tests(unittest.TestCase):
    def test_tail(self):
        self.assertEqual(chunks(9000,5000,4096),[(0,4096),(4096,4096),(8192,808)])
    def test_empty(self):
        self.assertEqual(chunks(0),[])
    def test_bounds(self):
        with self.assertRaises(ValueError):chunks(100,1,2)
        with self.assertRaises(ValueError):chunks(100000,1,1)
