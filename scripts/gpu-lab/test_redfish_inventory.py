import unittest
from redfish_inventory import inventory
class RedfishTests(unittest.TestCase):
    def test_invalid_origins(self):
        for origin in ("http://host","https://user:pass@host","https://host/path","https://host?x=1"):
            with self.assertRaises(ValueError):
                inventory(origin,"token")
if __name__=="__main__":
    unittest.main()
