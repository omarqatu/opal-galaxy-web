"""The visitor's IP address, as far as it can be known without trusting what a client sends.

The route is: visitor -> Cloudflare -> the server's own reverse proxy (Coolify's Traefik) -> gunicorn.

1. The peer is the address that connected to *our* infrastructure. That is REMOTE_ADDR, unless
   REMOTE_ADDR is one of our own proxies (settings.TRUSTED_PROXY_NETS, private and loopback ranges by
   default). Only then is the right-most X-Forwarded-For entry used: our proxy wrote that entry itself,
   whatever the client put to its left.
2. CF-Connecting-IP is believed only when that peer is inside Cloudflare's published ranges.
   Anything else gets the peer address. A header sent straight to the origin is ignored.
"""
import ipaddress

from django.conf import settings

# https://www.cloudflare.com/ips/ (checked 4 December 2026). The list changes rarely; when it does,
# update it here. An outdated list fails safe: visitors behind a new range are seen as that Cloudflare address.
CLOUDFLARE_NETS = tuple(ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18",
    "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17",
    "162.158.0.0/15", "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32",
    "2a06:98c0::/29", "2c0f:f248::/32",
))


def _parse(value):
    try:
        ip = ipaddress.ip_address((value or "").strip())
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def _within(ip, nets):
    return any(ip.version == net.version and ip in net for net in nets)


def client_ip(request):
    """The visitor's IP as a string, or None when even REMOTE_ADDR is unusable."""
    peer = _parse(request.META.get("REMOTE_ADDR"))
    if peer is None:
        return None
    if _within(peer, settings.TRUSTED_PROXY_NETS):
        hop = _parse(request.META.get("HTTP_X_FORWARDED_FOR", "").rsplit(",", 1)[-1])
        if hop is not None:
            peer = hop
    if _within(peer, CLOUDFLARE_NETS):
        visitor = _parse(request.META.get("HTTP_CF_CONNECTING_IP"))
        if visitor is not None:
            return str(visitor)
    return str(peer)
