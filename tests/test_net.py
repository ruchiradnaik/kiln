"""Outbound HTTPS on a network whose IPv6 is broken: IPv4 is reached in seconds, not after every IPv6 address times out."""

import socket

import pytest

from softwarefactory import net

V6 = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (f"2001:db8::{i}", 443, 0, 0)) for i in range(8)]
V4 = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (f"192.0.2.{i}", 443)) for i in range(8)]


class Sock:
    def __init__(self, family, log, dead):
        self.family, self.log, self.dead, self.timeouts = family, log, dead, []

    def settimeout(self, t):
        self.timeouts.append(t)

    def connect(self, addr):
        self.log.append(addr[0])
        if self.family in self.dead:
            raise TimeoutError("timed out")

    def close(self):
        pass


def test_dead_ipv6_falls_back_to_ipv4_on_the_second_try():
    log, made = [], []

    def make(family, *_):
        made.append(Sock(family, log, {socket.AF_INET6}))
        return made[-1]

    s = net.connect(("googleapis.com", 443), 10, resolve=lambda *a: V6 + V4, make=make)
    assert log == ["2001:db8::0", "192.0.2.0"]  # 80 s of dead IPv6 before, one capped attempt now
    assert made[0].timeouts == [net.CONNECT_S] and s.timeouts == [net.CONNECT_S, 10]  # the full timeout once connected


def test_the_last_error_is_raised_when_nothing_connects():
    log = []
    with pytest.raises(TimeoutError):
        net.connect(
            ("h", 443), 10, resolve=lambda *a: V6[:1] + V4[:1], make=lambda f, *_: Sock(f, log, {socket.AF_INET6, socket.AF_INET})
        )
    assert log == ["2001:db8::0", "192.0.2.0"]
