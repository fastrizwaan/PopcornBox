# api_dns.py
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""DNS-poisoning checks and DNS-over-HTTPS fetching for hosts the local resolver blocks."""

import urllib.request
import urllib.parse
import urllib.error
import socket
import ssl
import zlib
import threading
from .net_utils import _decode_chunked, _decompress_capped
from . import doh


_doh_resolve = doh.doh_resolve


# Hosts where DoH resolution already returned the same IP as the system
# resolver, i.e. DNS is not poisoned for that host.  No point retrying DoH
# for these -- they fail for a genuine server reason.
_DOH_NOT_POISONED = set()


_DOH_NOT_POISONED_LOCK = threading.Lock()


def _is_dns_poisoned(hostname):
    """Return True if the system resolver likely gives a poisoned IP or blocks the host.

    CDNs like Cloudflare, BunnyCDN and Akamai serve different IPs based on
    location, so a simple "DoH IP ≠ system IP" check would false-positive on
    almost every CDN host.  Instead, we check whether the system-resolved IP
    actually has a working TLS stack for this hostname.  A poisoned IP will
    fail the TLS handshake because the interception server does not have a
    valid certificate for the hostname — or, more commonly, it simply drops
    the connection during the handshake (the ``UNEXPECTED_EOF`` error).

    If the system resolver fails with gaierror / NXDOMAIN, but DoH can
    resolve the host, the domain is being censored/blocked by system DNS.

    A passing TLS handshake proves DNS is fine (regardless of whether the IP
    matches DoH); a failing one combined with a *different* DoH answer is a
    strong signal of poisoning.

    Caches negative results so the DoH path is never attempted for hosts
    whose DNS is clean.
    """
    with _DOH_NOT_POISONED_LOCK:
        if hostname in _DOH_NOT_POISONED:
            return False

    # Quick TLS probe to the system-resolved IP.  Use a short timeout:
    # a poisoned IP either closes the connection immediately or hangs, and
    # a healthy server completes the handshake in well under a second.
    try:
        system_ip = socket.gethostbyname(hostname)
    except Exception:
        system_ip = None

    if system_ip is None:
        # System DNS failed to resolve at all (NXDOMAIN / ISP DNS block).
        # If DoH resolves it, the domain is being censored/blocked by system DNS.
        doh_ips = _api._doh_resolve(hostname)
        return bool(doh_ips)

    tls_ok = False
    try:
        raw = socket.create_connection((system_ip, 443), timeout=3)
        try:
            ctx = _api._SSL_CONTEXT or ssl.create_default_context()
            ssock = ctx.wrap_socket(raw, server_hostname=hostname)
            ssock.close()
            tls_ok = True
        except Exception:
            raw.close()
    except Exception:
        pass

    if tls_ok:
        with _DOH_NOT_POISONED_LOCK:
            if len(_DOH_NOT_POISONED) < 2048:
                _DOH_NOT_POISONED.add(hostname)
        return False

    # TLS handshake failed.  See whether DoH gives a different IP.
    doh_ips = _api._doh_resolve(hostname)
    if not doh_ips:
        return False
    return system_ip not in doh_ips


def ascii_url(url):
    """``url`` with non-ASCII characters percent-encoded (and an IDN host
    in punycode), as an HTTP request line needs. Scraper addons hand out
    poster URLs such as ".../Andor-Season-1-–-2.jpg", which urllib
    refuses with an 'ascii' codec error. Existing %XX escapes are kept."""
    text = str(url or "")
    if text.isascii():
        return text
    try:
        parts = urllib.parse.urlsplit(text)
        netloc = parts.netloc
        host = parts.hostname or ""
        if host and not host.isascii():
            netloc = netloc.replace(host, host.encode("idna").decode("ascii"))
        keep = "/%:@!$&'()*+,;=~-._?#[]"
        return urllib.parse.urlunsplit((
            parts.scheme, netloc,
            urllib.parse.quote(parts.path, safe=keep),
            urllib.parse.quote(parts.query, safe=keep),
            urllib.parse.quote(parts.fragment, safe=keep),
        ))
    except Exception:
        return text


def _doh_fetch(url, headers=None, timeout=5.0, max_redirects=5, method="GET", data=None):
    """Fetch *url* by connecting directly to a DoH-resolved IP.

    Returns the response body bytes, or *None* on failure.  Only useful when
    ``_is_dns_poisoned()`` has confirmed the system DNS is lying.
    Follows HTTP redirects (e.g. 301/302).

    Unlike the regular urllib path, this function never falls back to the
    system (potentially poisoned) DNS resolver when DoH returns no results —
    it simply fails so the caller can try another strategy rather than
    silently connecting to a spoofed / censored IP.
    """
    current_url = ascii_url(url)
    for _ in range(max_redirects):
        parsed = urllib.parse.urlparse(current_url)
        hostname = parsed.hostname
        if not hostname:
            return None
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        doh_ips = _api._doh_resolve(hostname)
        if not doh_ips:
            # Do NOT fall back to system DNS here: if the caller is using
            # _doh_fetch it is because the system DNS is suspected to be
            # poisoned.  Using the system resolver would return the blocked IP
            # and produce the same SSL/connection error we are trying to bypass.
            return None

        redirect_url = None
        for ip in doh_ips[:3]:
            try:
                raw = socket.create_connection((ip, port), timeout=timeout)
                try:
                    ctx = _api._SSL_CONTEXT or ssl.create_default_context()
                    ssock = ctx.wrap_socket(raw, server_hostname=hostname) if parsed.scheme == "https" else raw
                except Exception:
                    raw.close()
                    continue
                try:
                    req_headers = {
                        "Host": hostname,
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                        "Accept": "*/*",
                        "Accept-Encoding": "identity",
                        "Connection": "close",
                    }
                    if headers:
                        req_headers.update(headers)
                    body_bytes = None
                    req_method = method.upper() if method else "GET"
                    if data is not None:
                        body_bytes = data.encode("utf-8") if isinstance(data, str) else data
                        req_headers["Content-Length"] = str(len(body_bytes))
                        if req_method == "GET":
                            req_method = "POST"
                    req_lines = [f"{req_method} {path} HTTP/1.1"]
                    for k, v in req_headers.items():
                        req_lines.append(f"{k}: {v}")
                    req_lines.append("\r\n")
                    ssock.sendall("\r\n".join(req_lines).encode("utf-8"))
                    if body_bytes:
                        ssock.sendall(body_bytes)

                    chunks = []
                    while True:
                        chunk = ssock.recv(16384)
                        if not chunk:
                            break
                        chunks.append(chunk)
                    resp_data = b"".join(chunks)
                finally:
                    ssock.close()

                # Separate headers from body.
                sep = resp_data.find(b"\r\n\r\n")
                if sep < 0:
                    continue
                header_block = resp_data[:sep].decode("utf-8", errors="replace")
                body = resp_data[sep + 4:]

                status_line = header_block.split("\r\n", 1)[0]
                parts = status_line.split(None, 2)
                if len(parts) < 2:
                    continue
                try:
                    status_code = int(parts[1])
                except ValueError:
                    continue

                if status_code in (301, 302, 303, 307, 308):
                    for line in header_block.split("\r\n"):
                        if line.lower().startswith("location:"):
                            loc = line.split(":", 1)[1].strip()
                            redirect_url = urllib.parse.urljoin(current_url, loc)
                            break
                    if redirect_url:
                        break

                if not (200 <= status_code < 300):
                    continue

                # Handle chunked transfer encoding.
                if "transfer-encoding: chunked" in header_block.lower():
                    body = _decode_chunked(body)
                    if body is None:
                        continue

                # Handle compression if server ignored Accept-Encoding: identity
                lower_headers = header_block.lower()
                if "content-encoding: gzip" in lower_headers:
                    try:
                        body = _decompress_capped(body, 16 + zlib.MAX_WBITS, _api._MAX_DECODED_RESPONSE_BYTES)
                    except zlib.error:
                        pass
                elif "content-encoding: deflate" in lower_headers:
                    try:
                        body = _decompress_capped(body, zlib.MAX_WBITS, _api._MAX_DECODED_RESPONSE_BYTES)
                    except zlib.error:
                        pass

                return body
            except Exception:
                continue

        if redirect_url:
            current_url = redirect_url
        else:
            break
    return None


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
