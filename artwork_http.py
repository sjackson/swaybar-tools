"""Direct HTTP transport for artwork URLs supplied by media players."""

import http.client
import ipaddress
import socket
import ssl
import threading
import time
from contextlib import contextmanager
from urllib.parse import urljoin, urlsplit

DOWNLOAD_TIMEOUT = 10
MAX_REDIRECTS = 3
REDIRECTS = {301, 302, 303, 307, 308}
NAT64 = ipaddress.ip_network("64:ff9b::/96")


def public_address(text):
    address = ipaddress.ip_address(text)
    if isinstance(address, ipaddress.IPv6Address):
        if (address.scope_id or address.is_site_local or address.sixtofour
                or address.teredo or address in NAT64):
            return False
        address = address.ipv4_mapped or address
    return address.is_global and not address.is_multicast and not address.is_reserved


def time_left(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("artwork download deadline expired")
    return remaining


def connect_public(host, port, deadline):
    time_left(deadline)
    # Connect to the same numeric address we checked. Keep the original name
    # for the HTTP Host header and TLS certificate verification.
    for family, kind, proto, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        if not public_address(address[0]) or (family == socket.AF_INET6 and address[3]):
            continue
        remaining = time_left(deadline)
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(remaining)
            sock.connect(address)
            return sock
        except OSError:
            sock.close()
    raise OSError("could not connect to a public artwork address")


def shutdown(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


@contextmanager
def request(host, port, secure, target, deadline):
    with connect_public(host, port, deadline) as raw, raw.dup() as watchdog:
        # A socket timeout alone allows slow headers or a slow body to keep the
        # transfer alive. Closing both directions also interrupts TLS reads.
        timer = threading.Timer(time_left(deadline), shutdown, (watchdog,))
        timer.daemon = True
        timer.start()
        try:
            transport = raw
            if secure:
                transport = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
            with transport:
                conn = http.client.HTTPConnection(host, port)
                conn.sock = transport
                try:
                    conn.request("GET", target, headers={"Connection": "close"})
                    with conn.getresponse() as response:
                        yield response
                    time_left(deadline)
                finally:
                    conn.close()
        finally:
            timer.cancel()


@contextmanager
def open_artwork(url):
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT
    for _ in range(MAX_REDIRECTS + 1):
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None):
            raise ValueError("unsupported artwork URL")
        secure = parsed.scheme == "https"
        port = 443 if secure else 80
        if parsed.port not in (None, port):
            raise ValueError("unsupported artwork port")
        host = parsed.hostname.encode("idna").decode("ascii")
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        with request(host, port, secure, target, deadline) as response:
            if response.status == 200:
                yield response
                return
            location = response.getheader("Location")
            if response.status not in REDIRECTS or not location:
                raise OSError("artwork server did not return an image")
            redirected = urljoin(url, location)
            if secure and urlsplit(redirected).scheme != "https":
                raise ValueError("artwork cannot redirect from HTTPS to HTTP")
            url = redirected
    raise OSError("too many artwork redirects")
