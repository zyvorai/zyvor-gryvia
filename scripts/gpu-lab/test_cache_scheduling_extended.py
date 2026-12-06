import unittest
from cache_timeshare import admit
from cache_fairness import rank
from cache_reservation_expiry import expired
from cache_remediation import decide
from cache_etcd_gang import Gang
class Tests(unittest.TestCase):
    def test_share(self):
        self.assertTrue(admit([500],500))
        self.assertFalse(admit([500],501))
    def test_fair(self):
        self.assertEqual(rank([dict(id="a",weight=1,used={"gpu":2}),dict(id="b",weight=1,used={})],{"gpu":4}),["b","a"])
    def test_expiry(self):
        self.assertEqual(expired([dict(id="a",expires_at=1,active=False),dict(id="b",expires_at=1,active=True)],2),["a"])
    def test_remediation(self):
        self.assertEqual(decide(dict(telemetry_fresh=True,healthy=False)),"quarantine")
    def test_gang_validation(self):
        with self.assertRaises(ValueError):Gang(None).reserve(["a","a"])
