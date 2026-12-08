"""`urlopen` that survives a network with broken IPv6. The standard library tries every address in turn and waits the whole timeout
on each, so eight dead IPv6 addresses for googleapis.com cost 80 s before IPv4 is tried and Google Chat gives up on us after 30 s.
Here the families alternate (IPv6, IPv4, IPv6, ...) and each connect attempt gets at most CONNECT_S; the full timeout applies once
connected.

shortcut: tries one address at a time (worst case CONNECT_S per dead address), not a parallel race as in RFC 8305; race them if
CONNECT_S ever hurts."""

from __future__ import annotations

import http.client
import itertools
import socket
import urllib.request

CONNECT_S = 2.0


def ordered(infos: list) -> list:
    """getaddrinfo results with the address families interleaved, first family first."""
    v6 = [i for i in infos if i[0] == socket.AF_INET6]
    v4 = [i for i in infos if i[0] != socket.AF_INET6]
    pairs = itertools.zip_longest(v6, v4) if infos and infos[0][0] == socket.AF_INET6 else itertools.zip_longest(v4, v6)
    return [i for pair in pairs for i in pair if i]


def connect(address, timeout=None, source_address=None, *, resolve=socket.getaddrinfo, make=socket.socket):
    """Drop-in for `socket.create_connection`."""
    host, port = address
    full = timeout
    err: OSError | None = None
    for family, kind, proto, _, addr in ordered(resolve(host, port, 0, socket.SOCK_STREAM)):
        sock = make(family, kind, proto)
        try:
            sock.settimeout(min(CONNECT_S, full) if full else CONNECT_S)
            if source_address:
                sock.bind(source_address)
            sock.connect(addr)
            sock.settimeout(full)
            return sock
        except OSError as exc:
            err = exc
            sock.close()
    raise err or OSError(f"could not resolve {host}")


class _HTTPS(http.client.HTTPSConnection):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._create_connection = connect


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HTTPS, req, context=self._context)


_opener = urllib.request.build_opener(_HTTPSHandler)


def urlopen(url, data=None, timeout=15):
    return _opener.open(url, data, timeout)
