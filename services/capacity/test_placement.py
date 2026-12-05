import unittest
from dataclasses import replace
from placement import Pool, Request, plan, job_resources

class PlacementTest(unittest.TestCase):
    def setUp(self):
        self.p = Pool('east','node-a','nvidia.com/mig-1g.10gb',4,10240,'mig',100,50,100)
        self.r = Request(2,8192,250)

    def test_valid(self):
        self.assertEqual(plan([self.p],self.r,110),self.p)
        self.assertEqual(job_resources(self.p,self.r)['limits'],{self.p.resource:2})

    def test_reject_stale_future_unready(self):
        for p in (replace(self.p,observed=1),replace(self.p,observed=111),replace(self.p,ready=False)):
            self.assertIsNone(plan([p],self.r,110))

    def test_reject_shared_and_mislabeled(self):
        for p in (replace(self.p,isolation='shared'),replace(self.p,resource='nvidia.com/gpu')):
            self.assertIsNone(plan([p],self.r,110))

    def test_reject_insufficient(self):
        for p in (replace(self.p,available=1),replace(self.p,memory_mib=4096),replace(self.p,rate=126)):
            self.assertIsNone(plan([p],self.r,110))

    def test_federation_order_and_power(self):
        q=replace(self.p,cluster='west',watts=40)
        self.assertEqual(plan([self.p,q],self.r,110),q)
        self.assertEqual(plan([q,self.p],replace(self.r,cluster='east'),110),self.p)

    def test_duplicate_and_invalid(self):
        with self.assertRaises(ValueError): plan([self.p,self.p],self.r,110)
        with self.assertRaises(ValueError): plan([self.p],replace(self.r,count=0),110)

if __name__ == '__main__': unittest.main()
