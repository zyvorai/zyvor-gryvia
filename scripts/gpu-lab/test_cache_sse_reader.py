import unittest,io
from cache_sse_reader import events
class Tests(unittest.TestCase):
    def test_multiline(self):
        self.assertEqual(list(events(io.BytesIO(b":comment\r\ndata: a\r\ndata: b\r\n\r\n"))),[b"a\nb"])
    def test_limit(self):
        with self.assertRaises(ValueError):list(events(io.BytesIO(b"data: abc\n\n"),max_line=5))
    def test_truncated(self):
        with self.assertRaises(ValueError):list(events(io.BytesIO(b"data: abc\n")))
    def test_total(self):
        with self.assertRaises(ValueError):list(events(io.BytesIO(b":1234\n"),max_total=2))
