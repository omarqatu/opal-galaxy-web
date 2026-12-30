"""The weekly schedule, the editorial summary and its review reminder, and the LocalBusiness JSON-LD.

The rules under test are the ones an editor can get wrong (a shift that closes before it opens, the
same weekday twice, a closed day with times left behind) and the one a visitor must never be told
wrongly: a site whose hours have not been entered says nothing about being open or closed.
"""
import datetime
import json
import re

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone, translation

from core.models import ContactNumbers, WorkingHours

SAT, SUN, MON, TUE, WED, THU, FRI = range(7)


def dubai(year, month, day, hour, minute=0):
    """A moment in the site's own timezone (Asia/Dubai)."""
    return timezone.make_aware(datetime.datetime(year, month, day, hour, minute))


def t(hour, minute=0):
    return datetime.time(hour, minute)


class WorkingHoursValidationTests(TestCase):
    def row(self, **fields):
        fields.setdefault("weekday", SAT)
        return WorkingHours(**fields)

    def test_an_open_day_needs_both_times(self):
        with self.assertRaises(ValidationError) as caught:
            self.row(opens_at=t(8)).full_clean(exclude=["settings"])
        self.assertIn("opens_at", caught.exception.message_dict)
        with self.assertRaises(ValidationError):
            self.row().full_clean(exclude=["settings"])

    def test_closing_must_be_after_opening(self):
        for opens, closes in ((t(18), t(8)), (t(8), t(8))):
            with self.assertRaises(ValidationError) as caught:
                self.row(opens_at=opens, closes_at=closes).full_clean(exclude=["settings"])
            self.assertIn("closes_at", caught.exception.message_dict)
        self.row(opens_at=t(8), closes_at=t(18)).full_clean(exclude=["settings"])

    def test_a_second_shift_needs_both_of_its_times(self):
        for second in ({"opens_at_2": t(16)}, {"closes_at_2": t(20)}):
            with self.assertRaises(ValidationError) as caught:
                self.row(opens_at=t(8), closes_at=t(13), **second).full_clean(exclude=["settings"])
            self.assertIn("opens_at_2", caught.exception.message_dict)

    def test_the_second_shift_must_come_after_the_first_and_not_overlap_it(self):
        with self.assertRaises(ValidationError) as caught:   # closes before it opens
            self.row(opens_at=t(8), closes_at=t(13), opens_at_2=t(20), closes_at_2=t(16)
                     ).full_clean(exclude=["settings"])
        self.assertIn("closes_at_2", caught.exception.message_dict)
        with self.assertRaises(ValidationError) as caught:   # starts before the first one ends
            self.row(opens_at=t(8), closes_at=t(13), opens_at_2=t(12), closes_at_2=t(20)
                     ).full_clean(exclude=["settings"])
        self.assertIn("opens_at_2", caught.exception.message_dict)
        self.row(opens_at=t(8), closes_at=t(13), opens_at_2=t(13), closes_at_2=t(20)
                 ).full_clean(exclude=["settings"])          # back to back is allowed

    def test_a_closed_day_takes_no_times(self):
        with self.assertRaises(ValidationError) as caught:
            self.row(is_closed=True, opens_at=t(8), closes_at=t(18)).full_clean(exclude=["settings"])
        self.assertIn("is_closed", caught.exception.message_dict)
        self.row(is_closed=True).full_clean(exclude=["settings"])

    def test_every_weekday_is_offered_saturday_first(self):
        # The labels are translated lazily, so each language is named here: read without one, the
        # label came out in whatever language the previous test's last request had left active.
        choices = WorkingHours._meta.get_field("weekday").choices
        with translation.override("en"):
            self.assertEqual([str(label) for _value, label in choices][0], "Saturday")
        with translation.override("ar"):
            self.assertEqual([str(label) for _value, label in choices][0], "السبت")
        self.assertEqual(len(choices), 7)


class WeekdayUniquenessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def test_the_database_refuses_the_same_weekday_twice(self):
        from django.db import IntegrityError, transaction
        contact = ContactNumbers.current()
        WorkingHours.objects.create(settings=contact, weekday=SAT, opens_at=t(8), closes_at=t(18))
        with self.assertRaises(IntegrityError), transaction.atomic():
            WorkingHours.objects.create(settings=contact, weekday=SAT, opens_at=t(9), closes_at=t(17))

    def test_the_admin_refuses_the_same_weekday_twice_with_a_readable_message(self):
        contact = ContactNumbers.current()
        contact.working_hours.add(WorkingHours(weekday=SAT, opens_at=t(8), closes_at=t(18)))
        contact.working_hours.add(WorkingHours(weekday=SAT, opens_at=t(9), closes_at=t(17)))
        with self.assertRaises(ValidationError) as caught:
            contact.full_clean(exclude=["site"])
        self.assertIn("لا يجوز تكرار اليوم نفسه", str(caught.exception))

    def test_rows_are_always_read_saturday_first_whatever_order_they_were_entered(self):
        contact = ContactNumbers.current()
        for day in (WED, SAT, FRI, SUN):
            WorkingHours.objects.create(settings=contact, weekday=day, is_closed=True)
        self.assertEqual([row.weekday for row in ContactNumbers.current().schedule()], [SAT, SUN, WED, FRI])


class OpenNowTests(TestCase):
    """Asia/Dubai, and the boundaries: opening time counts as open, closing time counts as closed."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def schedule(self, per_day):
        contact = ContactNumbers.current()
        contact.working_hours.all().delete()
        for day, fields in per_day.items():
            WorkingHours.objects.create(settings=contact, weekday=day, **fields)
        return ContactNumbers.current()

    def test_an_unentered_schedule_is_unknown_and_never_reported_as_closed(self):
        contact = ContactNumbers.current()
        self.assertFalse(contact.hours_known)
        self.assertIsNone(contact.open_now())
        self.assertIsNone(contact.next_opening())
        self.assertIsNone(contact.today_hours())

    def test_a_schedule_that_says_nothing_about_today_stays_unknown(self):
        # 20 December 2026 is a Sunday; only Saturday has been entered.
        contact = self.schedule({SAT: dict(opens_at=t(8), closes_at=t(18))})
        self.assertIsNone(contact.open_now(dubai(2026, 12, 20, 10)))

    def test_the_boundaries_of_a_single_shift(self):
        contact = self.schedule({SAT: dict(opens_at=t(8), closes_at=t(18))})
        saturday = lambda h, m=0: dubai(2026, 12, 19, h, m)       # noqa: E731 — 19 Dec 2026 is a Saturday
        self.assertFalse(contact.open_now(saturday(7, 59)))
        self.assertTrue(contact.open_now(saturday(8, 0)))          # opening time: open
        self.assertTrue(contact.open_now(saturday(17, 59)))
        self.assertFalse(contact.open_now(saturday(18, 0)))        # closing time: closed
        self.assertFalse(contact.open_now(saturday(23, 59)))

    def test_the_gap_between_two_shifts_is_closed(self):
        contact = self.schedule({SAT: dict(opens_at=t(8), closes_at=t(13),
                                            opens_at_2=t(16), closes_at_2=t(20))})
        saturday = lambda h: dubai(2026, 12, 19, h)                # noqa: E731
        self.assertTrue(contact.open_now(saturday(9)))
        self.assertFalse(contact.open_now(saturday(14)))           # between the shifts
        self.assertTrue(contact.open_now(saturday(17)))
        self.assertFalse(contact.open_now(saturday(21)))

    def test_a_closed_day_is_closed_all_day(self):
        contact = self.schedule({FRI: dict(is_closed=True)})
        self.assertFalse(contact.open_now(dubai(2026, 12, 25, 12)))   # 25 Dec 2026 is a Friday

    def test_the_next_opening_is_found_later_the_same_day_and_then_on_a_later_day(self):
        contact = self.schedule({SAT: dict(opens_at=t(8), closes_at=t(13),
                                            opens_at_2=t(16), closes_at_2=t(20)),
                                  SUN: dict(opens_at=t(9), closes_at=t(17))})
        self.assertEqual(contact.next_opening(dubai(2026, 12, 19, 14)),
                         dubai(2026, 12, 19, 16))                   # the afternoon shift
        self.assertEqual(contact.next_opening(dubai(2026, 12, 19, 21)),
                         dubai(2026, 12, 20, 9))                    # the next day
        self.assertIsNone(contact.next_opening(dubai(2026, 12, 19, 9)))   # already open

    def test_a_week_that_is_closed_throughout_has_no_next_opening(self):
        contact = self.schedule({day: dict(is_closed=True) for day in range(7)})
        self.assertFalse(contact.open_now(dubai(2026, 12, 19, 12)))
        self.assertIsNone(contact.next_opening(dubai(2026, 12, 19, 12)))

    @override_settings(TIME_ZONE="Asia/Dubai")
    def test_the_site_timezone_decides_not_utc(self):
        contact = self.schedule({SAT: dict(opens_at=t(8), closes_at=t(18))})
        # 19 Dec 2026 04:30 UTC is 08:30 in Dubai: open, although UTC still reads before eight.
        moment = datetime.datetime(2026, 12, 19, 4, 30, tzinfo=datetime.timezone.utc)
        self.assertTrue(contact.open_now(timezone.localtime(moment)))


class CompactSummaryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def test_neighbouring_days_with_the_same_hours_are_grouped_and_others_are_not(self):
        contact = ContactNumbers.current()
        for day in range(SAT, FRI):
            WorkingHours.objects.create(settings=contact, weekday=day, opens_at=t(8), closes_at=t(18))
        WorkingHours.objects.create(settings=contact, weekday=FRI, is_closed=True)
        groups = ContactNumbers.current().compact_hours()
        self.assertEqual([(g["first"].weekday, g["last"].weekday) for g in groups], [(SAT, FRI - 1), (FRI, FRI)])

    def test_a_different_day_in_the_middle_breaks_the_run(self):
        contact = ContactNumbers.current()
        for day in (SAT, SUN):
            WorkingHours.objects.create(settings=contact, weekday=day, opens_at=t(8), closes_at=t(18))
        WorkingHours.objects.create(settings=contact, weekday=MON, opens_at=t(9), closes_at=t(14))
        for day in (TUE, WED):
            WorkingHours.objects.create(settings=contact, weekday=day, opens_at=t(8), closes_at=t(18))
        groups = ContactNumbers.current().compact_hours()
        self.assertEqual([(g["first"].weekday, g["last"].weekday) for g in groups],
                         [(SAT, SUN), (MON, MON), (TUE, WED)])

    def test_a_gap_in_the_week_breaks_the_run_even_with_the_same_hours(self):
        contact = ContactNumbers.current()
        for day in (SAT, WED):                                  # Sunday to Tuesday not entered
            WorkingHours.objects.create(settings=contact, weekday=day, opens_at=t(8), closes_at=t(18))
        groups = ContactNumbers.current().compact_hours()
        self.assertEqual([(g["first"].weekday, g["last"].weekday) for g in groups], [(SAT, SAT), (WED, WED)])

    def test_two_shift_days_group_only_with_days_that_keep_both_shifts(self):
        contact = ContactNumbers.current()
        both = dict(opens_at=t(8), closes_at=t(13), opens_at_2=t(16), closes_at_2=t(20))
        for day in (SAT, SUN):
            WorkingHours.objects.create(settings=contact, weekday=day, **both)
        WorkingHours.objects.create(settings=contact, weekday=MON, opens_at=t(8), closes_at=t(13))
        groups = ContactNumbers.current().compact_hours()
        self.assertEqual([(g["first"].weekday, g["last"].weekday) for g in groups], [(SAT, SUN), (MON, MON)])


class SummaryReviewReminderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def contact(self):
        return ContactNumbers.current()

    def test_a_site_with_no_schedule_asks_for_nothing(self):
        self.assertFalse(self.contact().summary_needs_review)

    def test_adding_changing_and_deleting_a_shift_each_raise_the_reminder(self):
        for change in ("add", "change", "delete"):
            with self.subTest(change=change):
                contact = self.contact()
                if change == "add":
                    contact.working_hours.add(WorkingHours(weekday=SAT, opens_at=t(8), closes_at=t(18)))
                elif change == "change":
                    row = contact.working_hours.first()
                    row.closes_at = t(17)
                    contact.working_hours.add(row)      # as the admin formset hands it back
                else:
                    contact.working_hours.remove(contact.working_hours.first())
                contact.save()
                self.assertTrue(self.contact().summary_needs_review, change)
                # confirmed without retyping the summary
                contact = self.contact()
                contact.mark_summary_reviewed = True
                contact.save()
                self.assertFalse(self.contact().summary_needs_review)
                self.assertFalse(self.contact().mark_summary_reviewed)   # the tick is an action, not a state

    def test_saving_an_unrelated_contact_field_leaves_the_reminder_alone(self):
        contact = self.contact()
        contact.working_hours.add(WorkingHours(weekday=SAT, opens_at=t(8), closes_at=t(18)))
        contact.save()
        contact = self.contact()
        contact.mark_summary_reviewed = True
        contact.save()
        contact = self.contact()
        contact.email = "new@example.com"
        contact.save()
        self.assertFalse(self.contact().summary_needs_review)

    def test_saving_the_same_schedule_again_does_not_raise_it(self):
        contact = self.contact()
        contact.working_hours.add(WorkingHours(weekday=SAT, opens_at=t(8), closes_at=t(18)))
        contact.save()
        contact = self.contact()
        contact.mark_summary_reviewed = True
        contact.save()
        stamped = self.contact().schedule_changed_at
        contact = self.contact()
        contact.save()                                            # no change at all
        self.assertEqual(self.contact().schedule_changed_at, stamped)
        self.assertFalse(self.contact().summary_needs_review)

    def test_changing_the_schedule_and_the_summary_together_leaves_no_reminder(self):
        contact = self.contact()
        contact.working_hours.add(WorkingHours(weekday=SAT, opens_at=t(8), closes_at=t(18)))
        contact.hours_short_en = "Saturday 8:00 – 18:00"
        contact.save()
        self.assertFalse(self.contact().summary_needs_review)

    def test_the_schedule_never_rewrites_or_clears_the_summary(self):
        before = (self.contact().hours_short_en, self.contact().hours_short_ar)
        contact = self.contact()
        for day in range(7):
            contact.working_hours.add(WorkingHours(weekday=day, is_closed=True))
        contact.save()
        self.assertEqual((self.contact().hours_short_en, self.contact().hours_short_ar), before)

    def test_the_reminder_never_blocks_a_save(self):
        contact = self.contact()
        contact.working_hours.add(WorkingHours(weekday=SAT, opens_at=t(8), closes_at=t(18)))
        contact.save()
        self.assertTrue(self.contact().summary_needs_review)
        contact = self.contact()
        contact.full_clean(exclude=["site"])                      # raises nothing
        contact.email = "still@example.com"
        contact.save()
        self.assertEqual(self.contact().email, "still@example.com")


class ContactPageHoursTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def page(self, path="/contact/"):
        return self.client.get(path).content.decode()

    def fill(self):
        contact = ContactNumbers.current()
        for day in range(SAT, FRI):
            WorkingHours.objects.create(settings=contact, weekday=day, opens_at=t(8), closes_at=t(13),
                                        opens_at_2=t(16), closes_at_2=t(20))
        WorkingHours.objects.create(settings=contact, weekday=FRI, is_closed=True)
        ContactNumbers.objects.update(working_hours_note_en="Closed on public holidays.",
                                      working_hours_note_ar="مغلق في العطل الرسمية.")

    def test_nothing_is_rendered_until_a_schedule_is_entered(self):
        html = self.page()
        for never in ('id="working-hours"', "hours__list", "Open now", "Closed now"):
            self.assertNotIn(never, html)

    def test_the_weekly_schedule_the_note_and_the_status_are_shown_in_both_languages(self):
        self.fill()
        html = self.page()
        self.assertIn('id="working-hours"', html)
        self.assertEqual(html.count('class="hours__row'), 7)
        self.assertIn("Saturday", html)
        self.assertIn("08:00 – 13:00", html)
        self.assertIn("16:00 – 20:00", html)                       # both shifts, not just the first
        self.assertIn("Closed", html)
        self.assertIn("Closed on public holidays.", html)
        arabic = self.page("/ar/contact/")
        self.assertIn("السبت", arabic)
        self.assertIn("الجمعة", arabic)
        self.assertIn("مغلق في العطل الرسمية.", arabic)
        self.assertIn('class="hours__row', arabic)

    def test_the_times_stay_left_to_right_on_the_arabic_page(self):
        self.fill()
        row = self.page("/ar/contact/").split('class="hours__row')[1].split("</div>")[0]
        self.assertIn('<span class="ltr">', row)

    def test_a_note_with_no_schedule_is_not_shown_on_its_own(self):
        ContactNumbers.objects.update(working_hours_note_en="Closed on public holidays.")
        self.assertNotIn("Closed on public holidays.", self.page())


class LocalBusinessJsonLdTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def data(self, path="/"):
        html = self.client.get(path).content.decode()
        return json.loads(html.split('application/ld+json">')[1].split("</script>")[0])

    def test_one_entity_per_page_with_the_same_id_everywhere(self):
        ids = set()
        for path in ("/", "/ar/", "/contact/", "/about/", "/products/wall/", "/brands/carrier/"):
            html = self.client.get(path).content.decode()
            self.assertEqual(html.count('application/ld+json'), 1, path)
            self.assertEqual(html.count('"@type":"LocalBusiness"'), 1, path)
            ids.add(self.data(path)["@id"])
        self.assertEqual(ids, {"https://opalgalaxy.ae/#localbusiness"})

    def test_the_verified_values_are_published_and_nothing_else_is_invented(self):
        data = self.data()
        self.assertEqual(data["name"], "Opal Galaxy Air Condition Trading L.L.C")
        self.assertEqual(data["telephone"], "+971541981593")
        self.assertEqual(data["email"], "info@opalgalaxy.ae")
        self.assertEqual(data["address"], {"@type": "PostalAddress",
                                           "streetAddress": "St152 – Port Saeed, Deira, Dubai – UAE"})
        for invented in ("geo", "latitude", "longitude", "aggregateRating", "priceRange", "openingHours"):
            self.assertNotIn(invented, data)

    def test_opening_hours_come_from_the_schedule_alone_and_cover_every_shift(self):
        self.assertNotIn("openingHoursSpecification", self.data())   # the summary text is never parsed
        contact = ContactNumbers.current()
        WorkingHours.objects.create(settings=contact, weekday=SAT, opens_at=t(8), closes_at=t(13),
                                    opens_at_2=t(16), closes_at_2=t(20))
        WorkingHours.objects.create(settings=contact, weekday=SUN, opens_at=t(9), closes_at=t(17))
        WorkingHours.objects.create(settings=contact, weekday=FRI, is_closed=True)
        spec = self.data()["openingHoursSpecification"]
        self.assertEqual(spec, [
            {"@type": "OpeningHoursSpecification", "dayOfWeek": "https://schema.org/Saturday",
             "opens": "08:00", "closes": "13:00"},
            {"@type": "OpeningHoursSpecification", "dayOfWeek": "https://schema.org/Saturday",
             "opens": "16:00", "closes": "20:00"},
            {"@type": "OpeningHoursSpecification", "dayOfWeek": "https://schema.org/Sunday",
             "opens": "09:00", "closes": "17:00"},
        ])                                                           # the closed day is left out, not zeroed

    def test_an_empty_value_is_left_out_rather_than_published_blank(self):
        ContactNumbers.objects.update(email="", address_en="", address_ar="", call_number="")
        data = self.data()
        for absent in ("telephone", "email", "address", "hasMap"):
            self.assertNotIn(absent, data)
        self.assertEqual(data["@id"], "https://opalgalaxy.ae/#localbusiness")

    def test_the_maps_link_is_published_as_hasmap_when_it_is_set(self):
        ContactNumbers.objects.update(google_maps_url="https://maps.app.goo.gl/example")
        self.assertEqual(self.data()["hasMap"], "https://maps.app.goo.gl/example")

    def test_a_value_typed_into_the_admin_can_never_become_markup(self):
        ContactNumbers.objects.update(address_en='</script><script>alert(1)</script>')
        html = self.client.get("/").content.decode()
        block = html.split('application/ld+json">')[1].split("</script>")[0]
        self.assertNotIn("</script>", block)
        self.assertNotIn("<script>alert", html)
        self.assertIn("\\u003C", block)
        self.assertEqual(json.loads(block)["address"]["streetAddress"],
                         '</script><script>alert(1)</script>')      # still the value that was stored

class TrackingIsUnchangedTests(TestCase):
    """The contact settings grew, but nothing the click log or the page script depends on moved."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def test_the_whatsapp_number_still_reaches_the_page_the_same_way(self):
        html = self.client.get("/").content.decode()
        self.assertIn('<body data-wa-number="971541981593">', html)
        self.assertNotIn("wa.me", html)                              # built on click, never in the markup
        for link in re.findall(r"<a [^>]*data-wa[ >][^>]*>", html):
            self.assertIn('href="#contact"', link)
        self.assertIn("data-call", html)

    def test_a_landline_is_still_written_to_the_page_as_bare_digits(self):
        ContactNumbers.objects.update(whatsapp_number="97143551234")
        html = self.client.get("/").content.decode()
        self.assertIn('<body data-wa-number="97143551234">', html)

    def test_the_customer_phone_rules_are_untouched_by_the_company_number_rules(self):
        from core.forms import normalize_mobile
        self.assertEqual(normalize_mobile("050 123 4567"), "971501234567")
        self.assertEqual(normalize_mobile("+971 50 123 4567"), "971501234567")
        self.assertEqual(normalize_mobile("97143551234"), "")    # a landline is still not a lead phone
