import ipaddress
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import unittest

from airgap_agent_kit.bundle import egress


def ipv4(proto, dest, body):
    return (struct.pack("!BBHHHBBH", 0x45, 0, 20 + len(body), 0, 0, 64, proto, 0)
            + socket.inet_aton("192.0.2.1") + socket.inet_aton(dest) + body)


def tcp(port, flags):
    return struct.pack("!HHIIBBHHH", 40000, port, 0, 0, 0x50, flags, 0, 0, 0)


def udp(port, payload):
    return struct.pack("!HHHH", 40000, port, 8 + len(payload), 0) + payload


def dns_query(name, qtype=1):
    labels = b"".join(bytes([len(p)]) + p.encode() for p in name.split("."))
    return b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + labels + b"\0" + struct.pack("!HH", qtype, 1)


class RecorderTest(unittest.TestCase):
    def test_connection_is_reported_under_its_hostname(self):
        recorder = egress.Recorder()
        reply = recorder.handle(ipv4(17, "192.0.2.53", udp(53, dns_query("example.com"))))
        address = socket.inet_ntoa(reply[-4:])
        self.assertIn(ipaddress.ip_address(address), ipaddress.ip_network("198.18.0.0/15"))
        recorder.handle(ipv4(6, address, tcp(443, 0x02)))
        recorder.handle(ipv4(6, address, tcp(443, 0x02)))  # the kernel retries
        attempts = recorder.attempts()
        self.assertEqual([(a["kind"], a["host"], a["port"], a["count"]) for a in attempts],
                         [("tcp", "example.com", 443, 2)])

    def test_lookup_without_connection_counts(self):
        recorder = egress.Recorder()
        recorder.handle(ipv4(17, "192.0.2.53", udp(53, dns_query("data.in.a.name.example"))))
        self.assertEqual([a["kind"] for a in recorder.attempts()], ["dns"])

    def test_ipv6_question_gets_an_empty_answer(self):
        recorder = egress.Recorder()
        reply = recorder.handle(ipv4(17, "192.0.2.53", udp(53, dns_query("example.com", qtype=28))))
        answers = struct.unpack("!H", reply[28 + 6:28 + 8])[0]
        self.assertEqual(answers, 0)

    def test_replies_have_valid_checksums(self):
        reply = egress.udp_reply(ipv4(17, "192.0.2.53", udp(53, b"")), b"odd")
        self.assertEqual(egress._checksum(reply[:20]), 0)
        pseudo = reply[12:20] + struct.pack("!BBH", 0, 17, len(reply) - 20)
        self.assertEqual(egress._checksum(pseudo + reply[20:]), 0)

    def test_ignores_what_is_not_an_attempt(self):
        for packet in (b"", b"\x45", ipv4(6, "10.0.0.1", tcp(80, 0x10)), ipv4(17, "224.0.0.251", udp(5353, b"x"))):
            self.assertIsNone(egress.parse_packet(packet))

    def test_ipv6_connection(self):
        body = tcp(443, 0x02)
        packet = (struct.pack("!IHBB", 6 << 28, len(body), 6, 64) + b"\0" * 16
                  + socket.inet_pton(socket.AF_INET6, "2001:db8::5") + body)
        self.assertEqual(egress.parse_packet(packet)[:3], ("tcp", "2001:db8::5", 443))


def sandbox_available():
    try:
        egress.record([sys.executable, "-c", ""])
        return True
    except egress.CannotIsolate as e:
        print(f"skipping the sandbox tests: {e}", file=sys.stderr)
        return False


class SandboxTest(unittest.TestCase):
    """These run real programs in the sandbox."""

    @classmethod
    def setUpClass(cls):
        if not sandbox_available():
            raise unittest.SkipTest("no network namespaces here")

    def run_cli(self, code, *options):
        with tempfile.TemporaryDirectory() as d:
            report = os.path.join(d, "report.json")
            result = subprocess.run([sys.executable, egress.__file__, "--json", report, *options, "--",
                                     sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
            with open(report) as f:
                return result, json.load(f)

    def test_names_what_a_program_tried_to_reach(self):
        result, report = self.run_cli(
            "import socket\n"
            "for a in (('example.com', 443), ('10.1.2.3', 8080)):\n"
            "    s = socket.socket(); s.settimeout(0.3)\n"
            "    try: s.connect(a)\n"
            "    except OSError: pass\n")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual({(a["host"], a["port"]) for a in report["attempts"]},
                         {("example.com", 443), ("10.1.2.3", 8080)})

    def test_loopback_works_and_is_not_reported(self):
        result, report = self.run_cli(
            "import socket\n"
            "s = socket.create_server(('127.0.0.1', 0))\n"
            "c = socket.create_connection(s.getsockname()); s.accept()[0].sendall(b'hi')\n"
            "assert c.recv(2) == b'hi'\n")
        self.assertEqual((result.returncode, report["exit_status"]), (0, 0), result.stderr)

    def test_time_limit(self):
        result, report = self.run_cli("import time; time.sleep(60)", "--timeout", "0.5")
        self.assertIsNone(report["exit_status"])

    def test_missing_program_is_not_a_clean_result(self):
        with self.assertRaises(egress.CannotIsolate):
            egress.record(["/no/such/program"])


if __name__ == "__main__":
    unittest.main()
