"""remote press steps: buttons, sticks, triggers"""
import unittest

from xbdsm.inject import BUTTONS, parse_step


class Steps(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_step("a+ls=0:32767+rt=255"),
                         {"buttons": BUTTONS["a"], "lx": 0, "ly": 32767, "rt": 255})
        self.assertEqual(parse_step("rs=40000:-40000"), {"buttons": 0, "rx": 32767, "ry": -32768})
        with self.assertRaises(ValueError):
            parse_step("xx=1")
        with self.assertRaises(ValueError):
            parse_step("nobutton")


if __name__ == "__main__":
    unittest.main()
