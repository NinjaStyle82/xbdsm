"""The console event stream (xbdm notifications), against a fake debug monitor."""
import socket
import threading
import unittest

from xbdsm import notify


class ParseTest(unittest.TestCase):
    def test_kinds(self):
        e = notify.parse("exception code=0xc0000005 thread=0xf9000010 address=0x82000010 read=0x0")
        self.assertEqual((e["kind"], e["code"], e["address"]), ("exception", "0xc0000005", "0x82000010"))
        self.assertEqual(notify.parse("execution reboot_title")["state"], "reboot_title")
        d = notify.parse("debugstr thread=0x1 lf string=a = b, c")
        self.assertEqual((d["string"], d["done"]), ("a = b, c", True))
        self.assertFalse(notify.parse("debugstr thread=0x1 string=part")["done"])
        self.assertEqual(notify.parse('modload name="x y.xex" base=0x82000000')["name"], "x y.xex")

    def test_levels(self):
        line = notify.format_event(notify.parse("create thread=0x1 start=0x2"))
        self.assertEqual(notify.level(line), 0)
        line = notify.format_event(notify.parse("exception code=0x1 thread=0x2 address=0x3"))
        self.assertEqual(notify.level(line), 3)


class FakeMonitor:
    def __init__(self, lines):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.lines = lines
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        c, _ = self.srv.accept()
        c.sendall(b"201- connected\r\n")
        assert c.recv(100).startswith(b"notify reconnectport=")
        c.sendall(b"205- now a notification channel\r\n")
        for l in self.lines:
            c.sendall(l)
        c.close()


class StreamTest(unittest.TestCase):
    def test_reads_and_joins_split_debug_lines(self):
        fake = FakeMonitor([b"execution started\r\ndebugstr thread=0x1 string=hel",
                            b"lo \r\ndebugstr thread=0x1 lf string=world\r\n",
                            b"exception code=0xc0000005 thread=0x2 address=0x82000010\r\n"])
        st = notify.Stream("127.0.0.1", xbdm_port=fake.port, module_list=False)
        got = [e for e in st.events(seconds=3, reconnect=False) if e["kind"] != "xbdsm"]
        self.assertEqual([e["kind"] for e in got], ["execution", "debugstr", "exception"])
        self.assertEqual(got[1]["string"], "hello world")


if __name__ == "__main__":
    unittest.main()
