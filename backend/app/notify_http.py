"""Single-hop POST using a verified numeric peer, no ambient proxies or redirects."""

from concurrent.futures import ThreadPoolExecutor
import http.client
import ipaddress
import socket
import ssl
from threading import Timer, BoundedSemaphore
from urllib.parse import urlsplit

_dns = ThreadPoolExecutor(max_workers=4, thread_name_prefix="notify-dns")
_slots = BoundedSemaphore(4)


def resolve(host, port):
    if not _slots.acquire(blocking=False):
        raise TimeoutError()
    future = _dns.submit(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    future.add_done_callback(lambda _: _slots.release())
    return future.result(timeout=3)


class Blocked(ValueError):
    pass


def target(url, config):
    if (
        not url.isascii()
        or any(ord(c) < 33 or ord(c) == 127 for c in url)
        or "\\" in url
    ):
        raise Blocked()
    parsed = urlsplit(url)
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.fragment
        or "%" in parsed.hostname
        or parsed.port == 0
        or parsed.scheme not in ("http", "https")
        or (
            config.environment.strip().lower() == "production"
            and parsed.scheme != "https"
        )
    ):
        raise Blocked()
    return parsed


def checked(value, config):
    ip = ipaddress.ip_address(value)
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    # Never allow cloud service endpoints, transition mechanisms or scope IDs.
    if (
        ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or str(ip) in {"168.63.129.16", "100.100.100.200", "fd00:ec2::254"}
        or (
            ip.version == 6
            and (ip.sixtofour or ip.teredo or ip.is_reserved or ip.is_site_local)
        )
    ):
        raise Blocked()
    if not ip.is_global and not any(
        ip in ipaddress.ip_network(c) for c in config.notify_allow_cidrs
    ):
        raise Blocked()
    return ip


def connect(parsed, config):
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    records = resolve(host, port)
    for _, _, _, _, address in records:
        checked(address[0], config)
    family, kind, proto, _, address = records[0]
    sock = socket.socket(family, kind, proto)
    try:
        sock.settimeout(4)
        sock.connect(address)
        peer = sock.getpeername()
        if checked(peer[0], config) != checked(address[0], config) or peer[1] != port:
            raise Blocked()
        if parsed.scheme == "https":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        return sock
    except Exception:
        sock.close()
        raise


def interrupt(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def post(url, body, headers, config):
    parsed = target(url, config)
    connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=4)
    connection.auto_open = 0
    connection.sock = connect(parsed, config)
    timer = Timer(6, interrupt, args=(connection.sock,))
    timer.start()
    try:
        path = (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")
        connection.request(
            "POST",
            path,
            body,
            {
                "Host": parsed.netloc,
                "Content-Type": "application/json",
                "Connection": "close",
                **headers,
            },
        )
        with connection.getresponse() as response:
            # Never read, follow or log an untrusted response body.
            return response.status, response.getheader("Retry-After")
    finally:
        timer.cancel()
        connection.close()
