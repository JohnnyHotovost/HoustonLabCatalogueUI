"""Small security helpers independent of the application and database."""
import http.client
import ipaddress
import socket
from pathlib import Path
from urllib.parse import urljoin, urlsplit


class LogoFetchError(Exception):
    pass


def safe_frontend_file(root: Path, relative: str):
    root = root.resolve()
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError("Path outside frontend")
    return candidate if candidate.is_file() else None


def public_addresses(host: str, port: int):
    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(answer[4][0] for answer in answers))
        if not ips:
            raise LogoFetchError("No DNS answers")
        for ip in ips:
            address = ipaddress.ip_address(ip)
            if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
                address = address.ipv4_mapped
            if not address.is_global or address.is_multicast or address.is_reserved or address.is_loopback or address.is_link_local:
                raise LogoFetchError("Non-public address")
        return ips
    except (OSError, ValueError) as exc:
        raise LogoFetchError("Invalid DNS address") from exc


def fetch_public_url(url: str, max_bytes: int = 100_000):
    """GET public HTTP(S) only; pin the validated DNS result per connection.
    Preserve hostname for Host header and normal HTTPS certificate validation.
    Never use environment proxies or automatic redirects.
    """
    for _ in range(4):
        connection = None
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.password is not None:
                raise LogoFetchError("Unsupported URL")
            if len(url) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in url):
                raise LogoFetchError("Invalid URL")
            default_port = 443 if parsed.scheme == "https" else 80
            port = parsed.port or default_port
            if port != default_port:
                raise LogoFetchError("Unsupported port")
            host = parsed.hostname.encode("idna").decode("ascii")
            ips = public_addresses(host, port)
            cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
            connection = cls(host, port, timeout=5)
            # http.client normally resolves host again; replace the connection
            # factory so DNS rebinding cannot change the validated destination.
            connection._create_connection = lambda address, timeout, source_address: socket.create_connection((ips[0], port), timeout, source_address)
            target = parsed.path or "/"
            if parsed.query:
                target += "?" + parsed.query
            connection.request("GET", target, headers={"User-Agent": "CataloguePortal/1.0", "Accept-Encoding": "identity", "Connection": "close"})
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location:
                    raise LogoFetchError("Redirect without location")
                url = urljoin(url, location)
                continue
            if not 200 <= response.status < 300:
                raise LogoFetchError("HTTP error")
            return url, response.getheader("Content-Type", ""), response.read(max_bytes) if max_bytes else b""
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise LogoFetchError("Request failed") from exc
        finally:
            if connection is not None:
                connection.close()
    raise LogoFetchError("Too many redirects")
