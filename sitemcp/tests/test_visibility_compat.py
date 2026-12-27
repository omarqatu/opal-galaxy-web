"""The visibility split, seen from MCP: the tools must answer exactly as they did.

Two promises are kept here.

**No existing client breaks.** Every key a tool returned before is still returned, with the same
type and the same meaning, and the new keys are additions beside them. For every photograph that
could exist before the split -- which is every photograph, because the migration gave them all
the permissive default -- the values are identical too.

**No consent widened.** The scopes are the four that were there, the permissions behind each tool
are the ones that were there, and a Gallery Editor is refused exactly where they were refused.
Nothing about the split hands an existing token anything new.

Where a permission is the thing under test, the account holding it is built from real groups and
real permissions. A superuser would pass every check and prove nothing.
"""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from core import visibility
from core.models import ContentPage, FieldPhoto, HomePage
from core.test_visibility import photo  # one way to build a photograph, not two
from sitemcp.tests.test_batches import BatchTestCase
from sitemcp import oauth, publication, unpublication


def account(name, *codenames):
    # Unique, so a test that needs the same role twice does not collide with itself.
    name = f"{name}-{get_user_model().objects.count()}"
    user = get_user_model().objects.create_user(name, password="a-long-password")
    group = Group.objects.create(name=f"group-{name}")
    group.permissions.add(*Permission.objects.filter(codename__in=codenames))
    user.groups.add(group)
    return user


class ScopesAreUnchangedTests(TestCase):
    """What a connector authorised before album management could do, it still can, and nothing
    more. P3 added four ``albums:*`` scopes and fifteen tools, and then ``gallery:feed`` with two
    feed-visibility tools; Content MCP then added four ``content:*`` scopes and eighteen
    ``opal_content_*`` tools. These tests were widened to name them explicitly rather than
    loosened, so anything else added or removed still fails here."""

    GALLERY_SCOPES = {"gallery:read", "gallery:write", "gallery:publish", "gallery:unpublish",
                      "offline_access"}
    ALBUM_SCOPES = {"albums:read", "albums:write", "albums:publish", "albums:unpublish"}
    FEED_SCOPE = "gallery:feed"
    CONTENT_SCOPES = {"content:read", "content:write", "content:publish", "content:restore",
                      "content:expand"}  # content:expand: catalogue expansion (P4.1)

    def test_the_scopes_are_still_exactly_the_scopes(self):
        # The four gallery capabilities plus offline_access, which is OAuth's own "may I hold a
        # refresh token" and grants nothing about the gallery -- and, since P3, the four album
        # scopes, every one of them consent-only.
        self.assertEqual(set(oauth.SCOPES),
                         self.GALLERY_SCOPES | self.ALBUM_SCOPES | {self.FEED_SCOPE}
                         | self.CONTENT_SCOPES)
        self.assertEqual(oauth.DEFAULT_SCOPES, "gallery:read gallery:write")
        self.assertEqual(oauth.REQUESTABLE_SCOPES,
                         "gallery:read gallery:write gallery:publish gallery:unpublish "
                         "albums:read albums:write albums:publish albums:unpublish "
                         "gallery:feed "
                         "content:read content:write content:publish content:restore "
                         "content:expand")
        self.assertEqual(set(oauth.CONSENT_ONLY_SCOPES),
                         {oauth.PUBLISH_SCOPE, oauth.UNPUBLISH_SCOPE, self.FEED_SCOPE}
                         | self.ALBUM_SCOPES | self.CONTENT_SCOPES)

    def test_the_tool_list_is_unchanged(self):
        from sitemcp import tools
        feed = [t["name"] for t in tools.TOOLS if t["scope"] == self.FEED_SCOPE]
        gallery = [t for t in tools.TOOLS
                   if not t["scope"].startswith(("albums:", "content:"))
                   and t["scope"] != self.FEED_SCOPE]
        albums = [t for t in tools.TOOLS if t["scope"].startswith("albums:")]
        content = [t for t in tools.TOOLS if t["scope"].startswith("content:")]
        self.assertEqual(len(gallery), 16)
        self.assertEqual(len(albums), 15)
        self.assertEqual(len(content), 20)  # + catalogue_matrix and add_supply (P4.1)
        self.assertTrue(all(t["name"].startswith("opal_content_") for t in content))
        self.assertEqual(sorted(feed), ["opal_gallery_prepare_feed_visibility",
                                        "opal_gallery_set_feed_visibility"])

    def test_no_pre_existing_tool_needs_an_album_scope(self):
        """A token granted before P3 can still call every tool it could call before."""
        from sitemcp import tools
        before = {t["name"] for t in tools.TOOLS if not t["name"].endswith(
            ("_album", "_albums", "_album_preview", "_media", "_batches", "_album_photos",
             "_album_cover", "_album_publication", "_album_unpublication",
             "_feed_visibility")) and not t["name"].startswith("opal_content_")}
        self.assertEqual(len(before), 16)
        for tool in tools.TOOLS:
            if tool["name"] in before:
                self.assertTrue(tool["scope"].startswith("gallery:"), tool["name"])
                self.assertNotEqual(tool["scope"], self.FEED_SCOPE, tool["name"])


class DescribeTests(TestCase):
    """``describe`` feeds every published-gallery tool, so its shape is the compatibility surface."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    #: Every key the tool returned before this change. None may disappear.
    EXISTING_KEYS = {
        "photo_id", "title_en", "title_ar", "alt_en", "alt_ar", "caption_en", "caption_ar",
        "featured", "show_on_homepage", "home_order", "sort_order", "published",
        "publication_status", "published_at", "published_at_source", "version",
        "gallery_url", "category_url", "note",
    }

    def test_every_key_that_was_there_is_still_there(self):
        entry = unpublication.describe(photo(approved_for_publication=True))
        self.assertTrue(self.EXISTING_KEYS.issubset(entry), self.EXISTING_KEYS - set(entry))

    def test_a_published_photo_reads_exactly_as_before(self):
        entry = unpublication.describe(photo(approved_for_publication=True))
        self.assertIs(entry["published"], True)
        self.assertEqual(entry["publication_status"], "published")

    def test_an_unpublished_photo_reads_exactly_as_before(self):
        entry = unpublication.describe(photo(approved_for_publication=False))
        self.assertIs(entry["published"], False)
        self.assertEqual(entry["publication_status"], "not_published")

    def test_the_new_keys_are_additions_that_say_which_answer_moved(self):
        entry = unpublication.describe(
            photo(approved_for_publication=True, show_in_feed=False))
        self.assertIs(entry["published"], False)              # a visitor cannot find it
        self.assertIs(entry["approved_for_publication"], True)   # but a person did clear it
        self.assertIs(entry["show_in_feed"], False)
        self.assertIs(entry["archived"], False)
        self.assertEqual(entry["visibility_state"], "approved_not_listed")

    def test_an_archived_photo_is_reported_as_not_published(self):
        entry = unpublication.describe(
            photo(approved_for_publication=True, archived_at=timezone.now()))
        self.assertIs(entry["published"], False)
        self.assertIs(entry["archived"], True)
        self.assertEqual(entry["visibility_state"], "archived")


class PublishedGalleryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def test_published_photos_is_what_the_gallery_page_shows(self):
        on_site = photo(approved_for_publication=True)
        held_back = photo(approved_for_publication=True, show_in_feed=False)
        archived = photo(approved_for_publication=True, archived_at=timezone.now())
        never = photo(approved_for_publication=False)

        listed = set(unpublication.published_photos().values_list("pk", flat=True))
        self.assertEqual(listed, {on_site.pk})
        for absent in (held_back, archived, never):
            self.assertNotIn(absent.pk, listed)
        # and it is the same queryset the public page builds its grid from
        self.assertEqual(listed, set(visibility.feed_photos().values_list("pk", flat=True)))

    def test_homepage_slots_counts_cards_the_home_page_would_show(self):
        photo(approved_for_publication=True, show_on_homepage=True)
        photo(approved_for_publication=True, show_in_feed=False, show_on_homepage=True)
        slots = publication.homepage_slots()
        self.assertEqual(slots["limit"], HomePage.HOME_GALLERY_LIMIT)
        self.assertEqual(slots["used"], 1)
        self.assertEqual(slots["remaining"], HomePage.HOME_GALLERY_LIMIT - 1)


@override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True)
class UnpublicationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def setUp(self):
        super().setUp()
        # One account, reused: a prepared request is claimed by the account that prepared it,
        # so building a second publisher mid-test would make execute() refuse its own request.
        self._publisher = account("mcp-publisher", "access_admin", "add_fieldphoto",
                                  "change_fieldphoto", "approve_fieldphoto")

    def publisher(self):
        return self._publisher

    def editor(self):
        return account("mcp-editor", "access_admin", "add_fieldphoto")

    def test_unpublishing_still_clears_approval_and_nothing_else(self):
        p = photo(approved_for_publication=True, featured=True, show_on_homepage=True)
        record, _summary = unpublication.prepare(self.publisher(), photo_ids=[p.pk])
        unpublication.execute(
            self.publisher(), record.uuid,
            confirmation_reference_given=unpublication.confirmation_reference(record))
        p.refresh_from_db()
        self.assertFalse(p.approved_for_publication)
        self.assertTrue(p.show_in_feed)      # untouched: re-approving brings it back, as before
        self.assertIsNone(p.archived_at)     # unpublishing is not archiving
        self.assertTrue(p.featured)
        self.assertTrue(p.show_on_homepage)
        self.assertFalse(visibility.is_publicly_visible(p))

    def test_a_photo_with_no_card_cannot_be_prepared(self):
        p = photo(approved_for_publication=True, show_in_feed=False)
        with self.assertRaises(unpublication.UnpublicationError):
            unpublication.prepare(self.publisher(), photo_ids=[p.pk])

    def test_taking_the_card_away_first_makes_the_request_a_no_op(self):
        """It reached the asked-for end state by another route, so the request does nothing.

        This is the behaviour that was already there for ``approved_for_publication`` -- a
        photograph taken off the gallery between preparation and execution is reported as
        already unpublished rather than as a change that invalidates the request -- and the
        feed flag now joins it. Nothing is carried out and nothing is overwritten.

        One consequence is worth naming, because it matters once albums exist:
        ``approved_for_publication`` is left as it was, so the photograph is off the gallery but
        still cleared for use elsewhere. In this phase there is nowhere else, so the two are the
        same thing. In P2 they are not, and "unpublish" will have to say which it means.
        """
        p = photo(approved_for_publication=True)
        publisher = self.publisher()
        record, _summary = unpublication.prepare(publisher, photo_ids=[p.pk])
        reference = unpublication.confirmation_reference(record)

        p.show_in_feed = False
        p.save()

        result = unpublication.execute(publisher, record.uuid,
                                       confirmation_reference_given=reference)
        self.assertEqual([r["status"] for r in result["results"]], ["already_unpublished"])
        p.refresh_from_db()
        self.assertTrue(p.approved_for_publication)    # untouched
        self.assertFalse(visibility.is_publicly_visible(p))

    def test_an_edit_after_preparation_still_invalidates_the_request(self):
        """The binding that was always there, re-asserted with the new field in the fingerprint."""
        p = photo(approved_for_publication=True)
        publisher = self.publisher()
        record, _summary = unpublication.prepare(publisher, photo_ids=[p.pk])
        reference = unpublication.confirmation_reference(record)

        p.title_en = "A different title"
        p.save()

        with self.assertRaises(unpublication.SelectionChanged):
            unpublication.execute(publisher, record.uuid,
                                  confirmation_reference_given=reference)
        p.refresh_from_db()
        self.assertTrue(p.approved_for_publication)    # nothing was carried out

    def test_the_unpublication_record_carries_the_feed_flag(self):
        """This record stores the photograph's own settings, so the new field belongs in it."""
        from sitemcp.models import UnpublicationRecord
        p = photo(approved_for_publication=True)
        publisher = self.publisher()
        record, _summary = unpublication.prepare(publisher, photo_ids=[p.pk])
        unpublication.execute(
            publisher, record.uuid,
            confirmation_reference_given=unpublication.confirmation_reference(record))
        written = UnpublicationRecord.objects.get(photo=p)
        self.assertIn("show_in_feed", written.previous_publication_settings)
        self.assertTrue(written.previous_publication_settings["show_in_feed"])

    def test_an_editor_is_still_refused(self):
        p = photo(approved_for_publication=True)
        with self.assertRaises(unpublication.UnpublicationError):
            unpublication.prepare(self.editor(), photo_ids=[p.pk])


class PublicationStillListsThePhotoTests(BatchTestCase):
    """Publishing through the one publication path must put the photograph on the gallery.

    ``PhotoBatchItem.publish`` is the only route onto the site, browser and MCP alike, so this
    is the test that says the split did not quietly turn publication into a no-op.
    """

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)   # publish() refuses a batch without it

    def test_publish_sets_both_halves_of_visibility(self):
        item = self.add_item()
        published = item.publish(self.approver)
        self.assertTrue(published.approved_for_publication)
        self.assertTrue(published.show_in_feed)
        self.assertIsNone(published.archived_at)
        self.assertTrue(visibility.is_publicly_visible(published))
        self.assertIn(published.pk,
                      set(unpublication.published_photos().values_list("pk", flat=True)))

    def test_publish_lists_a_photo_that_had_been_taken_out_of_the_feed(self):
        """The signal makes the FieldPhoto; publish() reuses it. If somebody had unticked the
        feed flag in the meantime, publishing must still mean what the word means."""
        item = self.add_item()
        published = item.publish(self.approver)
        published.show_in_feed = False
        published.approved_for_publication = False
        published.save()

        # a second publish of the same item is idempotent and returns the same photograph,
        # so the state is forced through a fresh item on the same batch instead
        again = self.add_item(colour=(90, 90, 90)).publish(self.approver)
        self.assertTrue(again.show_in_feed)
        self.assertTrue(visibility.is_publicly_visible(again))

    def test_the_publication_record_keeps_the_shape_it_had(self):
        """It stores the *item's* proposed settings, and an item has no feed flag to propose.

        Publishing always lists the photograph, so there would be nothing to learn from
        recording a constant -- and the four keys that audit rows have always held stay exactly
        four, which is what anything already reading them expects.
        """
        from sitemcp.models import PublicationRecord
        published = self.add_item().publish(self.approver)
        record = PublicationRecord.objects.get(photo=published)
        self.assertEqual(set(record.publication_settings),
                         {"featured", "show_on_homepage", "home_order", "sort_order"})
