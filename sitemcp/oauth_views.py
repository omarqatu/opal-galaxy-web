"""The OAuth endpoints a client talks to before it ever reaches /mcp.

Discovery is deliberately boring: two JSON documents at the paths the specification names, with an
``issuer`` that matches the URL it was fetched from. Clients find everything else from there.

The consent page is the one place a person sees. It is shown signed in, so the account that grants
access is the Wagtail account whose permissions will be used -- a token never carries more than the
user behind it already had.
"""
from __future__ import annotations

import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import oauth
from .oauth import AccessToken, AuthorizationCode, OAuthClient


def _json(payload, status=200):
    response = JsonResponse(payload, status=status, json_dumps_params={"indent": 2})
    response["Cache-Control"] = "public, max-age=300"
    return response


def _error(code: str, description: str = "", status: int = 400):
    response = JsonResponse({"error": code, "error_description": description}, status=status)
    response["Cache-Control"] = "no-store"
    return response


# ---------------------------------------------------------------- discovery
@require_GET
def protected_resource_metadata(request):
    """RFC 9728. The MCP specification makes this a MUST for every MCP server."""
    return _json({
        "resource": oauth.canonical_resource(),
        "authorization_servers": [oauth.issuer()],
        "scopes_supported": [s for s in oauth.SCOPES if s != "offline_access"],
        "bearer_methods_supported": ["header"],
        "resource_documentation": f"{oauth.issuer()}/mcp",
    })


@require_GET
def authorization_server_metadata(request):
    """RFC 8414. ``issuer`` must be identical to the one used to build this URL."""
    base = oauth.issuer()
    return _json({
        "issuer": base,
        "authorization_endpoint": f"{base}{reverse('sitemcp_oauth_authorize')}",
        "token_endpoint": f"{base}{reverse('sitemcp_oauth_token')}",
        "registration_endpoint": f"{base}{reverse('sitemcp_oauth_register')}",
        "revocation_endpoint": f"{base}{reverse('sitemcp_oauth_revoke')}",
        "scopes_supported": list(oauth.SCOPES),
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        # S256 only. "plain" is a PKCE method in name alone.
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["client_secret_post", "none"],
        "resource_indicators_supported": True,
        "authorization_response_iss_parameter_supported": True,
    })


# ---------------------------------------------------------------- registration
@csrf_exempt
@require_POST
def register(request):
    """RFC 7591 dynamic client registration.

    This is what lets Claude and ChatGPT connect without anyone copying a client id by hand. Only
    the fields we act on are read; the rest of a registration request is ignored rather than
    stored, because storing something we never check is a liability, not a feature.
    """
    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return _error("invalid_client_metadata", "The request body is not JSON.")
    if not isinstance(payload, dict):
        return _error("invalid_client_metadata", "The request body is not a JSON object.")

    uris = payload.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) for u in uris):
        return _error("invalid_redirect_uri", "redirect_uris must be a non-empty list of strings.")
    for uri in uris:
        if not _redirect_uri_acceptable(uri):
            return _error("invalid_redirect_uri",
                          f"{uri} must be https, or http on localhost.")

    # A client that asks for no authentication method, or for "none", is public and gets no secret.
    public = payload.get("token_endpoint_auth_method", "none") == "none"
    client, secret = OAuthClient.register(
        name=str(payload.get("client_name", ""))[:120], redirect_uris=uris, public=public,
        # A client may declare that it would like to publish. Declaring it grants nothing: the
        # scope is still withheld at the consent page unless the person ticks it there.
        scope=oauth.normalise_scope(payload.get("scope", ""),
                                    allowed=oauth.REQUESTABLE_SCOPES) or oauth.DEFAULT_SCOPES)

    body = {
        "client_id": client.client_id,
        "client_id_issued_at": int(client.created.timestamp()),
        "redirect_uris": client.redirect_uris,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none" if public else "client_secret_post",
        "scope": client.scope,
    }
    if secret:
        body["client_secret"] = secret
    response = JsonResponse(body, status=201)
    response["Cache-Control"] = "no-store"
    return response


def _redirect_uri_acceptable(uri: str) -> bool:
    from urllib.parse import urlparse
    parsed = urlparse(uri)
    if parsed.fragment:
        return False
    if parsed.scheme == "https":
        return True
    # Loopback over http is allowed, because a desktop client has nowhere else to listen.
    return parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")


# ---------------------------------------------------------------- authorization
@login_required
def authorize(request):
    """The consent page. Signed in, so the account granting access is the one that will be used."""
    client = OAuthClient.objects.filter(client_id=request.GET.get("client_id", "")).first()
    redirect_uri = request.GET.get("redirect_uri", "")

    # Before anything is echoed back to a redirect_uri, that redirect_uri has to be one this
    # client registered. Otherwise an error response becomes a way to send data anywhere.
    if client is None:
        return _error("invalid_client", "Unknown client_id.", status=400)
    if not client.redirect_allowed(redirect_uri):
        return _error("invalid_request", "The redirect_uri is not registered for this client.",
                      status=400)

    state = request.GET.get("state", "")
    response_type = request.GET.get("response_type", "")
    challenge = request.GET.get("code_challenge", "")
    method = request.GET.get("code_challenge_method", "")
    resource = request.GET.get("resource", "")
    # Publication is never part of what a client simply asks for. It is removed here and can only
    # come back by way of the tick box below, which the person has to find and tick themselves.
    # That is what "renewed consent" means in practice: a token issued before this phase existed
    # holds the scope string it was granted, and no scope is ever added to a token after issue.
    # The client's registered scope still bounds everything it asks for, as before. The one
    # exception is below: publication is granted by the person, not by what the client declared,
    # because MCP clients register without naming custom scopes and an unreachable capability
    # would be no capability at all.
    requested = oauth.normalise_scope(request.GET.get("scope", "") or client.scope,
                                      allowed=client.scope)
    scope = " ".join(s for s in requested.split()
                     if s not in oauth.CONSENT_ONLY_SCOPES)
    may_offer_publish = _publication_offerable(request.user)
    may_offer_unpublish = _unpublication_offerable(request.user)
    may_offer_albums = _albums_offerable(request.user)
    may_offer_album_publish = _album_publication_offerable(request.user)
    may_offer_album_unpublish = _album_unpublication_offerable(request.user)
    may_offer_feed = _feed_offerable(request.user)
    content_offer = _content_offerable(request.user)

    def refuse(code, description):
        return redirect(oauth.redirect_with(redirect_uri, error=code,
                                            error_description=description, state=state,
                                            iss=oauth.issuer()))

    if response_type != "code":
        return refuse("unsupported_response_type", "Only the authorization code flow is supported.")
    if method != "S256" or not challenge:
        return refuse("invalid_request", "PKCE with S256 is required.")
    if resource and not oauth.resource_matches(resource):
        return refuse("invalid_target", "The resource parameter does not name this server.")
    if not scope:
        return refuse("invalid_scope", "No usable scope was requested.")

    if request.method == "POST":
        if request.POST.get("decision") != "allow":
            return refuse("access_denied", "The request was declined.")
        granted = scope
        if may_offer_publish and request.POST.get("grant_publish") == "yes":
            granted = f"{granted} {oauth.PUBLISH_SCOPE}".strip()
        # Its own box, answered on its own. Ticking "publish" never implies this one.
        if may_offer_unpublish and request.POST.get("grant_unpublish") == "yes":
            granted = f"{granted} {oauth.UNPUBLISH_SCOPE}".strip()
        # Albums: three more boxes, each answered on its own, and each offered only when the
        # site has the capability on and this account could use it. Publishing an album and
        # unpublishing one also need the album box itself: an album you cannot see is not one
        # you can publish.
        albums_granted = may_offer_albums and request.POST.get("grant_albums") == "yes"
        if albums_granted:
            granted = (f"{granted} {oauth.ALBUMS_READ_SCOPE} "
                       f"{oauth.ALBUMS_WRITE_SCOPE}").strip()
        if (albums_granted and may_offer_album_publish
                and request.POST.get("grant_album_publish") == "yes"):
            granted = f"{granted} {oauth.ALBUMS_PUBLISH_SCOPE}".strip()
        if (albums_granted and may_offer_album_unpublish
                and request.POST.get("grant_album_unpublish") == "yes"):
            granted = f"{granted} {oauth.ALBUMS_UNPUBLISH_SCOPE}".strip()
        # Feed visibility: its own box, implied by none of the others.
        if may_offer_feed and request.POST.get("grant_feed") == "yes":
            granted = f"{granted} {oauth.FEED_SCOPE}".strip()
        # Content MCP: one box for reading and proposing, one each for publishing and
        # restoring. Each scope is added only if the account holds the matching role, so a
        # viewer ticking the box gets content:read and nothing more.
        content_granted = content_offer["any"] and request.POST.get("grant_content") == "yes"
        if content_granted:
            granted = f"{granted} {oauth.CONTENT_READ_SCOPE}".strip()
            if content_offer["write"]:
                granted = f"{granted} {oauth.CONTENT_WRITE_SCOPE}"
            if content_offer["publish"] and request.POST.get("grant_content_publish") == "yes":
                granted = f"{granted} {oauth.CONTENT_PUBLISH_SCOPE}"
            if content_offer["restore"] and request.POST.get("grant_content_restore") == "yes":
                granted = f"{granted} {oauth.CONTENT_RESTORE_SCOPE}"
            # Catalogue expansion: its own box, implied by none of the others (not even
            # publishing), offered only with the expansion flag on and the account's own
            # expand_catalogue permission.
            if content_offer["expand"] and request.POST.get("grant_content_expand") == "yes":
                granted = f"{granted} {oauth.CONTENT_EXPAND_SCOPE}"
        code_record, code = AuthorizationCode.issue(
            client=client, user=request.user, redirect_uri=redirect_uri,
            code_challenge=challenge, scope=granted,
            resource=resource or oauth.canonical_resource())
        client.last_used = timezone.now()
        client.save(update_fields=["last_used"])
        return redirect(oauth.redirect_with(redirect_uri, code=code, state=state,
                                            iss=oauth.issuer()))

    return render(request, "sitemcp/authorize.html", {
        "client": client,
        "scopes": [(name, oauth.SCOPES[name]) for name in scope.split()],
        "may_offer_publish": may_offer_publish,
        "publish_scope": oauth.PUBLISH_SCOPE,
        "publish_description": oauth.SCOPES[oauth.PUBLISH_SCOPE],
        "may_offer_unpublish": may_offer_unpublish,
        "unpublish_scope": oauth.UNPUBLISH_SCOPE,
        "unpublish_description": oauth.SCOPES[oauth.UNPUBLISH_SCOPE],
        "may_offer_albums": may_offer_albums,
        "may_offer_album_publish": may_offer_album_publish,
        "may_offer_album_unpublish": may_offer_album_unpublish,
        "albums_scopes": f"{oauth.ALBUMS_READ_SCOPE} {oauth.ALBUMS_WRITE_SCOPE}",
        "album_publish_scope": oauth.ALBUMS_PUBLISH_SCOPE,
        "album_unpublish_scope": oauth.ALBUMS_UNPUBLISH_SCOPE,
        "may_offer_feed": may_offer_feed,
        "feed_scope": oauth.FEED_SCOPE,
        "may_offer_content": content_offer["any"],
        "may_offer_content_publish": content_offer["publish"],
        "may_offer_content_restore": content_offer["restore"],
        "content_scopes": (f"{oauth.CONTENT_READ_SCOPE} {oauth.CONTENT_WRITE_SCOPE}"
                           if content_offer["write"] else oauth.CONTENT_READ_SCOPE),
        "content_publish_scope": oauth.CONTENT_PUBLISH_SCOPE,
        "content_restore_scope": oauth.CONTENT_RESTORE_SCOPE,
        "may_offer_content_expand": content_offer["expand"],
        "content_expand_scope": oauth.CONTENT_EXPAND_SCOPE,
        "resource": resource or oauth.canonical_resource(),
        "query": request.GET.urlencode(),
        "can_use": _summarise_permissions(request.user),
    })


def _has_any_gallery_permission(user) -> bool:
    from .views import can_approve, can_upload
    return bool(can_upload(user) or can_approve(user))


def _publication_offerable(user) -> bool:
    """Whether this consent page may offer the publication scope at all.

    Three things have to be true: the site has publication through MCP switched on, the account
    actually holds the Wagtail permission, and -- implicitly -- the person is reading this page
    while signed in as that account. Offering a tick box for a capability the account does not
    have would be theatre.
    """
    from .views import can_approve
    return bool(getattr(settings, "OPAL_MCP_PUBLICATION_ENABLED", False)
                and can_approve(user))


def _unpublication_offerable(user) -> bool:
    """Whether this consent page may offer the unpublication scope at all.

    Its own flag, asked separately from publication's. The two capabilities are turned on
    independently -- a site may well want one without the other -- so a page that offered the
    tick box on the strength of the publication flag would be offering something that is switched
    off, and a refusal at the first tool call is a worse place to learn that than this page.
    """
    from .views import can_approve
    return bool(getattr(settings, "OPAL_MCP_UNPUBLICATION_ENABLED", False)
                and can_approve(user))


def _albums_offerable(user) -> bool:
    """Album management: the site has it on, and this account can create or edit an album."""
    from . import albums
    return bool(albums.albums_mcp_enabled() and albums.may_edit_albums(user))


def _album_publication_offerable(user) -> bool:
    """Publishing albums: album management, publication through MCP, albums switched on for
    visitors (publishing is refused otherwise, so offering it would be offering a refusal), and
    an account holding Wagtail's publish right on the gallery and the approval permission."""
    from core import visibility

    from . import albums
    return bool(_albums_offerable(user)
                and getattr(settings, "OPAL_MCP_PUBLICATION_ENABLED", False)
                and visibility.albums_enabled()
                and albums.may_publish_albums(user))


def _album_unpublication_offerable(user) -> bool:
    """Unpublishing albums: its own flag, and the same publish right."""
    from . import albums
    return bool(_albums_offerable(user)
                and getattr(settings, "OPAL_MCP_UNPUBLICATION_ENABLED", False)
                and albums.may_publish_albums(user))


def _feed_offerable(user) -> bool:
    """Feed visibility: the tools are on (album management plus publication or unpublication
    through MCP) and this account holds the permission the admin requires for the field."""
    from .feed_visibility import feed_tools_enabled
    from .views import can_approve
    return bool(feed_tools_enabled() and can_approve(user))


def _content_offerable(user) -> dict:
    """Which content boxes this page may offer: the flag is on and the account holds the role.

    Offering a box for a capability the account lacks would be theatre; and holding a scope never
    grants the role, so this is about honesty on the page, not about enforcement.
    """
    from sitecontent import permissions as content
    if not content.content_enabled():
        return {"any": False, "write": False, "publish": False, "restore": False,
                "expand": False}
    return {"any": content.may_view(user), "write": content.may_propose(user),
            "publish": content.may_publish(user), "restore": content.may_restore(user),
            "expand": content.may_expand(user)}


def _summarise_permissions(user) -> list[str]:
    """What this account can actually do, so the consent page is honest about it."""
    from .views import can_approve, can_upload
    lines = []
    if can_upload(user):
        lines.append("Create upload batches and add photographs")
    if can_approve(user):
        lines.append("Publish photographs to the gallery, from the review page")
    if not lines:
        lines.append("Nothing: this account has no gallery permissions")
    return lines


# ---------------------------------------------------------------- token
@csrf_exempt
@require_POST
def token(request):
    grant = request.POST.get("grant_type", "")
    if grant == "authorization_code":
        return _token_from_code(request)
    if grant == "refresh_token":
        return _token_from_refresh(request)
    return _error("unsupported_grant_type", f"{grant or 'A grant type'} is not supported.")


def _client_from(request) -> OAuthClient | None:
    client = OAuthClient.objects.filter(client_id=request.POST.get("client_id", "")).first()
    if client is None or not client.secret_matches(request.POST.get("client_secret", "")):
        return None
    return client


def _token_from_code(request):
    client = _client_from(request)
    if client is None:
        return _error("invalid_client", "Unknown client, or the secret does not match.",
                      status=401)

    record = AuthorizationCode.objects.filter(
        code_hash=oauth.hash_token(request.POST.get("code", "")), client=client
    ).select_related("user").first()
    if record is None:
        return _error("invalid_grant", "Unknown authorization code.")

    if record.spent:
        # A replayed code means the code leaked. Everything it produced is now suspect.
        AccessToken.objects.filter(client=client, user=record.user,
                                   revoked_at__isnull=True).update(revoked_at=timezone.now())
        return _error("invalid_grant", "This code has already been used.")
    if record.expired:
        return _error("invalid_grant", "The authorization code has expired.")
    if record.redirect_uri != request.POST.get("redirect_uri", ""):
        return _error("invalid_grant", "The redirect_uri does not match the one authorized.")
    if not oauth.verify_challenge(request.POST.get("code_verifier", ""), record.code_challenge,
                                  record.code_challenge_method):
        return _error("invalid_grant", "The PKCE verifier does not match.")

    resource = request.POST.get("resource", "") or record.resource
    if not oauth.resource_matches(resource):
        return _error("invalid_target", "The resource parameter does not name this server.")

    record.used_at = timezone.now()
    record.save(update_fields=["used_at"])

    # A refresh token is always issued. Access tokens last an hour, and without a refresh the
    # person would be sent back to the consent page every hour of a working day.
    issued, access, refresh = AccessToken.issue(
        client=client, user=record.user, scope=record.scope,
        audience=oauth.canonical_resource(), with_refresh=True)
    return _token_response(issued, access, refresh)


def _token_from_refresh(request):
    client = _client_from(request)
    if client is None:
        return _error("invalid_client", "Unknown client, or the secret does not match.",
                      status=401)

    presented = request.POST.get("refresh_token", "")
    existing = AccessToken.objects.filter(refresh_hash=oauth.hash_token(presented), client=client
                                          ).select_related("user").first()
    if existing is None or existing.revoked_at is not None:
        return _error("invalid_grant", "Unknown refresh token.")
    if existing.refresh_expires and timezone.now() >= existing.refresh_expires:
        return _error("invalid_grant", "The refresh token has expired.")
    if not existing.user.is_active:
        return _error("invalid_grant", "This account is not active.")
    if not _has_any_gallery_permission(existing.user):
        # Every tool checks the account's permissions on every call, so a token minted here for
        # an account that has none would already be refused everywhere. Refusing to mint it is
        # the honest version of the same answer, and it means a withdrawn permission ends the
        # connection rather than leaving it alive and useless for another thirty days.
        return _error("invalid_grant",
                      "This account no longer has gallery permissions.")

    requested = request.POST.get("scope", "")
    # A refresh may narrow the scope but never widen it.
    scope = oauth.normalise_scope(requested, allowed=existing.scope) if requested else existing.scope
    resource = request.POST.get("resource", "") or existing.audience
    if not oauth.resource_matches(resource):
        return _error("invalid_target", "The resource parameter does not name this server.")

    # Rotation: the old pair dies with the new one's birth, as required for public clients.
    existing.revoke()
    issued, access, refresh = AccessToken.issue(
        client=client, user=existing.user, scope=scope, audience=oauth.canonical_resource())
    return _token_response(issued, access, refresh)


def _token_response(issued, access: str, refresh: str):
    body = {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": int(oauth.ACCESS_TOKEN_LIFETIME.total_seconds()),
        "scope": issued.scope,
    }
    if refresh:
        body["refresh_token"] = refresh
    response = JsonResponse(body)
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    return response


@csrf_exempt
@require_POST
def revoke(request):
    """RFC 7009. Always answers 200: whether a token existed is not the caller's business."""
    presented = request.POST.get("token", "")
    if presented:
        digest = oauth.hash_token(presented)
        AccessToken.objects.filter(access_hash=digest, revoked_at__isnull=True).update(
            revoked_at=timezone.now())
        AccessToken.objects.filter(refresh_hash=digest, revoked_at__isnull=True).update(
            revoked_at=timezone.now())
    response = HttpResponse(status=200)
    response["Cache-Control"] = "no-store"
    return response
