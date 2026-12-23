"""The MCP endpoint: transport rules, authorization, and what the tools will and will not do."""
from __future__ import annotations

import json

from django.test import override_settings
from django.urls import reverse

from core.models import FieldPhoto
from sitemcp import tools
from sitemcp.models import PhotoBatch, PhotoBatchItem
from sitemcp.oauth import AccessToken, OAuthClient
from sitemcp.tests.test_batches import BatchTestCase

BASE = "https://new.opal-galaxy.com"


@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"])
class McpTestCase(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.oauth_client, _ = OAuthClient.register(
            name="Claude", redirect_uris=["https://claude.ai/api/mcp/auth_callback"])
        self.token, self.access, _ = AccessToken.issue(
            client=self.oauth_client, user=self.uploader,
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")
        self.approver_token, self.approver_access, _ = AccessToken.issue(
            client=self.oauth_client, user=self.approver,
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")

    def rpc(self, method, params=None, *, access=None, request_id=1, headers=None,
            protocol="2025-06-18"):
        body = {"jsonrpc": "2.0", "method": method}
        if request_id is not None:
            body["id"] = request_id
        if params is not None:
            body["params"] = params
        extra = {"HTTP_ACCEPT": "application/json, text/event-stream"}
        if protocol:
            extra["HTTP_MCP_PROTOCOL_VERSION"] = protocol
        token = self.access if access is None else access
        if token:
            extra["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        extra.update(headers or {})
        return self.client.post("/mcp", data=json.dumps(body),
                                content_type="application/json", **extra)

    def call(self, name, arguments=None, *, access=None):
        response = self.rpc("tools/call", {"name": name, "arguments": arguments or {}},
                            access=access)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["result"]

    def structured(self, name, arguments=None, *, access=None):
        result = self.call(name, arguments, access=access)
        self.assertFalse(result.get("isError"), result)
        return result["structuredContent"]


class TransportTests(McpTestCase):
    def test_initialize_works_without_a_token(self):
        """A client has to see what this is, and find where to authorize, before it has a token."""
        response = self.rpc("initialize", {"protocolVersion": "2025-06-18"}, access="")
        self.assertEqual(response.status_code, 200)
        result = response.json()["result"]
        self.assertEqual(result["serverInfo"]["name"], "opal-galaxy-site")
        self.assertIn("tools", result["capabilities"])

    def test_the_instructions_warn_about_privacy_in_the_first_512_characters(self):
        from sitemcp.server import INSTRUCTIONS
        opening = INSTRUCTIONS[:512].lower()
        self.assertIn("not checked automatically", opening)
        self.assertIn("approving", opening.replace("approve", "approving"))

    def test_an_unauthenticated_call_gets_401_pointing_at_the_metadata(self):
        response = self.rpc("tools/list", access="")
        self.assertEqual(response.status_code, 401)
        challenge = response["WWW-Authenticate"]
        self.assertIn("Bearer", challenge)
        self.assertIn(f'resource_metadata="{BASE}/.well-known/oauth-protected-resource"', challenge)

    def test_an_invalid_token_gets_401(self):
        response = self.rpc("tools/list", access="not-a-real-token")
        self.assertEqual(response.status_code, 401)
        self.assertIn('error="invalid_token"', response["WWW-Authenticate"])

    def test_a_notification_gets_202_and_no_body(self):
        """Answering a notification with a JSON-RPC object reads to some clients as a hang."""
        response = self.rpc("notifications/initialized", request_id=None)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.content, b"")

    def test_the_protocol_version_is_echoed(self):
        response = self.rpc("ping")
        self.assertEqual(response["MCP-Protocol-Version"], "2025-06-18")

    def test_an_unsupported_protocol_version_is_refused(self):
        response = self.rpc("ping", protocol="1999-01-01")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "unsupported_protocol_version")

    def test_malformed_json_is_a_parse_error(self):
        response = self.client.post("/mcp", data=b"{nope", content_type="application/json",
                                    HTTP_AUTHORIZATION=f"Bearer {self.access}")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], -32700)

    def test_a_batched_request_is_refused_rather_than_half_answered(self):
        response = self.client.post("/mcp", data=json.dumps([{"jsonrpc": "2.0", "method": "ping",
                                                              "id": 1}]),
                                    content_type="application/json",
                                    HTTP_AUTHORIZATION=f"Bearer {self.access}")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], -32600)

    def test_an_unknown_method_is_a_method_not_found(self):
        result = self.rpc("does/not/exist").json()
        self.assertEqual(result["error"]["code"], -32601)

    def test_get_is_refused_because_there_is_no_stream(self):
        """Streamable HTTP makes the GET stream optional, and a server that does not open one
        MUST answer 405. A 200 here would have a client waiting for events that never come."""
        response = self.client.get("/mcp")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response["Allow"], "POST")

    def test_the_refusal_still_says_where_to_authorise_and_how_to_call(self):
        body = self.client.get("/mcp").json()
        self.assertEqual(body["transport"], "streamable-http")
        self.assertIn("POST", body["error_description"])
        self.assertIn("/.well-known/oauth-protected-resource", body["authorization"])

    def test_get_is_refused_with_a_token_too(self):
        """Not an authorisation problem: there is no stream for anyone."""
        response = self.client.get("/mcp", HTTP_AUTHORIZATION=f"Bearer {self.access}")
        self.assertEqual(response.status_code, 405)

    def test_head_is_refused_the_same_way(self):
        response = self.client.head("/mcp")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response["Allow"], "POST")

    def test_other_methods_are_refused(self):
        for call in (self.client.put, self.client.delete, self.client.patch):
            response = call("/mcp")
            self.assertEqual(response.status_code, 405)
            self.assertEqual(response["Allow"], "POST")

    def test_post_still_works(self):
        """The whole point of the change is that it costs POST nothing."""
        self.assertEqual(self.rpc("tools/list").status_code, 200)

    def test_the_oauth_discovery_endpoints_still_answer_get(self):
        """They are separate URLs and must keep working: a client cannot authorise without
        them, and they are fetched by GET."""
        for path in ("/.well-known/oauth-protected-resource",
                     "/.well-known/oauth-protected-resource/mcp",
                     "/.well-known/oauth-authorization-server"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertTrue(response.json())

    def test_the_endpoint_is_not_language_prefixed(self):
        """A language prefix would change the canonical resource identifier."""
        self.assertEqual(reverse("sitemcp_endpoint"), "/mcp")


class ScopeTests(McpTestCase):
    def test_a_read_only_token_cannot_create_a_batch(self):
        token, access, _ = AccessToken.issue(
            client=self.oauth_client, user=self.uploader, scope="gallery:read",
            audience=f"{BASE}/mcp")
        before = PhotoBatch.objects.count()
        response = self.rpc("tools/call",
                            {"name": "opal_gallery_create_batch", "arguments": {}}, access=access)
        self.assertEqual(response.status_code, 403)
        self.assertIn('scope="gallery:write"', response["WWW-Authenticate"])
        self.assertEqual(PhotoBatch.objects.count(), before)

    def test_a_read_only_token_can_list(self):
        token, access, _ = AccessToken.issue(
            client=self.oauth_client, user=self.uploader, scope="gallery:read",
            audience=f"{BASE}/mcp")
        response = self.rpc("tools/list", access=access)
        self.assertEqual(response.status_code, 200)


class ToolListingTests(McpTestCase):
    def test_every_tool_is_listed_with_a_schema(self):
        listed = self.rpc("tools/list").json()["result"]["tools"]
        # A token is shown the tools its scopes could actually call. This one holds read and
        # write, so it sees everything except the two publication and two unpublication tools.
        self.assertEqual({t["name"] for t in listed},
                         {"opal_gallery_create_batch", "opal_gallery_batch_status",
                          "opal_gallery_list_items", "opal_gallery_update_metadata",
                          "opal_gallery_bulk_update_metadata", "opal_gallery_get_preview",
                          "opal_gallery_list_published",
                          "opal_gallery_get_published_preview",
                          "opal_gallery_review", "opal_gallery_cancel_batch",
                          "opal_gallery_categories"})
        for tool in listed:
            self.assertTrue(tool["name"].startswith("opal_gallery_"))
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertTrue(tool["description"])

    def test_no_tool_description_claims_that_nothing_publishes(self):
        """The catalogue a client reads has to agree with the server it describes.

        Phase 2 changed opal_gallery_review's runtime text and left its registry description
        saying "There is no tool that publishes", which is what a connected client was shown
        while two publishing tools existed. A description is not documentation; it is what the
        model decides on.
        """
        for tool in tools.TOOLS:
            words = f"{tool['description']} {tool.get('title', '')}".lower()
            self.assertNotIn("no tool that publishes", words, tool["name"])
            self.assertNotIn("publication happens only there", words, tool["name"])

    def test_handlers_and_scopes_are_not_exposed(self):
        for tool in self.rpc("tools/list").json()["result"]["tools"]:
            self.assertNotIn("handler", tool)
            self.assertNotIn("scope", tool)

    def test_read_only_tools_are_annotated_as_such(self):
        """ChatGPT treats a tool without readOnlyHint as a write and asks before each call."""
        listed = {t["name"]: t for t in self.rpc("tools/list").json()["result"]["tools"]}
        self.assertTrue(listed["opal_gallery_batch_status"]["annotations"]["readOnlyHint"])
        self.assertTrue(listed["opal_gallery_list_items"]["annotations"]["readOnlyHint"])
        self.assertFalse(listed["opal_gallery_create_batch"]["annotations"]["readOnlyHint"])

    def test_this_token_is_shown_no_tool_that_changes_the_public_website(self):
        """The design rests on this: a model must not be able to turn a sentence into a public
        photograph of a customer's premises, or into one disappearing from the site.

        This used to be asserted by banning the substrings "publish" and "approve" from every
        visible tool name. Phase 3 added opal_gallery_list_published, which reads the public
        gallery and changes nothing, so that spelling would now fail on a tool it has no quarrel
        with. Asserting the scope instead is both narrower and stronger: it is the scope, not the
        name, that decides what a token may call, and a tool renamed tomorrow is still caught.
        """
        listed = self.rpc("tools/list").json()["result"]["tools"]
        names = {t["name"] for t in listed}
        for name in names:
            self.assertIn(tools.BY_NAME[name]["scope"], ("gallery:read", "gallery:write"), name)
        # Named as well as derived, so that a scope assigned wrongly cannot pass both checks.
        for forbidden in ("opal_gallery_prepare_publication", "opal_gallery_publish",
                          "opal_gallery_prepare_unpublication", "opal_gallery_unpublish"):
            self.assertNotIn(forbidden, names)

    def test_an_unknown_tool_is_a_method_not_found(self):
        result = self.rpc("tools/call", {"name": "opal_gallery_publish_everything"}).json()
        self.assertEqual(result["error"]["code"], -32601)

    def test_unexpected_arguments_are_refused(self):
        result = self.call("opal_gallery_create_batch",
                           {"title": "ok", "approved_for_publication": True})
        self.assertTrue(result["isError"])
        self.assertIn("approved_for_publication", result["content"][0]["text"])

    def test_missing_required_arguments_are_refused(self):
        result = self.call("opal_gallery_batch_status", {})
        self.assertTrue(result["isError"])
        self.assertIn("batch_id", result["content"][0]["text"])


class ToolBehaviourTests(McpTestCase):
    def test_create_batch_returns_an_upload_url_and_the_notice(self):
        result = self.structured("opal_gallery_create_batch", {"title": "Rooftops"})
        self.assertIn("/admin/field-gallery/batch/", result["upload_url"])
        self.assertIn("?t=", result["upload_url"])
        self.assertEqual(result["max_photographs"], 50)
        self.assertFalse(result["privacy_confirmed"])
        notice = result["privacy_notice"]
        self.assertFalse(notice["automated_privacy_inspection"])
        self.assertIn("يرجى التأكد", notice["arabic"]["notice"])
        self.assertIn("ready for publication", notice["english"]["notice"])

    def test_create_batch_says_photographs_are_not_checked(self):
        result = self.structured("opal_gallery_create_batch")
        self.assertIn("NOT checked automatically", result["next_step"])

    def test_an_account_without_permissions_cannot_create_a_batch(self):
        token, access, _ = AccessToken.issue(
            client=self.oauth_client, user=self.stranger,
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")
        before = PhotoBatch.objects.count()
        result = self.call("opal_gallery_create_batch", access=access)
        self.assertTrue(result["isError"])
        self.assertIn("cannot upload", result["content"][0]["text"])
        self.assertEqual(PhotoBatch.objects.count(), before)
        self.assertFalse(PhotoBatch.objects.filter(owner=self.stranger).exists())

    def test_batch_status_reports_the_missing_confirmation(self):
        created = self.structured("opal_gallery_create_batch")
        status = self.structured("opal_gallery_batch_status",
                                 {"batch_id": created["batch_id"]})
        self.assertIn("privacy confirmation", status["blocked_on"])

    def test_one_user_cannot_see_another_user_s_batch(self):
        batch, _ = PhotoBatch.start(self.stranger, "Someone else's")
        result = self.call("opal_gallery_batch_status", {"batch_id": str(batch.uuid)})
        self.assertTrue(result["isError"])
        self.assertIn("No batch", result["content"][0]["text"])

    def test_an_approver_can_see_a_batch_they_did_not_upload(self):
        self.batch.confirm_privacy(self.uploader)
        self.add_item()
        result = self.structured("opal_gallery_batch_status", {"batch_id": str(self.batch.uuid)},
                                 access=self.approver_access)
        self.assertEqual(result["counts"]["total"], 1)

    def test_list_items_returns_the_suggestions(self):
        self.batch.confirm_privacy(self.uploader)
        self.add_item()
        result = self.structured("opal_gallery_list_items", {"batch_id": str(self.batch.uuid)})
        item = result["items"][0]
        self.assertEqual(item["suggested"]["title_en"], "Rooftop unit")
        self.assertEqual(item["suggested"]["title_ar"], "وحدة على السطح")
        self.assertFalse(item["published"])

    def test_update_metadata_edits_the_suggestion_only(self):
        self.batch.confirm_privacy(self.uploader)
        item = self.add_item()
        result = self.structured("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(),
            "title_en": "Packaged rooftop unit", "title_ar": "وحدة سطح مجمّعة"})
        self.assertEqual(result["item"]["suggested"]["title_en"], "Packaged rooftop unit")
        self.assertIn("Nothing is published", result["note"])
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_update_metadata_refuses_a_category_that_does_not_exist(self):
        """The categories are Opal's. A tool may choose among them, never add one."""
        self.batch.confirm_privacy(self.uploader)
        item = self.add_item()
        result = self.call("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(), "category": "invented-by-a-model"})
        self.assertTrue(result["isError"])
        self.assertIn("No gallery category", result["content"][0]["text"])
        from core.models import GalleryCategory
        self.assertFalse(GalleryCategory.objects.filter(slug="invented-by-a-model").exists())

    def test_update_metadata_cannot_touch_a_published_photograph(self):
        self.batch.confirm_privacy(self.uploader)
        item = self.add_item()
        item.publish(self.approver)
        result = self.call("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(), "title_en": "Changed"})
        self.assertTrue(result["isError"])
        self.assertEqual(FieldPhoto.objects.get().title_en, "Rooftop unit")

    def test_update_metadata_truncates_rather_than_failing_on_long_text(self):
        self.batch.confirm_privacy(self.uploader)
        item = self.add_item()
        result = self.structured("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(), "title_en": "x" * 500})
        self.assertEqual(len(result["item"]["suggested"]["title_en"]), 120)

    def test_review_returns_the_link_and_offers_no_mcp_publication_while_it_is_off(self):
        """Publication through MCP is off by default, and the tool says so rather than
        advertising a route that would be refused."""
        self.batch.confirm_privacy(self.uploader)
        self.add_item()
        result = self.structured("opal_gallery_review", {"batch_id": str(self.batch.uuid)})
        self.assertIn(f"{BASE}/admin/field-gallery/batch/", result["review_url"])
        self.assertFalse(result["mcp_publication_enabled"])
        self.assertNotIn("opal_gallery_publish", result["instructions"])
        self.assertFalse(result["caller_may_publish"])      # the uploader cannot approve

    def test_review_tells_an_approver_that_they_may_publish(self):
        self.batch.confirm_privacy(self.uploader)
        result = self.structured("opal_gallery_review", {"batch_id": str(self.batch.uuid)},
                                 access=self.approver_access)
        self.assertTrue(result["caller_may_publish"])

    def test_cancel_batch_closes_it_without_touching_published_photographs(self):
        self.batch.confirm_privacy(self.uploader)
        item = self.add_item()
        item.publish(self.approver)
        result = self.structured("opal_gallery_cancel_batch", {"batch_id": str(self.batch.uuid)})
        self.assertEqual(result["status"], PhotoBatch.CANCELLED)
        self.assertEqual(result["already_published"], 1)
        self.assertEqual(FieldPhoto.objects.filter(approved_for_publication=True).count(), 1)

    def test_cancel_batch_refuses_someone_else_s_batch(self):
        batch, _ = PhotoBatch.start(self.stranger, "Not yours")
        result = self.call("opal_gallery_cancel_batch", {"batch_id": str(batch.uuid)})
        self.assertTrue(result["isError"])
        batch.refresh_from_db()
        self.assertEqual(batch.status, PhotoBatch.DRAFT)

    def test_categories_lists_only_what_exists(self):
        result = self.structured("opal_gallery_categories")
        self.assertEqual([c["slug"] for c in result["categories"]], ["installations"])
        self.assertIn("created by Opal", result["note"])


class NoPublicationThroughToolsTests(McpTestCase):
    """Phase 1 held that no tool could ever publish. Phase 2 added two that can, so the property
    worth asserting from the outside is now the one that still holds everywhere else: with
    publication through MCP switched off -- which is the default, and the only state staging and
    production are in until Opal says otherwise -- no sequence of tool calls publishes anything,
    and no editing tool publishes anything in any configuration.

    The replacement coverage for what this class used to prove lives in test_publication.py:
    every gate publication has to pass, each asserted on its own.
    """

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item()

    @override_settings(OPAL_MCP_PUBLICATION_ENABLED=False)
    def test_no_sequence_of_tool_calls_publishes_anything(self):
        for tool in tools.TOOLS:
            arguments = {}
            schema = tool["inputSchema"].get("properties", {})
            if "batch_id" in schema:
                arguments["batch_id"] = str(self.batch.uuid)
            if "item_id" in schema:
                arguments["item_id"] = str(self.item.uuid)
            response = self.rpc("tools/call",
                                {"name": tool["name"], "arguments": arguments},
                                access=self.approver_access)
            # A publication tool is refused outright: this token carries no gallery:publish, and
            # an ordinary approver's token never does unless they ticked the box on the consent
            # page. Everything else answers normally and publishes nothing.
            self.assertIn(response.status_code, (200, 403), tool["name"])
        self.assertEqual(FieldPhoto.objects.count(), 0)
        self.item.refresh_from_db()
        self.assertNotEqual(self.item.status, PhotoBatchItem.APPROVED)

    def test_no_tool_takes_approved_for_publication_as_an_argument(self):
        """The approval flag itself is never a tool argument. featured and show_on_homepage are:
        they are presentation, they default to false, and they are part of the fingerprint a
        person confirms. approved_for_publication is the one that makes a photograph public, and
        it is set in exactly one method, from exactly two call sites."""
        for tool in tools.TOOLS:
            properties = tool["inputSchema"].get("properties", {})
            for forbidden in ("approved_for_publication", "approve", "approved"):
                self.assertNotIn(forbidden, properties, tool["name"])

    @override_settings(OPAL_MCP_PUBLICATION_ENABLED=True, OPAL_MCP_IMAGE_PREVIEW_ENABLED=True)
    def test_the_editing_tools_still_publish_nothing_when_publication_is_on(self):
        for name in ("opal_gallery_update_metadata", "opal_gallery_bulk_update_metadata",
                     "opal_gallery_get_preview", "opal_gallery_list_items",
                     "opal_gallery_batch_status", "opal_gallery_review",
                     "opal_gallery_categories"):
            schema = tools.BY_NAME[name]["inputSchema"].get("properties", {})
            arguments = {}
            if "batch_id" in schema:
                arguments["batch_id"] = str(self.batch.uuid)
            if "item_id" in schema:
                arguments["item_id"] = str(self.item.uuid)
            self.call(name, arguments, access=self.approver_access)
        self.assertEqual(FieldPhoto.objects.count(), 0)


class ProtocolNegotiationTests(McpTestCase):
    """A real Claude client could not connect: it asks for a protocol version newer than any
    this server knows, and the server answered 400 instead of negotiating.

    Agreement belongs inside initialize -- the client names what it wants, the server answers
    with what it will use, and the client decides whether that will do. Refusing the handshake
    is refusing to negotiate at all, and a client asking for something newer is the normal case
    as the protocol moves on, not an error.
    """

    def test_a_newer_version_than_we_know_still_connects(self):
        response = self.rpc("initialize", {"protocolVersion": "2026-07-28"},
                            access="", protocol="2026-07-28")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"]["protocolVersion"], "2025-06-18")

    def test_initialize_ignores_the_header_entirely(self):
        """The header is for the requests that follow, once a version has been agreed."""
        for header in ("2026-07-28", "not-a-version", "", "2099-01-01"):
            response = self.rpc("initialize", {"protocolVersion": "2025-06-18"},
                                access="", protocol=header)
            self.assertEqual(response.status_code, 200, header)

    def test_a_version_we_know_is_the_one_we_answer_with(self):
        for asked in ("2025-06-18", "2025-03-26"):
            response = self.rpc("initialize", {"protocolVersion": asked}, access="",
                                protocol=asked)
            self.assertEqual(response.json()["result"]["protocolVersion"], asked, asked)

    def test_initialize_without_a_version_still_works(self):
        response = self.rpc("initialize", {}, access="", protocol="")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"]["protocolVersion"], "2025-06-18")

    def test_a_nonsense_version_in_the_body_falls_back_rather_than_failing(self):
        for asked in (None, 7, [], {"a": 1}, "tomorrow"):
            response = self.rpc("initialize", {"protocolVersion": asked}, access="", protocol="")
            self.assertEqual(response.status_code, 200, asked)
            self.assertEqual(response.json()["result"]["protocolVersion"], "2025-06-18")

    def test_negotiate_in_isolation(self):
        from sitemcp.server import negotiate
        self.assertEqual(negotiate("2025-06-18"), "2025-06-18")
        self.assertEqual(negotiate("2025-03-26"), "2025-03-26")
        self.assertEqual(negotiate("2026-07-28"), "2025-06-18")
        self.assertEqual(negotiate(None), "2025-06-18")

    # -- after initialize, the header still matters -----------------------
    def test_an_unknown_header_version_is_still_refused_on_other_methods(self):
        response = self.rpc("tools/list", protocol="2026-07-28")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "unsupported_protocol_version")

    def test_a_known_header_version_still_works(self):
        self.assertEqual(self.rpc("tools/list", protocol="2025-06-18").status_code, 200)

    def test_no_header_at_all_still_works(self):
        self.assertEqual(self.rpc("tools/list", protocol="").status_code, 200)


SHA = "7506d3063a8f2db7fd14e7d4b4ce94141e576d41"


class BuildIdentificationTests(McpTestCase):
    """Which commit is serving, answerable from outside without signing in.

    Twice in one day the question "has the deploy landed?" could not be answered: every response
    looked the same before and after a merge, so the only way to tell was to find a behaviour
    that had changed and hope it was observable. It usually was not.
    """

    @override_settings(OPAL_BUILD_SHA=SHA)
    def test_initialize_reports_the_build_in_the_version(self):
        info = self.rpc("initialize", {"protocolVersion": "2025-06-18"},
                        access="").json()["result"]["serverInfo"]
        self.assertEqual(info["name"], "opal-galaxy-site")
        self.assertEqual(info["version"], "2.0.0+7506d30")

    @override_settings(OPAL_BUILD_SHA=SHA)
    def test_get_reports_it_too_and_is_still_a_405(self):
        response = self.client.get("/mcp")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response["Allow"], "POST")
        body = response.json()
        self.assertEqual(body["build"], "7506d30")
        self.assertEqual(body["server"]["version"], "2.0.0+7506d30")
        self.assertEqual(body["transport"], "streamable-http")

    @override_settings(OPAL_BUILD_SHA=SHA)
    def test_the_build_is_never_cached(self):
        """A cached answer to "which commit is running" is worse than none."""
        self.assertEqual(self.client.get("/mcp")["Cache-Control"], "no-store")
        response = self.rpc("initialize", {"protocolVersion": "2025-06-18"}, access="")
        self.assertEqual(response["Cache-Control"], "no-store")

    @override_settings(OPAL_BUILD_SHA="")
    def test_without_a_build_the_version_is_plain_and_nothing_is_invented(self):
        info = self.rpc("initialize", {"protocolVersion": "2025-06-18"},
                        access="").json()["result"]["serverInfo"]
        self.assertEqual(info["version"], "2.0.0")
        self.assertEqual(self.client.get("/mcp").json()["build"], "")

    @override_settings(OPAL_BUILD_SHA=SHA)
    def test_only_the_short_commit_leaves_the_server(self):
        """Seven characters identify a commit and carry nothing else. Not the branch, not the
        build time, not a path, not a hostname."""
        body = self.client.get("/mcp").json()
        self.assertEqual(len(body["build"]), 7)
        self.assertNotIn(SHA, response_text := json.dumps(body))
        for leak in ("/app", "/home", "python", "gunicorn", "postgres", "SECRET"):
            self.assertNotIn(leak.lower(), response_text.lower(), leak)
        self.assertEqual(set(body), {"error", "error_description", "server", "build",
                                     "protocol_versions", "transport", "authorization"})

    @override_settings(OPAL_BUILD_SHA=SHA)
    def test_the_tools_and_the_handshake_are_otherwise_unchanged(self):
        result = self.rpc("initialize", {"protocolVersion": "2025-06-18"},
                          access="").json()["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(self.rpc("tools/list").status_code, 200)
