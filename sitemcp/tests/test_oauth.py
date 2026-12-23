"""OAuth 2.1: discovery, registration, PKCE, audience binding, rotation."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlencode, urlparse

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sitemcp import oauth
from sitemcp.oauth import AccessToken, AuthorizationCode, OAuthClient
from sitemcp.tests.test_batches import BatchTestCase

BASE = "https://new.opal-galaxy.com"


def verifier_and_challenge() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"])
class DiscoveryTests(TestCase):
    def test_protected_resource_metadata_is_served_at_the_required_path(self):
        """RFC 9728, and a MUST in the MCP specification."""
        response = self.client.get("/.well-known/oauth-protected-resource")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["resource"], f"{BASE}/mcp")
        self.assertEqual(body["authorization_servers"], [BASE])

    def test_the_path_suffixed_form_is_served_too(self):
        """Clients try /.well-known/oauth-protected-resource/<mcp-path> before the root form."""
        response = self.client.get("/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["resource"], f"{BASE}/mcp")

    def test_authorization_server_metadata_issuer_matches_its_own_url(self):
        """The issuer must be identical to the one used to build the well-known URL, or a client
        rejects the document."""
        response = self.client.get("/.well-known/oauth-authorization-server")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["issuer"], BASE)
        self.assertTrue(body["authorization_endpoint"].startswith(BASE))
        self.assertTrue(body["token_endpoint"].startswith(BASE))

    def test_only_s256_pkce_is_advertised(self):
        """'plain' is a PKCE method in name alone."""
        body = self.client.get("/.well-known/oauth-authorization-server").json()
        self.assertEqual(body["code_challenge_methods_supported"], ["S256"])

    def test_resource_indicators_are_advertised(self):
        body = self.client.get("/.well-known/oauth-authorization-server").json()
        self.assertTrue(body["resource_indicators_supported"])

    def test_offline_access_is_not_offered_as_a_resource_scope(self):
        """The specification says a resource server SHOULD NOT list it in scopes_supported."""
        body = self.client.get("/.well-known/oauth-protected-resource").json()
        self.assertNotIn("offline_access", body["scopes_supported"])


@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"])
class ResourceMatchingTests(TestCase):
    """The audience check is the one that stops a token for another server working here."""

    def test_the_canonical_resource_has_no_trailing_slash(self):
        self.assertEqual(oauth.canonical_resource(), f"{BASE}/mcp")

    def test_a_trailing_slash_and_host_case_do_not_change_the_meaning(self):
        self.assertTrue(oauth.resource_matches(f"{BASE}/mcp/"))
        self.assertTrue(oauth.resource_matches(f"{BASE}/mcp".replace("new.", "NEW.")))

    def test_another_server_never_matches(self):
        for other in ("https://evil.example.com/mcp", f"{BASE}/mcp/../other",
                      "http://new.opal-galaxy.com/mcp", f"{BASE}/other", "", f"{BASE}/mcp#x"):
            self.assertFalse(oauth.resource_matches(other), other)


@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"])
class RegistrationTests(TestCase):
    def register(self, **overrides):
        payload = {"client_name": "Claude", "redirect_uris": [
            "https://claude.ai/api/mcp/auth_callback"], **overrides}
        return self.client.post("/mcp/register/", data=json.dumps(payload),
                                content_type="application/json")

    def test_a_client_can_register_itself(self):
        """This is what lets Claude and ChatGPT connect with nobody copying an id by hand."""
        response = self.register()
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertTrue(body["client_id"])
        self.assertEqual(body["redirect_uris"], ["https://claude.ai/api/mcp/auth_callback"])
        self.assertEqual(body["token_endpoint_auth_method"], "none")
        self.assertNotIn("client_secret", body)       # public client

    def test_a_confidential_client_gets_a_secret_once(self):
        response = self.register(token_endpoint_auth_method="client_secret_post")
        body = response.json()
        self.assertTrue(body["client_secret"])
        client = OAuthClient.objects.get(client_id=body["client_id"])
        self.assertNotEqual(client.client_secret_hash, body["client_secret"])
        self.assertTrue(client.secret_matches(body["client_secret"]))

    def test_a_non_https_redirect_is_refused(self):
        response = self.register(redirect_uris=["http://evil.example.com/callback"])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_redirect_uri")

    def test_loopback_http_is_allowed_for_desktop_clients(self):
        for uri in ("http://localhost:33418/callback", "http://127.0.0.1:7777/cb"):
            self.assertEqual(self.register(redirect_uris=[uri]).status_code, 201, uri)

    def test_a_redirect_with_a_fragment_is_refused(self):
        self.assertEqual(self.register(
            redirect_uris=["https://example.com/cb#x"]).status_code, 400)

    def test_registration_without_redirect_uris_is_refused(self):
        for value in ([], "a string", None, [1, 2]):
            self.assertEqual(self.register(redirect_uris=value).status_code, 400, value)

    def test_a_body_that_is_not_json_is_refused(self):
        response = self.client.post("/mcp/register/", data=b"not json",
                                    content_type="application/json")
        self.assertEqual(response.status_code, 400)


@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"])
class AuthorizationCodeFlowTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.redirect_uri = "https://claude.ai/api/mcp/auth_callback"
        self.oauth_client, _ = OAuthClient.register(
            name="Claude", redirect_uris=[self.redirect_uri], public=True)
        self.verifier, self.challenge = verifier_and_challenge()

    def authorize_query(self, **overrides):
        query = {"response_type": "code", "client_id": self.oauth_client.client_id,
                 "redirect_uri": self.redirect_uri, "code_challenge": self.challenge,
                 "code_challenge_method": "S256", "state": "xyz",
                 "resource": f"{BASE}/mcp", "scope": "gallery:read gallery:write"}
        query.update(overrides)
        return {k: v for k, v in query.items() if v is not None}

    def grant(self, **overrides):
        self.client.force_login(self.uploader)
        query = self.authorize_query(**overrides)
        return self.client.post(
            reverse("sitemcp_oauth_authorize") + "?" + urlencode(query), {"decision": "allow"})

    def code_from(self, response) -> str:
        return parse_qs(urlparse(response["Location"]).query)["code"][0]

    def exchange(self, code, **overrides):
        data = {"grant_type": "authorization_code", "code": code,
                "redirect_uri": self.redirect_uri,
                "client_id": self.oauth_client.client_id,
                "code_verifier": self.verifier, "resource": f"{BASE}/mcp"}
        data.update(overrides)
        return self.client.post("/mcp/token/", {k: v for k, v in data.items() if v is not None})

    # ------------------------------------------------------------ happy path
    def test_the_full_flow_issues_a_usable_token(self):
        response = self.grant()
        self.assertEqual(response.status_code, 302)
        exchanged = self.exchange(self.code_from(response))
        self.assertEqual(exchanged.status_code, 200, exchanged.content)
        body = exchanged.json()
        self.assertEqual(body["token_type"], "Bearer")
        self.assertTrue(body["access_token"])
        self.assertTrue(body["refresh_token"])
        self.assertEqual(body["expires_in"], 3600)

    def test_the_issuer_is_returned_in_the_redirect(self):
        """RFC 9207, so a client can tell which server answered."""
        response = self.grant()
        query = parse_qs(urlparse(response["Location"]).query)
        self.assertEqual(query["iss"], [BASE])
        self.assertEqual(query["state"], ["xyz"])

    def test_the_token_is_bound_to_this_server_as_its_audience(self):
        self.exchange(self.code_from(self.grant()))
        token = AccessToken.objects.get()
        self.assertEqual(token.audience, f"{BASE}/mcp")

    def test_tokens_are_stored_hashed(self):
        body = self.exchange(self.code_from(self.grant())).json()
        token = AccessToken.objects.get()
        self.assertNotEqual(token.access_hash, body["access_token"])
        self.assertNotEqual(token.refresh_hash, body["refresh_token"])
        self.assertEqual(token.access_hash, oauth.hash_token(body["access_token"]))

    # ------------------------------------------------------------ PKCE
    def test_a_wrong_verifier_is_refused(self):
        code = self.code_from(self.grant())
        response = self.exchange(code, code_verifier=secrets.token_urlsafe(48))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_grant")
        self.assertEqual(AccessToken.objects.count(), 0)

    def test_a_missing_verifier_is_refused(self):
        response = self.exchange(self.code_from(self.grant()), code_verifier="")
        self.assertEqual(response.status_code, 400)

    def test_authorization_without_pkce_is_refused(self):
        self.client.force_login(self.uploader)
        response = self.client.get(reverse("sitemcp_oauth_authorize") + "?" + urlencode(
            self.authorize_query(code_challenge="", code_challenge_method="")))
        self.assertEqual(response.status_code, 302)
        self.assertIn("error=invalid_request", response["Location"])

    def test_plain_pkce_is_refused(self):
        self.client.force_login(self.uploader)
        response = self.client.get(reverse("sitemcp_oauth_authorize") + "?" + urlencode(
            self.authorize_query(code_challenge_method="plain")))
        self.assertIn("error=invalid_request", response["Location"])

    # ------------------------------------------------------------ codes
    def test_a_code_cannot_be_used_twice(self):
        code = self.code_from(self.grant())
        self.assertEqual(self.exchange(code).status_code, 200)
        second = self.exchange(code)
        self.assertEqual(second.status_code, 400)
        self.assertEqual(second.json()["error"], "invalid_grant")

    def test_replaying_a_code_revokes_what_it_produced(self):
        """A replayed code means the code leaked, so the tokens from it are suspect."""
        code = self.code_from(self.grant())
        self.exchange(code)
        self.assertTrue(AccessToken.objects.get().active)
        self.exchange(code)
        self.assertFalse(AccessToken.objects.get().active)

    def test_an_expired_code_is_refused(self):
        code = self.code_from(self.grant())
        AuthorizationCode.objects.update(expires=timezone.now() - timezone.timedelta(seconds=1))
        self.assertEqual(self.exchange(code).status_code, 400)

    def test_a_different_redirect_uri_at_exchange_is_refused(self):
        code = self.code_from(self.grant())
        response = self.exchange(code, redirect_uri="https://claude.ai/other")
        self.assertEqual(response.status_code, 400)

    def test_another_client_cannot_redeem_the_code(self):
        other, _ = OAuthClient.register(name="Other", redirect_uris=[self.redirect_uri])
        code = self.code_from(self.grant())
        response = self.exchange(code, client_id=other.client_id)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(AccessToken.objects.count(), 0)

    # ------------------------------------------------------------ redirect safety
    def test_an_unregistered_redirect_uri_is_refused_without_redirecting_to_it(self):
        """Echoing an error to an unvetted redirect_uri is how it becomes an open redirect."""
        self.client.force_login(self.uploader)
        response = self.client.get(reverse("sitemcp_oauth_authorize") + "?" + urlencode(
            self.authorize_query(redirect_uri="https://evil.example.com/steal")))
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("Location", response)

    def test_an_unknown_client_is_refused_without_redirecting(self):
        self.client.force_login(self.uploader)
        response = self.client.get(reverse("sitemcp_oauth_authorize") + "?" + urlencode(
            self.authorize_query(client_id="not-a-client")))
        self.assertEqual(response.status_code, 400)

    def test_declining_sends_access_denied_and_issues_nothing(self):
        self.client.force_login(self.uploader)
        response = self.client.post(
            reverse("sitemcp_oauth_authorize") + "?" + urlencode(self.authorize_query()),
            {"decision": "deny"})
        self.assertIn("error=access_denied", response["Location"])
        self.assertEqual(AuthorizationCode.objects.count(), 0)

    def test_the_consent_page_requires_signing_in(self):
        response = self.client.get(reverse("sitemcp_oauth_authorize") + "?" + urlencode(
            self.authorize_query()))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login/", response["Location"])

    def test_the_consent_page_says_it_cannot_publish(self):
        self.client.force_login(self.approver)
        response = self.client.get(reverse("sitemcp_oauth_authorize") + "?" + urlencode(
            self.authorize_query()))
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"cannot publish anything", response.content)

    # ------------------------------------------------------------ resource indicators
    def test_a_resource_naming_another_server_is_refused_at_authorization(self):
        self.client.force_login(self.uploader)
        response = self.client.get(reverse("sitemcp_oauth_authorize") + "?" + urlencode(
            self.authorize_query(resource="https://evil.example.com/mcp")))
        self.assertIn("error=invalid_target", response["Location"])

    def test_a_resource_naming_another_server_is_refused_at_exchange(self):
        code = self.code_from(self.grant())
        response = self.exchange(code, resource="https://evil.example.com/mcp")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_target")

    # ------------------------------------------------------------ refresh
    def test_a_refresh_token_issues_a_new_pair_and_retires_the_old(self):
        body = self.exchange(self.code_from(self.grant())).json()
        refreshed = self.client.post("/mcp/token/", {
            "grant_type": "refresh_token", "refresh_token": body["refresh_token"],
            "client_id": self.oauth_client.client_id})
        self.assertEqual(refreshed.status_code, 200)
        new = refreshed.json()
        self.assertNotEqual(new["access_token"], body["access_token"])
        self.assertNotEqual(new["refresh_token"], body["refresh_token"])

    def test_a_used_refresh_token_stops_working(self):
        """Rotation: the specification requires it for public clients."""
        body = self.exchange(self.code_from(self.grant())).json()
        self.client.post("/mcp/token/", {"grant_type": "refresh_token",
                                         "refresh_token": body["refresh_token"],
                                         "client_id": self.oauth_client.client_id})
        again = self.client.post("/mcp/token/", {"grant_type": "refresh_token",
                                                 "refresh_token": body["refresh_token"],
                                                 "client_id": self.oauth_client.client_id})
        self.assertEqual(again.status_code, 400)

    def test_a_refresh_cannot_widen_the_scope(self):
        self.client.force_login(self.uploader)
        response = self.client.post(
            reverse("sitemcp_oauth_authorize") + "?" + urlencode(
                self.authorize_query(scope="gallery:read")),
            {"decision": "allow"})
        body = self.exchange(self.code_from(response)).json()
        self.assertEqual(body["scope"], "gallery:read")
        refreshed = self.client.post("/mcp/token/", {
            "grant_type": "refresh_token", "refresh_token": body["refresh_token"],
            "client_id": self.oauth_client.client_id,
            "scope": "gallery:read gallery:write"}).json()
        self.assertEqual(refreshed["scope"], "gallery:read")

    # ------------------------------------------------------------ revocation
    def test_a_revoked_token_stops_authenticating(self):
        body = self.exchange(self.code_from(self.grant())).json()
        token, error = oauth.authenticate(f"Bearer {body['access_token']}")
        self.assertIsNotNone(token)
        self.client.post("/mcp/revoke/", {"token": body["access_token"]})
        token, error = oauth.authenticate(f"Bearer {body['access_token']}")
        self.assertIsNone(token)

    def test_revocation_does_not_reveal_whether_a_token_existed(self):
        self.assertEqual(self.client.post("/mcp/revoke/",
                                          {"token": "never-existed"}).status_code, 200)

    # ------------------------------------------------------------ authenticate()
    def test_a_token_whose_audience_is_another_server_is_refused(self):
        """Even one we issued ourselves. The audience check is unconditional."""
        self.exchange(self.code_from(self.grant()))
        AccessToken.objects.update(audience="https://evil.example.com/mcp")
        token = AccessToken.objects.get()
        raw = "irrelevant"
        AccessToken.objects.update(access_hash=oauth.hash_token(raw))
        resolved, error = oauth.authenticate(f"Bearer {raw}")
        self.assertIsNone(resolved)
        self.assertEqual(error, "invalid_token")

    def test_an_expired_token_is_refused(self):
        body = self.exchange(self.code_from(self.grant())).json()
        AccessToken.objects.update(expires=timezone.now() - timezone.timedelta(seconds=1))
        resolved, _ = oauth.authenticate(f"Bearer {body['access_token']}")
        self.assertIsNone(resolved)

    def test_a_token_belonging_to_a_deactivated_user_is_refused(self):
        body = self.exchange(self.code_from(self.grant())).json()
        self.uploader.is_active = False
        self.uploader.save(update_fields=["is_active"])
        resolved, _ = oauth.authenticate(f"Bearer {body['access_token']}")
        self.assertIsNone(resolved)

    def test_malformed_authorization_headers_are_refused(self):
        for header in ("", "Basic abc", "Bearer", "bearer", "Token abc"):
            resolved, _ = oauth.authenticate(header)
            self.assertIsNone(resolved, header)


@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"])
class PermissionChangeTests(BatchTestCase):
    """A token is a key to an account, not a snapshot of what that account could do.

    Permissions are read at the moment a tool runs, so taking someone's rights away takes effect
    on their next call rather than whenever their token happens to expire.
    """

    def setUp(self):
        super().setUp()
        self.oauth_client, _ = OAuthClient.register(
            name="Claude", redirect_uris=["https://claude.ai/api/mcp/auth_callback"])
        _t, self.access, _r = AccessToken.issue(
            client=self.oauth_client, user=self.approver,
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")

    def call(self, name, arguments=None):
        response = self.client.post(
            "/mcp", data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                     "params": {"name": name, "arguments": arguments or {}}}),
            content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.access}")
        return response

    def test_losing_a_permission_takes_effect_on_the_next_call(self):
        self.assertFalse(self.call("opal_gallery_create_batch").json()["result"].get("isError"))
        self.approver.groups.clear()
        self.approver.user_permissions.clear()
        result = self.call("opal_gallery_create_batch").json()["result"]
        self.assertTrue(result["isError"])
        self.assertIn("cannot upload", result["content"][0]["text"])

    def test_deactivating_an_account_stops_its_token_at_once(self):
        self.approver.is_active = False
        self.approver.save(update_fields=["is_active"])
        self.assertEqual(self.call("opal_gallery_categories").status_code, 401)

    def test_a_token_never_carries_more_than_the_account_behind_it(self):
        """The uploader cannot publish through the page, and no token changes that."""
        _t, access, _r = AccessToken.issue(
            client=self.oauth_client, user=self.uploader,
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")
        response = self.client.post(
            "/mcp", data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                     "params": {"name": "opal_gallery_review",
                                                "arguments": {"batch_id": str(self.batch.uuid)}}}),
            content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {access}")
        self.assertFalse(response.json()["result"]["structuredContent"]["caller_may_publish"])


@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"])
class OriginAndTransportTests(BatchTestCase):
    """Checks that belong to the endpoint rather than to the token."""

    def setUp(self):
        super().setUp()
        self.oauth_client, _ = OAuthClient.register(
            name="Claude", redirect_uris=["https://claude.ai/api/mcp/auth_callback"])
        _t, self.access, _r = AccessToken.issue(
            client=self.oauth_client, user=self.uploader, scope="gallery:read",
            audience=f"{BASE}/mcp")

    def test_a_token_in_the_query_string_is_not_accepted(self):
        """The specification forbids it, and query strings end up in logs and history."""
        response = self.client.post(f"/mcp?access_token={self.access}",
                                    data=json.dumps({"jsonrpc": "2.0", "id": 1,
                                                     "method": "tools/list"}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 401)

    def test_a_cross_origin_browser_post_cannot_use_a_session(self):
        """The endpoint authenticates by bearer token only. A cookie from a logged-in admin in
        another tab must not be enough, or any website could drive it."""
        self.client.force_login(self.approver)
        response = self.client.post("/mcp", data=json.dumps({"jsonrpc": "2.0", "id": 1,
                                                             "method": "tools/list"}),
                                    content_type="application/json",
                                    HTTP_ORIGIN="https://evil.example.com")
        self.assertEqual(response.status_code, 401)

    def test_the_metadata_documents_do_not_vary_by_origin(self):
        first = self.client.get("/.well-known/oauth-protected-resource").json()
        second = self.client.get("/.well-known/oauth-protected-resource",
                                 HTTP_ORIGIN="https://evil.example.com").json()
        self.assertEqual(first, second)

    def test_expiry_is_an_hour_and_refresh_is_thirty_days(self):
        from sitemcp import oauth as oauth_module
        self.assertEqual(oauth_module.ACCESS_TOKEN_LIFETIME.total_seconds(), 3600)
        self.assertEqual(oauth_module.REFRESH_TOKEN_LIFETIME.days, 30)
        self.assertEqual(oauth_module.AUTHORIZATION_CODE_LIFETIME.total_seconds(), 300)


class IssuerConfigurationTests(TestCase):
    """SITE_BASE_URL is the OAuth issuer and the base of the canonical resource. If it is unset
    or wrong, discovery fails and every token's audience stops matching -- quietly, as a 401 on
    an endpoint that otherwise looks fine. Worth asserting rather than discovering on staging."""

    @override_settings(SITE_BASE_URL="")
    def test_an_unset_issuer_matches_nothing(self):
        self.assertFalse(oauth.resource_matches("https://new.opal-galaxy.com/mcp"))
        self.assertFalse(oauth.resource_matches("/mcp"))

    @override_settings(SITE_BASE_URL="https://new.opal-galaxy.com/")
    def test_a_trailing_slash_in_the_setting_does_not_change_the_resource(self):
        self.assertEqual(oauth.canonical_resource(), "https://new.opal-galaxy.com/mcp")
        self.assertTrue(oauth.resource_matches("https://new.opal-galaxy.com/mcp"))

    @override_settings(SITE_BASE_URL="https://new.opal-galaxy.com")
    def test_a_token_for_one_issuer_does_not_work_under_another(self):
        from sitemcp.oauth import AccessToken, OAuthClient
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_user("issuer-test", password="x" * 14)
        client, _ = OAuthClient.register(name="c", redirect_uris=["https://x/cb"])
        _t, access, _r = AccessToken.issue(client=client, user=user, scope="gallery:read",
                                           audience="https://new.opal-galaxy.com/mcp")
        self.assertIsNotNone(oauth.authenticate(f"Bearer {access}")[0])
        with override_settings(SITE_BASE_URL="https://somewhere-else.example.com"):
            self.assertIsNone(oauth.authenticate(f"Bearer {access}")[0])


@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"])
class PublicationScopeTests(BatchTestCase):
    """gallery:publish is the one scope nothing hands out by itself.

    Phase 2 added a capability with a public consequence, and the rule the spec sets for it is
    that no token issued before it existed may quietly acquire it. Scopes are stored per token and
    nothing adds to a token after issue, so the whole of that rule reduces to: the authorization
    endpoint must not put gallery:publish into a grant unless the person ticked the box asking for
    it, on a page that only offers the box when the account could actually use it.
    """

    def setUp(self):
        super().setUp()
        self.redirect_uri = "https://claude.ai/api/mcp/auth_callback"
        self.oauth_client, _ = OAuthClient.register(
            name="Claude", redirect_uris=[self.redirect_uri], public=True,
            scope=oauth.REQUESTABLE_SCOPES)
        self.verifier, self.challenge = verifier_and_challenge()

    def query(self, **overrides):
        values = {"response_type": "code", "client_id": self.oauth_client.client_id,
                  "redirect_uri": self.redirect_uri, "code_challenge": self.challenge,
                  "code_challenge_method": "S256", "state": "xyz",
                  "resource": f"{BASE}/mcp", "scope": oauth.REQUESTABLE_SCOPES}
        values.update(overrides)
        return reverse("sitemcp_oauth_authorize") + "?" + urlencode(values)

    def granted_scope(self, user, data, **overrides):
        self.client.force_login(user)
        response = self.client.post(self.query(**overrides), data)
        self.assertEqual(response.status_code, 302, response.content)
        code = parse_qs(urlparse(response["Location"]).query)["code"][0]
        return AuthorizationCode.objects.get(code_hash=oauth.hash_token(code)).scope

    def test_the_scope_is_advertised(self):
        body = self.client.get("/.well-known/oauth-protected-resource").json()
        self.assertIn("gallery:publish", body["scopes_supported"])

    def test_it_is_not_in_the_default_scopes(self):
        self.assertNotIn("gallery:publish", oauth.DEFAULT_SCOPES)
        client, _secret = OAuthClient.register(name="Anything",
                                               redirect_uris=[self.redirect_uri])
        self.assertNotIn("gallery:publish", client.scope)

    def test_a_client_registering_for_it_still_has_to_be_granted_it(self):
        response = self.client.post(
            "/mcp/register/",
            data=json.dumps({"client_name": "Claude", "redirect_uris": [self.redirect_uri],
                             "scope": oauth.REQUESTABLE_SCOPES}),
            content_type="application/json")
        self.assertEqual(response.status_code, 201)
        self.assertIn("gallery:publish", response.json()["scope"])

    @override_settings(OPAL_MCP_PUBLICATION_ENABLED=True)
    def test_asking_for_it_without_ticking_the_box_does_not_grant_it(self):
        scope = self.granted_scope(self.approver, {"decision": "allow"})
        self.assertIn("gallery:read", scope)
        self.assertNotIn("gallery:publish", scope)

    @override_settings(OPAL_MCP_PUBLICATION_ENABLED=True)
    def test_ticking_the_box_grants_it(self):
        scope = self.granted_scope(self.approver,
                                   {"decision": "allow", "grant_publish": "yes"})
        self.assertIn("gallery:publish", scope)

    @override_settings(OPAL_MCP_PUBLICATION_ENABLED=True)
    def test_an_account_without_the_wagtail_permission_is_not_offered_the_box(self):
        self.client.force_login(self.uploader)
        page = self.client.get(self.query())
        self.assertNotContains(page, 'name="grant_publish"')
        scope = self.granted_scope(self.uploader,
                                   {"decision": "allow", "grant_publish": "yes"})
        self.assertNotIn("gallery:publish", scope)

    @override_settings(OPAL_MCP_PUBLICATION_ENABLED=False)
    def test_with_publication_switched_off_the_box_is_not_offered_or_honoured(self):
        self.client.force_login(self.approver)
        page = self.client.get(self.query())
        self.assertNotContains(page, 'name="grant_publish"')
        self.assertContains(page, "It cannot publish anything")
        scope = self.granted_scope(self.approver,
                                   {"decision": "allow", "grant_publish": "yes"})
        self.assertNotIn("gallery:publish", scope)

    @override_settings(OPAL_MCP_PUBLICATION_ENABLED=True)
    def test_a_refresh_cannot_widen_a_token_into_a_publishing_one(self):
        """The only way to a publishing token is a fresh authorization with the box ticked."""
        token, _access, refresh = AccessToken.issue(
            client=self.oauth_client, user=self.approver,
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")
        response = self.client.post("/mcp/token/", {
            "grant_type": "refresh_token", "refresh_token": refresh,
            "client_id": self.oauth_client.client_id, "scope": oauth.REQUESTABLE_SCOPES})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotIn("gallery:publish", response.json()["scope"])
        token.refresh_from_db()
        self.assertNotIn("gallery:publish", token.scope)
