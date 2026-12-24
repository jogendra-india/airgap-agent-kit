#!/usr/bin/env python3
"""Run a command with no network and record everything it tried to reach.

    python3 egress.py [--json FILE] [--timeout SECONDS] -- command args...

The command runs in its own Linux network namespace. Loopback works, so local
servers are fine. Everything else is routed into a TUN device that this script
reads. DNS lookups are logged and answered with a made-up address, so the
connection that follows can be logged under the name it was meant for. No
packet leaves the machine.

This file has no dependencies outside the Python standard library (3.8+),
because it is copied into every bundle and runs on the offline machine.

Exit status: 0 nothing tried to leave, 1 something did, 2 could not run.
The command's own exit status is reported but does not change this.
"""

import argparse
import ctypes
import fcntl
import ipaddress
import json
import os
import select
import signal
import socket
import struct
import sys
import tempfile
import time

CLONE_NEWNS = 0x00020000
CLONE_NEWUSER = 0x10000000
CLONE_NEWNET = 0x40000000
MS_BIND, MS_REC, MS_PRIVATE = 0x1000, 0x4000, 0x40000

TUNSETIFF = 0x400454CA
IFF_TUN, IFF_NO_PI = 0x0001, 0x1000
SIOCSIFADDR, SIOCSIFNETMASK, SIOCSIFFLAGS = 0x8916, 0x891C, 0x8914
SIOCGIFINDEX, SIOCADDRT = 0x8933, 0x890B
IFF_UP, IFF_RUNNING = 0x1, 0x40
RTF_UP = 0x1

TUN_NAME = b"egress0"
TUN_ADDR = "192.0.2.1"  # TEST-NET-1, reserved for documentation
DNS_ADDR = "192.0.2.53"
TUN_ADDR6 = "2001:db8::1"
FAKE_NET = int(ipaddress.IPv4Address("198.18.0.0"))  # reserved for benchmarking


class CannotIsolate(Exception):
    """The sandbox could not be built, or the command could not start in it."""


# --------------------------------------------------------------------------
# Packet parsing. Pure functions, so they can be tested without privileges.
# --------------------------------------------------------------------------


def parse_packet(packet):
    """Return (protocol, destination ip, destination port, udp payload) or None.

    TCP is reported for the opening SYN only, so one connection attempt is one
    event however often the kernel retries it (callers also de-duplicate).
    Neighbour discovery and multicast housekeeping, which the kernel sends by
    itself, return None.
    """
    if not packet:
        return None
    version = packet[0] >> 4
    if version == 4 and len(packet) >= 20:
        header = (packet[0] & 0x0F) * 4
        proto = packet[9]
        dest = str(ipaddress.IPv4Address(packet[16:20]))
        body = packet[header:]
    elif version == 6 and len(packet) >= 40:
        proto = packet[6]
        dest = str(ipaddress.IPv6Address(packet[24:40]))
        body = packet[40:]
        if proto in (0, 58):  # hop-by-hop options, ICMPv6
            if proto == 0 or not body or body[0] != 128:
                return None
    else:
        return None
    if ipaddress.ip_address(dest).is_multicast:
        return None
    if proto == 6 and len(body) >= 14:
        flags = body[13]
        if not (flags & 0x02) or (flags & 0x10):
            return None
        return ("tcp", dest, struct.unpack("!H", body[2:4])[0], b"")
    if proto == 17 and len(body) >= 8:
        return ("udp", dest, struct.unpack("!H", body[2:4])[0], body[8:])
    if proto in (1, 58):
        return ("icmp", dest, None, b"")
    return ("ip-proto-%d" % proto, dest, None, b"")


def parse_dns_question(payload):
    """Return (name, query type, end offset of the question) or None."""
    if len(payload) < 17 or payload[2] & 0x80:
        return None
    labels, i = [], 12
    try:
        while payload[i]:
            n = payload[i]
            if n > 63:
                return None
            labels.append(payload[i + 1 : i + 1 + n].decode("ascii", "replace"))
            i += n + 1
        qtype = struct.unpack("!H", payload[i + 1 : i + 3])[0]
    except (IndexError, struct.error):
        return None
    return ".".join(labels).lower(), qtype, i + 5


def dns_answer(payload, question_end, qtype, address):
    """Answer A queries with `address`; answer anything else as empty."""
    has_answer = qtype == 1
    head = payload[:2] + struct.pack("!HHHHH", 0x8180, 1, int(has_answer), 0, 0)
    body = payload[12:question_end]
    if has_answer:
        body += struct.pack("!HHHIH", 0xC00C, 1, 1, 60, 4) + socket.inet_aton(address)
    return head + body


def _checksum(data):
    if len(data) % 2:
        data += b"\0"
    total = sum(struct.unpack("!%dH" % (len(data) // 2), data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def udp_reply(request, payload):
    """Build the IPv4/UDP packet that answers `request` with `payload`."""
    header = (request[0] & 0x0F) * 4
    src, dst = request[12:16], request[16:20]
    sport, dport = struct.unpack("!HH", request[header : header + 4])
    length = 8 + len(payload)
    udp = struct.pack("!HHHH", dport, sport, length, 0) + payload
    pseudo = dst + src + struct.pack("!BBH", 0, 17, length)
    udp = udp[:6] + struct.pack("!H", _checksum(pseudo + udp) or 0xFFFF) + udp[8:]
    ip = struct.pack("!BBHHHBBH", 0x45, 0, 20 + length, 0, 0, 64, 17, 0) + dst + src
    return ip[:10] + struct.pack("!H", _checksum(ip)) + ip[12:] + udp


class Recorder:
    """Turns packets into a de-duplicated list of outbound attempts."""

    def __init__(self):
        self.started = time.monotonic()
        self.names = {}  # hostname -> made-up address
        self.addresses = {}  # made-up address -> hostname
        self.events = {}

    def handle(self, packet):
        """Record one packet. Return a reply packet for DNS, else None."""
        parsed = parse_packet(packet)
        if parsed is None:
            return None
        proto, dest, port, payload = parsed
        if proto == "udp" and port == 53:
            question = parse_dns_question(payload)
            if question:
                name, qtype, end = question
                if name not in self.names:
                    address = str(ipaddress.IPv4Address(FAKE_NET + len(self.names) + 1))
                    self.names[name] = address
                    self.addresses[address] = name
                self._add("dns", name, None)
                if packet[0] >> 4 == 4:
                    return udp_reply(packet, dns_answer(payload, end, qtype, self.names[name]))
                return None
        self._add(proto, self.addresses.get(dest, dest), port)
        return None

    def _add(self, kind, host, port):
        key = (kind, host, port)
        if key in self.events:
            self.events[key]["count"] += 1
        else:
            seconds = round(time.monotonic() - self.started, 2)
            self.events[key] = {"kind": kind, "host": host, "port": port,
                                "first_seen_s": seconds, "count": 1}

    def attempts(self):
        """Events, minus the DNS lookups that led to a recorded connection."""
        events = list(self.events.values())
        connected = {e["host"] for e in events if e["kind"] != "dns"}
        return [e for e in events if e["kind"] != "dns" or e["host"] not in connected]


# --------------------------------------------------------------------------
# The sandbox
# --------------------------------------------------------------------------

_libc = ctypes.CDLL(None, use_errno=True)


def _call(name, *args):
    if getattr(_libc, name)(*args) != 0:
        err = ctypes.get_errno()
        raise OSError(err, "%s: %s" % (name, os.strerror(err)))


def _write(path, text):
    with open(path, "w") as f:
        f.write(text)


def _enter_namespaces():
    uid, gid = os.getuid(), os.getgid()
    flags = CLONE_NEWNET | CLONE_NEWNS
    if uid != 0:
        flags |= CLONE_NEWUSER
    try:
        _call("unshare", flags)
    except OSError as e:
        raise CannotIsolate(
            "this system does not let this user create a network namespace (%s). "
            "Try again with sudo." % e.strerror)
    if uid != 0:
        try:
            _write("/proc/self/setgroups", "deny")
            _write("/proc/self/uid_map", "%d %d 1" % (uid, uid))
            _write("/proc/self/gid_map", "%d %d 1" % (gid, gid))
        except OSError as e:
            raise CannotIsolate("user namespaces are restricted here (%s). Try again with sudo." % e)


def _set_up_network():
    """Bring loopback up and route everything else into a TUN device."""
    try:
        tun = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
        fcntl.ioctl(tun, TUNSETIFF, struct.pack("16sH22x", TUN_NAME, IFF_TUN | IFF_NO_PI))
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        def addr(ip):
            return struct.pack("HH4s8x", socket.AF_INET, 0, socket.inet_aton(ip))

        up = IFF_UP | IFF_RUNNING
        fcntl.ioctl(s, SIOCSIFFLAGS, struct.pack("16sH22x", b"lo", up))
        fcntl.ioctl(s, SIOCSIFADDR, struct.pack("16s16s8x", TUN_NAME, addr(TUN_ADDR)))
        fcntl.ioctl(s, SIOCSIFNETMASK, struct.pack("16s16s8x", TUN_NAME, addr("255.255.255.0")))
        fcntl.ioctl(s, SIOCSIFFLAGS, struct.pack("16sH22x", TUN_NAME, up))
        # struct rtentry: default route through the device
        dev = ctypes.create_string_buffer(TUN_NAME)
        route = struct.pack("@L16s16s16sHhLPhPLLH", 0, addr("0.0.0.0"), addr("0.0.0.0"),
                            addr("0.0.0.0"), RTF_UP, 0, 0, 0, 0, ctypes.addressof(dev), 0, 0, 0)
        fcntl.ioctl(s, SIOCADDRT, route.ljust(120, b"\0"))
        s.close()
    except OSError as e:
        raise CannotIsolate("could not set up the recording network device (%s). "
                            "It needs /dev/net/tun; try again with sudo." % e)
    try:  # IPv6 is optional: without it, connects over IPv6 simply fail
        s6 = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        raw = fcntl.ioctl(s6, SIOCGIFINDEX, struct.pack("16si20x", TUN_NAME, 0))
        index = struct.unpack("16si20x", raw)[1]
        fcntl.ioctl(s6, SIOCSIFADDR,
                    socket.inet_pton(socket.AF_INET6, TUN_ADDR6) + struct.pack("Ii", 64, index))
        fcntl.ioctl(s6, SIOCADDRT, b"\0" * 48 + struct.pack("@IHHILIi", 0, 0, 0, 1, 0, RTF_UP, index))
        s6.close()
    except OSError:
        pass
    return tun


def _redirect_name_lookups(workdir):
    """Point glibc's resolver at the recorder.

    Lookups can also leave through a Unix socket (systemd-resolved, nscd), which
    a network namespace does not stop, so those are covered up as well.
    """
    empty = os.path.join(workdir, "empty")
    os.mkdir(empty)
    replacements = {
        "/etc/resolv.conf": "nameserver %s\noptions timeout:2 attempts:1\n" % DNS_ADDR,
        "/etc/nsswitch.conf": "passwd: files\ngroup: files\nhosts: files dns\n",
    }
    _call("mount", b"none", b"/", None, MS_REC | MS_PRIVATE, None)
    for target, text in replacements.items():
        source = os.path.join(workdir, os.path.basename(target))
        _write(source, text)
        real = os.path.realpath(target)
        if os.path.exists(real):
            _call("mount", source.encode(), real.encode(), None, MS_BIND, None)
        elif target == "/etc/resolv.conf":
            raise CannotIsolate("/etc/resolv.conf does not exist, so name lookups can't be recorded")
    for path in ("/run/nscd", "/run/systemd/resolve"):
        if os.path.isdir(path) and not os.path.realpath("/etc/resolv.conf").startswith(path):
            _call("mount", empty.encode(), path.encode(), None, MS_BIND, None)


def _without_proxies(env):
    """Drop proxy settings: a proxy on loopback would hide the real destination."""
    return {k: v for k, v in env.items()
            if k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy")}


def record(command, timeout=None, env=None):
    """Run `command` in the sandbox. Return (exit status or None, attempts)."""
    parent_sock, child_sock = socket.socketpair()
    with tempfile.TemporaryDirectory(prefix="egress-") as workdir:
        pid = os.fork()
        if pid == 0:
            try:
                os.setpgid(0, 0)
                parent_sock.close()
                _enter_namespaces()
                tun = _set_up_network()
                _redirect_name_lookups(workdir)
                child_sock.sendmsg([b"ok"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                              struct.pack("i", tun))])
                os.close(tun)
                child_sock.recv(1)
                child_sock.set_inheritable(False)  # closes on a successful exec
                os.execvpe(command[0], command, _without_proxies(env or os.environ))
            except CannotIsolate as e:
                child_sock.sendall(b"!" + str(e).encode())
            except BaseException as e:  # never return into the caller's code
                try:
                    child_sock.sendall(b"!" + ("%s: %s" % (command[0], e)).encode())
                except OSError:
                    pass
            os._exit(127)
        child_sock.close()
        with parent_sock:
            message, ancillary, _, _ = parent_sock.recvmsg(4096, socket.CMSG_SPACE(4))
            if not ancillary:
                os.waitpid(pid, 0)
                raise CannotIsolate(message[1:].decode() or "the sandbox process died")
            tun = struct.unpack("i", ancillary[0][2])[0]
            parent_sock.sendall(b"g")
            failure = parent_sock.recv(4096)
        if failure:
            os.waitpid(pid, 0)
            os.close(tun)
            raise CannotIsolate("could not start " + failure[1:].decode())
        try:
            return _watch(pid, tun, timeout)
        finally:
            os.close(tun)


def _watch(pid, tun, timeout):
    recorder = Recorder()
    deadline = time.monotonic() + timeout if timeout else None
    status, killed = None, False
    interactive = sys.stdin is not None and sys.stdin.isatty()
    old_ttou = signal.signal(signal.SIGTTOU, signal.SIG_IGN) if interactive else None
    try:
        if interactive:
            os.tcsetpgrp(sys.stdin.fileno(), pid)
        while True:
            readable, _, _ = select.select([tun], [], [], 0.1)
            if readable:
                try:
                    reply = recorder.handle(os.read(tun, 65535))
                    if reply:
                        os.write(tun, reply)
                except OSError:
                    pass
                continue
            if status is not None:
                break
            done, raw = os.waitpid(pid, os.WNOHANG)
            if done:
                status = os.WEXITSTATUS(raw) if os.WIFEXITED(raw) else -os.WTERMSIG(raw)
            elif deadline and time.monotonic() > deadline and not killed:
                killed = True
                os.killpg(pid, signal.SIGKILL)
    except KeyboardInterrupt:
        os.killpg(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        killed = True
    finally:
        if interactive:
            os.tcsetpgrp(sys.stdin.fileno(), os.getpgrp())
            signal.signal(signal.SIGTTOU, old_ttou)
        try:  # background processes the command left behind
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            pass
    return (None if killed else status), recorder.attempts()


def describe(attempts):
    lines = []
    for e in sorted(attempts, key=lambda e: e["first_seen_s"]):
        host = "[%s]" % e["host"] if ":" in e["host"] else e["host"]
        where = "%s:%s" % (host, e["port"]) if e["port"] else host
        what = "dns lookup" if e["kind"] == "dns" else e["kind"]
        lines.append("  %7.2fs  %-10s  %s" % (e["first_seen_s"], what, where))
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="egress", description="Run a command with no network and list what it tried to reach.")
    parser.add_argument("--json", metavar="FILE", help="also write the result as JSON")
    parser.add_argument("--timeout", type=float, metavar="SECONDS", help="stop the command after this long")
    parser.add_argument("command", nargs=argparse.REMAINDER, metavar="-- command ...")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give a command to run after --")
    try:
        status, attempts = record(command, args.timeout)
    except CannotIsolate as e:
        print("egress: %s" % e, file=sys.stderr)
        return 2
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"command": command, "exit_status": status, "attempts": attempts}, f, indent=2)
            f.write("\n")
    how = "was stopped at the time limit" if status is None else "exited with status %d" % status
    print("\n--- egress report: the command %s" % how, file=sys.stderr)
    if attempts:
        print("%d outbound attempt(s) blocked and recorded:" % len(attempts), file=sys.stderr)
        print("\n".join(describe(attempts)), file=sys.stderr)
        return 1
    print("Nothing tried to leave this machine.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
