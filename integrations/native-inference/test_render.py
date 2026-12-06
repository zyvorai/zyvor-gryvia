import unittest
from render import render

class RenderTests(unittest.TestCase):
    def test_engines(self):
        for engine in ("vllm","sglang"):
            d,s=render("demo","ai","org/model","engine@sha256:"+"a"*64,engine,2,3)
            self.assertEqual(d["spec"]["replicas"],3)
            pod=d["spec"]["template"]["spec"]
            self.assertFalse(pod["automountServiceAccountToken"])
            self.assertEqual(pod["containers"][0]["resources"]["limits"]["nvidia.com/gpu"],2)
            self.assertEqual(s["spec"]["selector"],d["spec"]["selector"]["matchLabels"])
    def test_invalid(self):
        for kwargs in ({"gpus":0},{"replicas":-1},{"engine":"shell"},{"gpus":True}):
            with self.assertRaises(ValueError):
                render("demo","ai","org/model","engine@sha256:"+"a"*64,**kwargs)
        with self.assertRaises(ValueError):
            render("demo","ai","org/model","engine:latest")

if __name__=="__main__":
    unittest.main()
