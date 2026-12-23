"""Fetching one photograph from a URL an MCP client supplied.

This is the only place in the project that makes an outbound request to an address something else
chose, so every rule about that lives here rather than being spread across the caller.

The shape of the risk: a client hands us a URL and we fetch it with the server's own network
position. Without constraints that is a request forgery primitive -- the server would happily
read `http://169.254.169.254/`, `http://localhost:5432/` or anything else inside the network it
sits in, and hand the result back. So:

* **An allowlist of hosts, and nothing else.** Not a pattern, not "anything https". A host that is
  not listed is refused before DNS is touched. The list is configuration, because the host a client
  actually uses is its business and may change, and because an empty list means the capability is
  simply off.
* **Every resolved address must be public.** A listed host that resolves into private space is
  refused: an allowlist entry is not a promise about where the name points today.
* **Redirects are followed by hand, at most twice, each hop re-checked from scratch.** Letting the
  HTTP library follow them would mean the allowlist applied to the first URL only, which is the
  same as not having one.
* **Bounded in time and in bytes**, streamed and abandoned the moment it is over the limit, so a
  URL that serves an endless response cannot fill the disk or hold a worker.
* **Nothing about the URL is logged or returned.** A signed download URL is a credential for as
  long as it lives. The one thing that does come back on refusal is the *host*, because a bare
  hostname is not a secret and it is exactly what someone needs to decide whether to allow it.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

from django.conf import settings

#: Connect, then read. A download that stalls must not hold a gunicorn worker indefinitely.
CONNECT_TIMEOUT = 5
READ_TIMEOUT = 20

#: How many redirects to follow. Two is enough for a storage service that redirects to a CDN.
MAX_REDIRECTS = 2

#: Read in chunks so the size limit is enforced while reading rather than after it.
CHUNK = 64 * 1024


class FetchRefused(Exception):
    """The URL was refused before anything was downloaded. Safe to show to the caller."""


class FetchFailed(Exception):
    """The download was attempted and did not produce a usable file."""


def allowed_hosts() -> list[str]:
    """The hosts a client may hand us a URL on.

    Deliberately empty by default. The host ChatGPT serves attachment downloads from is not
    documented, so guessing one here would bake a guess into the code and look like knowledge. The
    first acceptance test against a real client reports the host it was given, and that host is
    what goes into the setting.
    """
    raw = getattr(settings, "OPAL_MCP_ATTACHMENT_HOSTS", "") or ""
    return [h.strip().lower() for h in raw.split(",") if h.strip()]


def host_allowed(host: str) -> bool:
    """Exact host, or any subdomain of an entry written with a leading dot."""
    host = (host or "").lower()
    if not host:
        return False
    for entry in allowed_hosts():
        if entry.startswith("."):
            if host == entry[1:] or host.endswith(entry):
                return True
        elif host == entry:
            return True
    return False


def _public_address(host: str) -> None:
    """Refuse a host that resolves anywhere but public space.

    This closes the gap between "the name is allowed" and "the name points somewhere safe". It is
    checked before each request, including after a redirect.

    It does not close the DNS rebinding window -- the name could resolve differently between this
    check and the connection. Pinning the connection to the address checked here would close it,
    and is the right thing to do if this ever takes a host that is not already trusted. With an
    allowlist of hosts that are trusted to begin with, the remaining window buys an attacker only
    a host they already control.
    """
    try:
        resolved = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise FetchRefused(f"The host {host} could not be resolved.") from None
    if not resolved:
        raise FetchRefused(f"The host {host} could not be resolved.")
    for entry in resolved:
        address = ipaddress.ip_address(entry[4][0])
        if not address.is_global or address.is_multicast:
            # Named, not described: saying which address it resolved to would turn this into a
            # way to map the inside of the network.
            raise FetchRefused(f"The host {host} does not resolve to a public address.")


def _check(url: str) -> str:
    """Validate one URL and return its host. Raises FetchRefused with nothing secret in it."""
    parsed = urlparse(url or "")
    if parsed.scheme != "https":
        raise FetchRefused("Only https URLs are accepted.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise FetchRefused("The URL has no host.")
    if parsed.port not in (None, 443):
        raise FetchRefused("Only port 443 is accepted.")
    if not host_allowed(host):
        raise FetchRefused(
            f"The host {host} is not allowed. Add it to OPAL_MCP_ATTACHMENT_HOSTS if this is "
            "where the client serves its attachments from.")
    _public_address(host)
    return host


def fetch_image(url: str, *, max_bytes: int) -> tuple[bytes, str]:
    """Download one image. Returns its bytes and the content type the server declared.

    Raises FetchRefused for anything rejected before or between requests, and FetchFailed for a
    download that went wrong. Neither carries the URL.
    """
    import requests

    current, seen = url, 0
    while True:
        host = _check(current)
        try:
            response = requests.get(
                current, stream=True, allow_redirects=False,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                # A generic client name. The site's own identity, the user's, and anything about
                # the batch stay out of a request to someone else's server.
                headers={"Accept": "image/*", "User-Agent": "opal-galaxy-site"})
        except requests.Timeout:
            raise FetchFailed(f"The download from {host} timed out.") from None
        except requests.RequestException:
            raise FetchFailed(f"The download from {host} failed.") from None

        with response:
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location", "")
                seen += 1
                if seen > MAX_REDIRECTS:
                    raise FetchRefused("The download redirected too many times.")
                if not location:
                    raise FetchFailed(f"The server at {host} redirected without a destination.")
                # Re-checked from the top on the next pass, allowlist included. A relative
                # Location is resolved against the URL it came from.
                from urllib.parse import urljoin
                current = urljoin(current, location)
                continue

            if response.status_code != 200:
                raise FetchFailed(
                    f"The server at {host} answered {response.status_code}.")

            declared = (response.headers.get("Content-Type", "") or "").split(";")[0].strip()
            length = response.headers.get("Content-Length", "")
            if length.isdigit() and int(length) > max_bytes:
                raise FetchRefused(
                    f"The file is larger than {max_bytes // (1024 * 1024)} MB.")

            data = bytearray()
            for chunk in response.iter_content(CHUNK):
                data.extend(chunk)
                if len(data) > max_bytes:
                    # Abandoned mid-stream rather than read and then measured.
                    raise FetchRefused(
                        f"The file is larger than {max_bytes // (1024 * 1024)} MB.")
            if not data:
                raise FetchFailed(f"The server at {host} returned an empty file.")
            return bytes(data), declared
