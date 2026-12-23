"""Uploading a photograph the person attached to the conversation.

Experimental, and the experiment is about one question this code cannot answer: whether a client
actually hands a custom connector the file. What this file *can* assert is everything on our side
of that question, and the half that matters most is the refusals -- because this is the only place
in the project that fetches a URL something else chose, and a fetcher without constraints is a
request-forgery primitive wearing a feature's clothes.

The network is never touched. ``requests.get`` is replaced by a fake that lets the streaming, the
size limit and the redirect handling be exercised for real, and name resolution is replaced so the
address checks can be driven at will.
"""
from __future__ import annotations

import io
from unittest import mock

from django.core.files.base import ContentFile
from django.test import override_settings
from PIL import Image

from sitemcp import fetching, storage
from sitemcp.models import MAX_ITEMS_PER_BATCH, PhotoBatch, PhotoBatchItem
from sitemcp.oauth import AccessToken
from sitemcp.tests.test_batches import photo_bytes
from sitemcp.tests.test_mcp import BASE, McpTestCase

HOST = "files.example.com"
URL = f"https://{HOST}/attachments/abc?signature=secret-token-value"
ON = dict(OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED=True, OPAL_MCP_ATTACHMENT_HOSTS=HOST)


class FakeResponse:
    """Enough of a requests response for the fetcher, with a real chunked body."""

    def __init__(self, *, status=200, headers=None, body=b""):
        self.status_code = status
        self.headers = headers or {}
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        return False

    def iter_content(self, size):
        stream = io.BytesIO(self._body)
        while True:
            chunk = stream.read(size)
            if not chunk:
                return
            yield chunk


def public_dns(host, port, **_):
    return [(2, 1, 6, "", ("93.184.216.34", port))]


def private_dns(host, port, **_):
    return [(2, 1, 6, "", ("127.0.0.1", port))]


class AttachmentTestCase(McpTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)

    def upload(self, *, url=URL, name="rooftop.jpg", mime="image/jpeg", batch=None,
               access=None, body=None, responses=None, dns=public_dns):
        """Call the tool with the network and the resolver replaced."""
        image = body if body is not None else photo_bytes()
        queue = responses or [FakeResponse(headers={"Content-Type": "image/jpeg"}, body=image)]
        sent = []

        def fake_get(requested, **kwargs):
            sent.append(requested)
            return queue.pop(0)

        file_argument = {"download_url": url, "file_id": "file_abc123"}
        if mime is not None:
            file_argument["mime_type"] = mime
        if name is not None:
            file_argument["file_name"] = name
        with mock.patch("requests.get", side_effect=fake_get), \
                mock.patch("socket.getaddrinfo", side_effect=dns):
            result = self.call("opal_gallery_upload_attachment", {
                "batch_id": str((batch or self.batch).uuid), "file": file_argument},
                access=access)
        self.requested = sent
        return result


# ---------------------------------------------------------------- the gate
class AttachmentGateTests(AttachmentTestCase):
    def test_the_tool_is_hidden_while_the_flag_is_off(self):
        """A file-parameter tool that cannot work would be scanned and offered for nothing."""
        listed = {t["name"] for t in self.rpc("tools/list").json()["result"]["tools"]}
        self.assertNotIn("opal_gallery_upload_attachment", listed)

    @override_settings(**ON)
    def test_it_appears_when_the_flag_is_on(self):
        listed = self.rpc("tools/list").json()["result"]["tools"]
        tool = next(t for t in listed if t["name"] == "opal_gallery_upload_attachment")
        self.assertEqual(tool["_meta"], {"openai/fileParams": ["file"]})
        self.assertIs(tool["annotations"]["readOnlyHint"], False)
        self.assertIs(tool["annotations"]["openWorldHint"], True)

    @override_settings(**ON)
    def test_the_file_schema_is_exactly_what_openai_requires(self):
        """Their tool scan rejects a schema that breaks these rules, so they are asserted here
        rather than discovered at submission: all four properties declared, download_url and
        file_id required, mime_type and file_name not."""
        tool = next(t for t in self.rpc("tools/list").json()["result"]["tools"]
                    if t["name"] == "opal_gallery_upload_attachment")
        schema = tool["inputSchema"]
        self.assertEqual(schema["properties"]["file"]["$ref"], "#/$defs/OpenAIFile")
        definition = schema["$defs"]["OpenAIFile"]
        self.assertEqual(set(definition["properties"]),
                         {"download_url", "file_id", "mime_type", "file_name"})
        self.assertEqual(set(definition["required"]), {"download_url", "file_id"})

    def test_calling_it_while_off_refuses_and_names_the_flag(self):
        result = self.upload()
        self.assertTrue(result["isError"])
        self.assertIn("OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED", result["content"][0]["text"])
        self.assertEqual(PhotoBatchItem.objects.count(), 0)

    @override_settings(**ON)
    def test_an_account_without_upload_permission_is_refused(self):
        _t, access, _r = AccessToken.issue(
            client=self.oauth_client, user=self.stranger,
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")
        result = self.upload(access=access)
        self.assertTrue(result["isError"])
        self.assertIn("cannot upload gallery photographs", result["content"][0]["text"])

    @override_settings(**ON)
    def test_another_persons_batch_is_not_found(self):
        theirs, _token = PhotoBatch.start(self.approver, "Theirs")
        theirs.confirm_privacy(self.approver)
        result = self.upload(batch=theirs)
        self.assertTrue(result["isError"])
        self.assertIn(f"No batch {theirs.uuid}", result["content"][0]["text"])


# ---------------------------------------------------------------- privacy
@override_settings(**ON)
class AttachmentPrivacyTests(AttachmentTestCase):
    def setUp(self):
        super().setUp()
        self.unconfirmed, _token = PhotoBatch.start(self.uploader, "Not confirmed yet")

    def test_a_batch_without_the_confirmation_refuses_and_sends_the_person_to_tick_it(self):
        result = self.upload(batch=self.unconfirmed)
        self.assertTrue(result["isError"])
        message = result["content"][0]["text"]
        self.assertIn("no privacy confirmation", message)
        self.assertIn(f"{BASE}/admin/field-gallery/batch/{self.unconfirmed.uuid}/", message)
        self.assertIn("must not tick it for them", message)
        self.assertIn("NOT checked automatically", message)

    def test_the_tool_never_gives_the_confirmation_itself(self):
        self.upload(batch=self.unconfirmed)
        self.unconfirmed.refresh_from_db()
        self.assertIsNone(self.unconfirmed.privacy_confirmed_at)
        self.assertIsNone(self.unconfirmed.privacy_confirmed_by)

    def test_nothing_is_fetched_before_the_confirmation_is_there(self):
        """The refusal comes before the download, so an unconfirmed batch cannot be used to make
        the server fetch a URL at all."""
        self.upload(batch=self.unconfirmed)
        self.assertEqual(self.requested, [])


# ---------------------------------------------------------------- the fetcher
@override_settings(**ON)
class AttachmentFetchRefusalTests(AttachmentTestCase):
    def assert_refused(self, result, *, contains):
        self.assertTrue(result["isError"], result)
        message = result["content"][0]["text"]
        self.assertIn(contains, message)
        self.assertEqual(PhotoBatchItem.objects.count(), 0)
        return message

    def test_a_host_that_is_not_allowed_is_refused_before_dns(self):
        with mock.patch("socket.getaddrinfo") as resolver:
            result = self.upload(url="https://evil.example.net/photo.jpg")
        self.assert_refused(result, contains="evil.example.net is not allowed")
        resolver.assert_not_called()

    def test_the_refusal_names_the_host_and_never_the_url(self):
        """The host is what someone needs in order to decide whether to allow it. The rest of a
        signed URL is a credential for as long as it lives, and never comes back."""
        message = self.assert_refused(
            self.upload(url="https://evil.example.net/photo.jpg?signature=secret-token-value"),
            contains="evil.example.net")
        self.assertNotIn("secret-token-value", message)
        self.assertNotIn("/photo.jpg", message)

    def test_an_empty_allowlist_accepts_nothing(self):
        with override_settings(OPAL_MCP_ATTACHMENT_HOSTS=""):
            self.assert_refused(self.upload(), contains="is not allowed")

    def test_only_https_is_accepted(self):
        for url in (f"http://{HOST}/p.jpg", f"ftp://{HOST}/p.jpg", "file:///etc/passwd"):
            self.assert_refused(self.upload(url=url), contains="Only https")

    def test_only_port_443_is_accepted(self):
        self.assert_refused(self.upload(url=f"https://{HOST}:8080/p.jpg"),
                            contains="Only port 443")

    def test_an_allowed_host_pointing_into_private_space_is_refused(self):
        """An allowlist entry is not a promise about where the name resolves today."""
        self.assert_refused(self.upload(dns=private_dns),
                            contains="does not resolve to a public address")

    def test_the_cloud_metadata_address_is_refused_like_any_other(self):
        def metadata_dns(host, port, **_):
            return [(2, 1, 6, "", ("169.254.169.254", port))]
        self.assert_refused(self.upload(dns=metadata_dns),
                            contains="does not resolve to a public address")

    def test_a_redirect_to_a_host_that_is_not_allowed_is_refused(self):
        responses = [FakeResponse(status=302,
                                  headers={"Location": "https://evil.example.net/p.jpg"})]
        message = self.assert_refused(self.upload(responses=responses),
                                      contains="evil.example.net is not allowed")
        self.assertNotIn("secret-token-value", message)

    def test_a_redirect_into_private_space_is_refused(self):
        """The allowlist has to be re-applied to every hop, or it applies to the first URL only."""
        def mixed(host, port, **_):
            return private_dns(host, port) if host == "inside.example.com" \
                else public_dns(host, port)
        with override_settings(OPAL_MCP_ATTACHMENT_HOSTS=f"{HOST},inside.example.com"):
            responses = [FakeResponse(
                status=302, headers={"Location": "https://inside.example.com/p.jpg"})]
            self.assert_refused(self.upload(responses=responses, dns=mixed),
                                contains="does not resolve to a public address")

    def test_endless_redirects_are_refused(self):
        responses = [FakeResponse(status=302, headers={"Location": URL}) for _ in range(5)]
        self.assert_refused(self.upload(responses=responses),
                            contains="redirected too many times")

    def test_a_declared_length_over_the_limit_is_refused_without_downloading(self):
        responses = [FakeResponse(headers={"Content-Type": "image/jpeg",
                                           "Content-Length": str(storage.MAX_BYTES + 1)},
                                  body=b"never read")]
        self.assert_refused(self.upload(responses=responses), contains="larger than")

    def test_a_body_over_the_limit_is_abandoned_mid_stream(self):
        """A server that lies about Content-Length, or omits it, must not be able to fill the
        disk: the limit is enforced while reading, not after."""
        responses = [FakeResponse(headers={"Content-Type": "image/jpeg"},
                                  body=b"x" * (storage.MAX_BYTES + 1024))]
        self.assert_refused(self.upload(responses=responses), contains="larger than")

    def test_a_non_image_content_type_from_the_server_is_refused(self):
        responses = [FakeResponse(headers={"Content-Type": "text/html"}, body=b"<html>")]
        self.assert_refused(self.upload(responses=responses), contains="not a photograph")

    def test_a_non_image_mime_type_from_the_client_is_refused_before_fetching(self):
        result = self.upload(mime="application/pdf")
        self.assert_refused(result, contains="not a photograph")
        self.assertEqual(self.requested, [])

    def test_a_file_that_is_not_an_image_is_refused_by_the_existing_validation(self):
        responses = [FakeResponse(headers={"Content-Type": "image/jpeg"},
                                  body=b"this is not a photograph")]
        self.assert_refused(self.upload(responses=responses), contains="not a photograph")

    def test_an_error_status_is_reported_with_the_host_only(self):
        responses = [FakeResponse(status=403, headers={})]
        message = self.assert_refused(self.upload(responses=responses), contains=HOST)
        self.assertIn("403", message)
        self.assertNotIn("secret-token-value", message)

    def test_an_empty_body_is_refused(self):
        responses = [FakeResponse(headers={"Content-Type": "image/jpeg"}, body=b"")]
        self.assert_refused(self.upload(responses=responses), contains="empty file")

    def test_a_missing_download_url_says_the_client_did_not_attach_the_file(self):
        with mock.patch("requests.get") as fetcher:
            result = self.call("opal_gallery_upload_attachment", {
                "batch_id": str(self.batch.uuid),
                "file": {"file_id": "file_abc", "download_url": ""}})
        self.assertTrue(result["isError"])
        self.assertIn("did not attach the file", result["content"][0]["text"])
        fetcher.assert_not_called()

    def test_a_file_argument_that_is_not_an_object_is_refused(self):
        result = self.call("opal_gallery_upload_attachment",
                           {"batch_id": str(self.batch.uuid), "file": "photo.jpg"})
        self.assertTrue(result["isError"])
        self.assertIn("as the client supplies it", result["content"][0]["text"])


# ---------------------------------------------------------------- the happy path
@override_settings(**ON)
class AttachmentUploadTests(AttachmentTestCase):
    def test_a_photograph_lands_in_the_private_batch_and_nowhere_else(self):
        from core.models import FieldPhoto
        data = self.upload()
        self.assertFalse(data.get("isError"), data)
        body = data["structuredContent"]

        item = PhotoBatchItem.objects.get()
        self.assertEqual(body["item"]["item_id"], str(item.uuid))
        self.assertEqual(item.batch, self.batch)
        self.assertEqual(item.status, PhotoBatchItem.PENDING)
        self.assertEqual(item.original_name, "rooftop.jpg")
        self.assertTrue(item.path.exists())
        # Private storage, outside MEDIA_ROOT, and nothing published.
        self.assertIn("private", str(item.path))
        self.assertEqual(FieldPhoto.objects.count(), 0)
        self.assertIn("not on the website", body["next_step"])

    def test_the_stored_file_carries_no_exif_or_gps(self):
        exif = Image.Exif()
        exif[271] = "ACME"
        gps = exif.get_ifd(0x8825)
        gps[1] = "N"
        gps[2] = (25.0, 12.0, 0.0)
        tagged = io.BytesIO()
        Image.new("RGB", (900, 700), (70, 80, 90)).save(
            tagged, format="JPEG", exif=exif.tobytes())

        self.upload(body=tagged.getvalue())
        item = PhotoBatchItem.objects.get()
        with Image.open(item.path) as stored:
            self.assertFalse(dict(stored.getexif()))
            self.assertNotIn("exif", stored.info)

    def test_the_same_photograph_twice_is_refused_by_the_existing_constraint(self):
        image = photo_bytes(colour=(12, 34, 56))
        self.upload(body=image)
        result = self.upload(body=image)
        self.assertTrue(result["isError"])
        self.assertIn("already in the batch", result["content"][0]["text"])
        self.assertEqual(PhotoBatchItem.objects.count(), 1)

    def test_a_full_batch_is_refused(self):
        for index in range(MAX_ITEMS_PER_BATCH):
            prepared = storage.prepare(
                ContentFile(photo_bytes(colour=(index * 3 % 250, index * 5 % 250,
                                                index * 7 % 250),
                                        size=(60 + index, 50)), name="p.jpg"),
                self.batch.uuid)
            PhotoBatchItem.objects.create(batch=self.batch, original_name=f"p{index}.jpg",
                                          position=index, **prepared)
        result = self.upload()
        self.assertTrue(result["isError"])
        self.assertIn("at most", result["content"][0]["text"])

    def test_a_closed_batch_is_refused(self):
        self.batch.status = PhotoBatch.COMPLETED
        self.batch.save(update_fields=["status"])
        result = self.upload()
        self.assertTrue(result["isError"])
        self.assertIn("closed", result["content"][0]["text"])

    def test_the_file_name_is_cleaned_before_it_is_stored(self):
        self.upload(name="../../etc/passwd.jpg")
        item = PhotoBatchItem.objects.get()
        self.assertNotIn("/", item.original_name)
        self.assertNotIn("..", item.original_name)

    def test_a_missing_file_name_still_works(self):
        self.upload(name=None, mime=None)
        self.assertEqual(PhotoBatchItem.objects.count(), 1)

    def test_the_batch_moves_to_processing(self):
        self.upload()
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, PhotoBatch.PROCESSING)


# ---------------------------------------------------------------- the fetcher on its own
class HostAllowlistTests(McpTestCase):
    def test_an_exact_host_matches_and_a_lookalike_does_not(self):
        with override_settings(OPAL_MCP_ATTACHMENT_HOSTS="files.example.com"):
            self.assertTrue(fetching.host_allowed("files.example.com"))
            self.assertTrue(fetching.host_allowed("FILES.EXAMPLE.COM"))
            for other in ("evil-files.example.com", "files.example.com.evil.net",
                          "sub.files.example.com", "example.com", ""):
                self.assertFalse(fetching.host_allowed(other), other)

    def test_a_leading_dot_allows_subdomains_and_the_domain_itself(self):
        with override_settings(OPAL_MCP_ATTACHMENT_HOSTS=".files.example.com"):
            self.assertTrue(fetching.host_allowed("files.example.com"))
            self.assertTrue(fetching.host_allowed("eu.files.example.com"))
            self.assertFalse(fetching.host_allowed("files.example.com.evil.net"))
            self.assertFalse(fetching.host_allowed("notfiles.example.com"))

    def test_several_hosts_can_be_listed(self):
        with override_settings(OPAL_MCP_ATTACHMENT_HOSTS="a.example.com, b.example.com"):
            self.assertTrue(fetching.host_allowed("a.example.com"))
            self.assertTrue(fetching.host_allowed("b.example.com"))
            self.assertFalse(fetching.host_allowed("c.example.com"))

    def test_nothing_is_allowed_by_default(self):
        self.assertEqual(fetching.allowed_hosts(), [])
        self.assertFalse(fetching.host_allowed("files.example.com"))
