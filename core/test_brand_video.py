"""The home page's brand video: what is rendered, what an editor may switch on, and what the
delivery endpoint hands out. The files used here are the smallest valid ones that still exercise
the real checks — a genuine MP4 header, a genuine WebVTT header."""
import io

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from wagtail.documents import get_document_model
from wagtail.images import get_image_model
from wagtail.models import Collection, CollectionViewRestriction, Site

from .models import HomePage

Document = get_document_model()
Image = get_image_model()

# A 1×1 PNG; Wagtail converts it to WebP for the renditions the page asks for.
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
       b"\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00"
       b"\x00\x00IEND\xaeB`\x82")
# 2 KB that start like a real MP4: 'ftyp' is the type of an MP4's first box, four bytes in.
MP4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41" + bytes(range(256)) * 8
VTT = b"WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nOpal Galaxy.\n"


def a_document(name="opal-final.mp4", data=MP4, collection=None):
    doc = Document(title=name)
    if collection is not None:
        doc.collection = collection
    doc.file = SimpleUploadedFile(name, data)
    doc.save()
    return doc


def an_image(name="poster.png"):
    image = Image(title="Poster")
    image.file = SimpleUploadedFile(name, PNG)
    image.width, image.height = 1, 1
    image.save()
    return image


class BrandVideoBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def setUp(self):
        self.page = HomePage.objects.first()
        self.poster = an_image()
        self.landscape = a_document()
        self.portrait = a_document("opal-v.mp4")

    def enable(self, **extra):
        fields = {"video_enabled": True, "video_poster": self.poster, "video_landscape": self.landscape,
                  "video_seconds_landscape": 46, "video_portrait": self.portrait,
                  "video_seconds_portrait": 34}
        fields.update(extra)
        for name, value in fields.items():
            setattr(self.page, name, value)
        self.page.save()
        self.page.save_revision().publish()
        return self.page


class SectionRendering(BrandVideoBase):
    def test_disabled_by_default_renders_nothing(self):
        """A page that existed before these fields did carries no section and no empty spacing."""
        self.assertFalse(self.page.video_enabled)
        html = self.client.get("/").content.decode()
        self.assertNotIn("brand-video", html)
        self.assertNotIn("vmodal", html)

    def test_enabled_renders_between_hero_and_products(self):
        self.enable()
        html = self.client.get("/").content.decode()
        self.assertIn('id="brand-video"', html)
        self.assertLess(html.index("hero-x"), html.index('id="brand-video"'))
        self.assertLess(html.index('id="brand-video"'), html.index('id="products"'))

    def test_no_video_is_requested_before_the_visitor_asks(self):
        """The addresses are in a JSON block, never in a src or a <source>."""
        self.enable()
        html = self.client.get("/").content.decode()
        self.assertNotIn('<source src="/video/', html)     # the hero's <picture> has its own
        self.assertNotIn("<video src", html)
        self.assertNotIn("<track", html)
        self.assertIn('preload="none"', html)
        self.assertIn('id="brand-video-data"', html)
        self.assertIn(self.landscape.filename, html)      # inside the JSON block only
        self.assertEqual(html.count(f"/video/{self.landscape.pk}/"), 2)   # the JSON and the no-JS link

    def test_english_and_arabic_copy(self):
        self.enable()
        english = self.client.get("/").content.decode()
        self.assertIn("Cooling solutions.", english)
        self.assertIn("Delivered at scale.", english)
        self.assertIn("Explore our equipment", english)
        arabic = self.client.get("/ar/").content.decode()
        self.assertIn("حلول تكييف.", arabic)
        self.assertIn("بحجم مشاريعكم.", arabic)
        self.assertIn("استكشف منتجاتنا", arabic)
        self.assertIn("إغلاق الفيديو", arabic)
        self.assertIn("جارٍ تحميل الفيديو…", arabic)

    def test_arabic_falls_back_to_english_when_a_field_is_empty(self):
        self.enable(video_text_ar="")
        arabic = self.client.get("/ar/").content.decode()
        self.assertIn("From individual AC units", arabic)

    def test_duration_badge_comes_from_the_stored_seconds(self):
        self.enable()
        self.assertIn(">0:46<", self.client.get("/").content.decode())

    def test_badge_is_left_off_when_no_length_is_recorded(self):
        self.enable(video_seconds_landscape=0, video_seconds_portrait=0)
        self.assertNotIn("brand-video__badge", self.client.get("/").content.decode())

    def test_portrait_only_configuration_renders_and_plays_that_file(self):
        self.enable(video_landscape=None, video_seconds_landscape=0)
        html = self.client.get("/").content.decode()
        self.assertIn('id="brand-video"', html)
        self.assertIn(">0:34<", html)                      # the portrait length, since it is alone
        self.assertIn(f"/video/{self.portrait.pk}/", html)
        self.assertNotIn(f"/video/{self.landscape.pk}/", html)

    def test_cta_points_at_the_equipment_section(self):
        self.enable()
        for url in ("/", "/ar/"):
            self.assertIn('href="#products"', self.client.get(url).content.decode())

    def test_caption_tracks_are_offered_in_both_languages(self):
        captions_en = a_document("en.vtt", VTT)
        captions_ar = a_document("ar.vtt", VTT)
        self.enable(video_landscape_captions_en=captions_en, video_landscape_captions_ar=captions_ar)
        english = self.client.get("/").content.decode()
        self.assertIn(f"/video/{captions_en.pk}/{captions_en.filename}", english)
        self.assertIn(f"/video/{captions_ar.pk}/{captions_ar.filename}", english)
        config = self.page.brand_video_config()
        tracks = {t["srclang"]: t for t in config["landscape"]["tracks"]}
        self.assertEqual(tracks["en"]["kind"], "captions")     # the narration is English
        self.assertEqual(tracks["ar"]["kind"], "subtitles")

    def test_the_page_language_decides_which_track_starts_on(self):
        captions_en = a_document("en.vtt", VTT)
        captions_ar = a_document("ar.vtt", VTT)
        self.enable(video_landscape_captions_en=captions_en, video_landscape_captions_ar=captions_ar)
        from django.utils import translation
        with translation.override("en"):
            tracks = {t["srclang"]: t for t in self.page.brand_video_config()["landscape"]["tracks"]}
            self.assertTrue(tracks["en"]["default"])
            self.assertFalse(tracks["ar"]["default"])
        with translation.override("ar"):
            tracks = {t["srclang"]: t for t in self.page.brand_video_config()["landscape"]["tracks"]}
            self.assertTrue(tracks["ar"]["default"])
            self.assertFalse(tracks["en"]["default"])

    def test_missing_caption_file_simply_leaves_the_track_out(self):
        self.enable()
        self.assertEqual(self.page.brand_video_config()["landscape"]["tracks"], [])

    def test_without_javascript_the_poster_is_a_link_to_the_file(self):
        self.enable()
        html = self.client.get("/").content.decode()
        self.assertIn(f'href="/video/{self.landscape.pk}/{self.landscape.filename}"', html)

    def test_other_homepage_sections_are_untouched(self):
        before = self.client.get("/").content.decode()
        self.enable()
        after = self.client.get("/").content.decode()
        for marker in ('id="products"', 'id="brands"', 'id="contact"', "cat-cards", "quote__form"):
            self.assertIn(marker, before)
            self.assertIn(marker, after)


class Validation(BrandVideoBase):
    def test_enabling_without_a_poster_is_refused(self):
        self.page.video_enabled = True
        self.page.video_landscape = self.landscape
        with self.assertRaises(ValidationError) as caught:
            self.page.full_clean()
        self.assertIn("video_poster", caught.exception.error_dict)

    def test_enabling_without_any_video_is_refused(self):
        self.page.video_enabled = True
        self.page.video_poster = self.poster
        with self.assertRaises(ValidationError) as caught:
            self.page.full_clean()
        self.assertIn("video_landscape", caught.exception.error_dict)

    def test_either_video_alone_is_accepted(self):
        for field in ("video_landscape", "video_portrait"):
            page = HomePage.objects.first()
            page.video_enabled = True
            page.video_poster = self.poster
            setattr(page, field, getattr(self, field.replace("video_", "")))
            page.full_clean()                              # must not raise

    def test_english_copy_is_required_because_it_is_the_fallback(self):
        self.page.video_enabled = True
        self.page.video_poster = self.poster
        self.page.video_landscape = self.landscape
        self.page.video_title_a_en = ""
        with self.assertRaises(ValidationError) as caught:
            self.page.full_clean()
        self.assertIn("video_title_a_en", caught.exception.error_dict)

    def test_a_file_that_is_not_an_mp4_is_refused_whatever_it_is_called(self):
        fake = a_document("not-really.mp4", b"%PDF-1.7 this is not a video at all")
        self.page.video_enabled = True
        self.page.video_poster = self.poster
        self.page.video_landscape = fake
        with self.assertRaises(ValidationError) as caught:
            self.page.full_clean()
        self.assertIn("MP4", str(caught.exception.error_dict["video_landscape"][0]))

    def test_a_captions_file_must_be_webvtt(self):
        fake = a_document("subs.vtt", b"1\n00:00:01,000 --> 00:00:02,000\nSubRip, not WebVTT\n")
        self.page.video_enabled = True
        self.page.video_poster = self.poster
        self.page.video_landscape = self.landscape
        self.page.video_landscape_captions_en = fake
        with self.assertRaises(ValidationError) as caught:
            self.page.full_clean()
        self.assertIn("WebVTT", str(caught.exception.error_dict["video_landscape_captions_en"][0]))

    def test_a_file_within_the_limits_passes(self):
        """The 64 MB ceiling itself is checked in RangeParsing.test_size_limits, without writing
        64 MB to disk; here only that an ordinary file is not caught by it."""
        from .video import media_problem
        self.assertIsNone(media_problem(self.landscape, "video"))

    def test_disabled_section_is_never_blocked_by_validation(self):
        self.page.video_enabled = False
        self.page.video_poster = None
        self.page.video_landscape = None
        self.page.full_clean()                             # must not raise


class Delivery(BrandVideoBase):
    """The /video/ endpoint: what it serves, to whom, and how it answers a Range request."""

    def setUp(self):
        super().setUp()
        self.enable()
        self.url = f"/video/{self.landscape.pk}/{self.landscape.filename}"
        self.size = self.landscape.file.size

    def test_full_request(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "video/mp4")
        self.assertEqual(response["Accept-Ranges"], "bytes")
        self.assertEqual(response["Content-Length"], str(self.size))
        self.assertEqual(b"".join(response.streaming_content), MP4)

    def test_head_returns_the_headers_without_a_body(self):
        response = self.client.head(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Length"], str(self.size))
        self.assertEqual(response["Accept-Ranges"], "bytes")
        self.assertEqual(response.content, b"")

    def test_closed_range(self):
        response = self.client.get(self.url, headers={"range": "bytes=10-19"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Range"], f"bytes 10-19/{self.size}")
        self.assertEqual(response["Content-Length"], "10")
        self.assertEqual(b"".join(response.streaming_content), MP4[10:20])

    def test_open_ended_range(self):
        start = self.size - 50
        response = self.client.get(self.url, headers={"range": f"bytes={start}-"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Range"], f"bytes {start}-{self.size - 1}/{self.size}")
        self.assertEqual(b"".join(response.streaming_content), MP4[start:])

    def test_suffix_range(self):
        response = self.client.get(self.url, headers={"range": "bytes=-32"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Range"], f"bytes {self.size - 32}-{self.size - 1}/{self.size}")
        self.assertEqual(b"".join(response.streaming_content), MP4[-32:])

    def test_range_past_the_end_is_unsatisfiable(self):
        response = self.client.get(self.url, headers={"range": f"bytes={self.size + 10}-"})
        self.assertEqual(response.status_code, 416)
        self.assertEqual(response["Content-Range"], f"bytes */{self.size}")

    def test_a_malformed_or_multi_part_range_gets_the_whole_file(self):
        for header in ("bytes=abc-def", "bytes=0-10,20-30", "parsecs=0-10", "bytes=-"):
            response = self.client.get(self.url, headers={"range": header})
            self.assertEqual(response.status_code, 200, header)
            self.assertEqual(b"".join(response.streaming_content), MP4, header)

    def test_end_past_the_file_is_clamped(self):
        response = self.client.get(self.url, headers={"range": f"bytes=0-{self.size + 999}"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Range"], f"bytes 0-{self.size - 1}/{self.size}")

    def test_captions_are_served_as_webvtt(self):
        captions = a_document("en.vtt", VTT)
        self.enable(video_landscape_captions_en=captions)
        response = self.client.get(f"/video/{captions.pk}/{captions.filename}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/vtt; charset=utf-8")

    def test_only_get_and_head_are_allowed(self):
        self.assertEqual(self.client.post(self.url).status_code, 405)
        self.assertEqual(self.client.delete(self.url).status_code, 405)

    def test_public_caching_applies_to_these_assets(self):
        self.assertEqual(self.client.get(self.url)["Cache-Control"], "public, max-age=86400")

    def test_a_document_the_page_does_not_use_is_not_served(self):
        stray = a_document("private-contract.mp4")
        self.assertEqual(self.client.get(f"/video/{stray.pk}/{stray.filename}").status_code, 404)

    def test_the_file_name_must_match_the_id(self):
        self.assertEqual(self.client.get(f"/video/{self.landscape.pk}/something-else.mp4").status_code, 404)

    def test_no_path_traversal(self):
        self.assertEqual(self.client.get("/video/1/../../settings.py").status_code, 404)

    def test_a_disabled_section_takes_its_assets_off_the_air(self):
        self.page.video_enabled = False
        self.page.save()
        self.page.save_revision().publish()
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_a_restricted_collection_is_never_served(self):
        restricted = Collection.get_first_root_node().add_child(name="Restricted")
        CollectionViewRestriction.objects.create(collection=restricted,
                                                 restriction_type=CollectionViewRestriction.LOGIN)
        self.landscape.collection = restricted
        self.landscape.save()
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_draft_assets_are_hidden_from_the_public(self):
        """Who may fetch a draft asset is settled in DraftPreviewPermissions; here only that an
        unpublished file is not public, and that admin access on its own does not open it."""
        draft_only = a_document("draft-cut.mp4")
        page = HomePage.objects.first()
        page.video_portrait = draft_only
        page.save_revision()                                # a draft, deliberately not published
        url = f"/video/{draft_only.pk}/{draft_only.filename}"
        self.assertEqual(self.client.get(url).status_code, 404)

        from django.contrib.auth.models import Permission
        user = get_user_model().objects.create_user("reviewer", password="x" * 14)
        user.user_permissions.add(Permission.objects.get(codename="access_admin"))
        self.client.force_login(user)
        self.assertEqual(self.client.get(url).status_code, 404)


class RangeParsing(TestCase):
    """The range rules on their own, including sizes that are awkward to write to disk."""

    def test_rules(self):
        from .video import _resolve_range as resolve
        self.assertIsNone(resolve(None, 100))
        self.assertIsNone(resolve("", 100))
        self.assertIsNone(resolve("bytes=0-10,20-30", 100))
        self.assertEqual(resolve("bytes=0-0", 100), (0, 0))
        self.assertEqual(resolve("bytes=99-", 100), (99, 99))
        self.assertEqual(resolve("bytes=-1", 100), (99, 99))
        self.assertEqual(resolve("bytes=-500", 100), (0, 99))      # more than the file: the whole file
        self.assertEqual(resolve("bytes=100-", 100), "bad")
        self.assertEqual(resolve("bytes=-0", 100), "bad")
        self.assertEqual(resolve("bytes=0-", 0), "bad")

    def test_size_limits(self):
        from .video import media_problem
        class Fake:
            filename = "huge.mp4"
            def __init__(self):
                self.file = self
                self.size = 65 * 1024 * 1024
            def open(self, mode):
                return io.BytesIO(MP4)
        problem = media_problem(Fake(), "video")
        self.assertIn("limit is 64 MB", problem)

    def test_mmss(self):
        from .video import mmss
        self.assertEqual(mmss(46), "0:46")
        self.assertEqual(mmss(34), "0:34")
        self.assertEqual(mmss(125), "2:05")
        self.assertEqual(mmss(0), "")


class UnrelatedMediaUnchanged(BrandVideoBase):
    def test_image_renditions_still_served_from_media(self):
        self.enable()
        html = self.client.get("/").content.decode()
        self.assertIn("/media/images/", html)
        rendition = self.poster.get_rendition("fill-760x428|format-webp")
        response = self.client.get(rendition.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "public, max-age=3600")

    def test_original_images_are_still_admin_only(self):
        self.assertEqual(self.client.get(f"/media/{self.poster.file.name}").status_code, 404)


class CachePrivacy(BrandVideoBase):
    """Who a response depended on decides how it may be cached. A file that anyone can fetch gets a
    public lifetime; anything that was handed over because of who asked must not be stored at all,
    and must never be reused for the next visitor by a shared cache."""

    def setUp(self):
        super().setUp()
        self.enable()
        self.url = f"/video/{self.landscape.pk}/{self.landscape.filename}"

    def editor(self, username="editor"):
        """A user who may edit the home page, the way Wagtail grants it: a group with admin access
        and an edit permission on that page."""
        from django.contrib.auth.models import Group, Permission
        from wagtail.models import GroupPagePermission
        user = get_user_model().objects.create_user(username, password="x" * 14)
        group = Group.objects.create(name=f"{username}s")
        group.permissions.add(Permission.objects.get(codename="access_admin"))
        GroupPagePermission.objects.create(group=group, page=self.page,
                                           permission=Permission.objects.get(
                                               content_type__app_label="wagtailcore", codename="change_page"))
        user.groups.add(group)
        return user

    def admin_without_page_rights(self):
        from django.contrib.auth.models import Permission
        user = get_user_model().objects.create_user("bystander", password="x" * 14)
        user.user_permissions.add(Permission.objects.get(codename="access_admin"))
        return user

    # ---- published, public ----
    def test_published_video_is_publicly_cacheable(self):
        for method in (self.client.get, self.client.head):
            response = method(self.url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Cache-Control"], "public, max-age=86400")

    def test_published_captions_are_publicly_cacheable(self):
        captions = a_document("public.vtt", VTT)
        self.enable(video_landscape_captions_en=captions)
        response = self.client.get(f"/video/{captions.pk}/{captions.filename}")
        self.assertEqual(response["Cache-Control"], "public, max-age=86400")

    def test_partial_responses_carry_the_same_rule(self):
        response = self.client.get(self.url, headers={"range": "bytes=0-9"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Cache-Control"], "public, max-age=86400")

    # ---- draft only ----
    def test_draft_asset_is_never_stored_and_never_shared(self):
        draft_only = a_document("draft-cut.mp4")
        self.page.video_portrait = draft_only
        self.page.save_revision()                       # draft, not published
        url = f"/video/{draft_only.pk}/{draft_only.filename}"
        self.client.force_login(self.editor())
        for method in (self.client.get, self.client.head):
            response = method(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Cache-Control"], "private, no-store")
            self.assertIn("cookie", response["Vary"].lower())
        response = self.client.get(url, headers={"range": "bytes=0-9"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_restricted_collection_response_is_never_stored(self):
        restricted = Collection.get_first_root_node().add_child(name="Restricted cache")
        CollectionViewRestriction.objects.create(collection=restricted,
                                                 restriction_type=CollectionViewRestriction.LOGIN)
        self.landscape.collection = restricted
        self.landscape.save()
        self.assertEqual(self.client.get(self.url).status_code, 404)        # anonymous: nothing
        self.client.force_login(self.editor("logged-in"))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-store")    # depended on the login
        self.assertIn("cookie", response["Vary"].lower())

    def test_unsatisfiable_range_on_a_private_asset_is_also_private(self):
        draft_only = a_document("draft-range.mp4")
        self.page.video_portrait = draft_only
        self.page.save_revision()
        self.client.force_login(self.editor())
        response = self.client.get(f"/video/{draft_only.pk}/{draft_only.filename}",
                                   headers={"range": "bytes=99999999-"})
        self.assertEqual(response.status_code, 416)
        self.assertEqual(response["Cache-Control"], "private, no-store")


class DraftPreviewPermissions(BrandVideoBase):
    """Reaching an unpublished asset takes the right to edit that page — not merely a way in."""

    def setUp(self):
        super().setUp()
        self.enable()
        self.draft_only = a_document("unpublished.mp4")
        self.page.video_portrait = self.draft_only
        self.page.save_revision()
        self.url = f"/video/{self.draft_only.pk}/{self.draft_only.filename}"

    def test_anonymous_visitor_is_refused(self):
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_admin_user_without_rights_on_the_home_page_is_refused(self):
        from django.contrib.auth.models import Permission
        user = get_user_model().objects.create_user("bystander", password="x" * 14)
        user.user_permissions.add(Permission.objects.get(codename="access_admin"))
        self.client.force_login(user)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_an_editor_of_the_home_page_may_fetch_it(self):
        from django.contrib.auth.models import Group, Permission
        from wagtail.models import GroupPagePermission
        user = get_user_model().objects.create_user("home-editor", password="x" * 14)
        group = Group.objects.create(name="Home editors")
        group.permissions.add(Permission.objects.get(codename="access_admin"))
        GroupPagePermission.objects.create(group=group, page=self.page,
                                           permission=Permission.objects.get(
                                               content_type__app_label="wagtailcore", codename="change_page"))
        user.groups.add(group)
        self.client.force_login(user)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_a_restricted_collection_still_applies_to_an_editor(self):
        restricted = Collection.get_first_root_node().add_child(name="Locked")
        CollectionViewRestriction.objects.create(collection=restricted,
                                                 restriction_type=CollectionViewRestriction.PASSWORD,
                                                 password="not-this-one")
        self.draft_only.collection = restricted
        self.draft_only.save()
        from django.contrib.auth.models import Group, Permission
        from wagtail.models import GroupPagePermission
        user = get_user_model().objects.create_user("editor2", password="x" * 14)
        group = Group.objects.create(name="Editors two")
        group.permissions.add(Permission.objects.get(codename="access_admin"))
        GroupPagePermission.objects.create(group=group, page=self.page,
                                           permission=Permission.objects.get(
                                               content_type__app_label="wagtailcore", codename="change_page"))
        user.groups.add(group)
        self.client.force_login(user)
        # the page right opens the draft; the collection password still stands in the way
        self.assertEqual(self.client.get(self.url).status_code, 404)


class PlayerStylesOnPhones(TestCase):
    """The phone viewer's two rules that a careless edit would quietly undo.

    Both were real defects found on the live site: a translucent close button that disappeared
    against the navy backdrop and washed out over a pale frame, and a video whose height came from
    its own aspect ratio, so a 9:16 cut sat under the close button and ran past the screen.
    """

    def css(self):
        from django.conf import settings
        return (settings.BASE_DIR / "static/css/additions.css").read_text()

    def phone_block(self):
        css = self.css()
        start = css.index("@media (max-width:860px){")
        return css[start:css.index("\n}", start)]

    def test_a_closed_player_is_not_left_sitting_in_the_page(self):
        """The phone rules give .vmodal a display of its own, and an author rule beats the
        browser's "a closed dialog is hidden". Without the guard below, the closed player stayed
        on the page as a full-screen navy panel over the equipment cards — which is exactly what
        happened on the live site."""
        css = self.css()
        self.assertIn(".vmodal:not([open]){display:none}", css)
        self.assertIn("display:grid", self.phone_block())    # the rule the guard is there for

    def test_the_close_button_is_a_solid_surface(self):
        rule = self.css().split(".vmodal__close{")[1].split("}")[0]
        self.assertIn("background:var(--navy)", rule)
        self.assertIn("border:2px solid var(--white)", rule)
        self.assertNotIn("rgba", rule)              # nothing translucent to vanish into the backdrop

    def test_the_picture_is_measured_against_a_definite_track(self):
        block = self.phone_block()
        self.assertIn("grid-template-rows:minmax(0,1fr)", block)
        self.assertIn("max-block-size:100%", block)
        self.assertNotIn("calc(100dvh - 5rem)", block)   # the old rule the picture could outgrow

    def test_the_close_button_has_a_band_of_its_own_above_the_picture(self):
        block = self.phone_block()
        self.assertIn("padding-block:calc(env(safe-area-inset-top,0px) + 3.75rem)", block)
        # 3.75rem is 60px: the button is 44px tall and sits 12px down, so the picture starts below it
        self.assertIn("inset-block-start:calc(env(safe-area-inset-top,0px) + .75rem)", block)

    def test_a_sideways_phone_sizes_the_poster_from_the_screen_height(self):
        css = self.css()
        self.assertIn("@media (max-width:860px) and (max-height:520px){", css)
        self.assertIn("block-size:68vh", css)
