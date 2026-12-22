# Contact settings: what moved, and how to go back

The public contact details used to be spread over two settings models. They now live in one place,
**Settings → إعدادات التواصل · Contact settings**, which is the existing `ContactNumbers` model
extended in place. This note records what moved, what was archived, and what rollback depends on.

## Why the model kept its name

`ContactNumbers` kept its class name, its table, its primary keys and its admin URL on purpose.
Migration `core 0015` grants `core.change_contactnumbers` to the **Admin** group; renaming the model
would have dropped that grant and every permission built on it. The user-facing name changed
(`verbose_name`), nothing else did.

## What moved

| From | To |
|---|---|
| `CompanySettings.email` | `ContactNumbers.email` |
| `CompanySettings.address` | `ContactNumbers.address_en` |
| `CompanySettings.hours_short_en` / `_ar` | `ContactNumbers.hours_short_en` / `_ar` |

New on `ContactNumbers`: `address_ar`, `google_maps_url`, `working_hours_note_en` / `_ar`,
`schedule_changed_at`, `summary_reviewed_at`, and the `WorkingHours` child rows (one per weekday,
Saturday first, with an optional second shift).

`CompanySettings` keeps the legal name, short name, tagline, licence, footer about text, social
links, domain label and quote reply text.

## The three migrations

- **`core 0017_contact_settings`** — schema only: the new fields, the new `WorkingHours` table and
  its one-row-per-weekday constraint. Nothing is removed and nothing is written.
- **`core 0018_contact_settings_data`** — copies the four values in the table above, per site, and
  only into fields that are still empty, so anything already typed in the admin wins. It creates no
  `WorkingHours` row: see *The weekly schedule was not guessed* below. Reversing it does nothing,
  because it destroyed nothing.
- **`core 0019_companysettings_contact_cleanup`** — archives the five columns that were not copied,
  then removes all nine old columns from `CompanySettings`.

## The archive, and what rollback depends on

`0019` writes `DATA_DIR/archive/company-contact-columns-<timestamp>.json` before the columns go. It
holds `hours_full_en`, `hours_full_ar`, `phone`, `phone_display` and `whatsapp` — the five values
that have no new home. The folder is **not served**: `MEDIA_ROOT` is `DATA_DIR/media`, and nothing
maps `DATA_DIR/archive` to a URL. This follows the pattern of
[`docs/field-gallery-transition.md`](field-gallery-transition.md).

The file is named for the microsecond it was written, so rolling back and migrating forward again
writes a second archive and leaves the first untouched — second-resolution names were not enough,
because on a fast machine both runs land in the same second. The migration refuses to continue if
the file cannot be written, if a file of that name already exists, or if reading it back does not
return the rows that went in. PostgreSQL runs the migration
in one transaction, so a refusal leaves the columns exactly as they were.

**Rollback depends on that file.** Reversing `0019` restores the four moved values from
`ContactNumbers` (including anything edited since) and the five archived ones from the newest
archive file. Without the file the four moved values still come back, but the five archived columns
come back empty. Keep the archive for as long as rolling back is a possibility.

```bash
python manage.py migrate core 0016   # back to before the move
python manage.py migrate core        # forward again
```

Both directions are exercised against populated data in `core/test_contact_migrations.py`.

## The weekly schedule was not guessed

`seed/opal.json` describes the working hours twice and the two disagree: `hours_short` says
"Saturday – Thursday 8:00 – 18:00" while `hours_full` says "Saturday – Thursday, 8:00 – 18:00 ·
Sunday closed", and Sunday falls inside Saturday–Thursday. No structured schedule can be derived
from that honestly, so none was: the weekly schedule starts empty and **Omar must enter the real
one** in the admin.

Until he does, the site says nothing about opening hours. `open_now()` returns `None`, not `False`:
an unconfigured site is never advertised as closed. The contact page shows no schedule, and the
JSON-LD carries no `openingHoursSpecification`.

## The summary is editorial, and permanent

`hours_short_en` / `hours_short_ar` are free text an editor writes, not a fallback that the
structured schedule replaces. Saving a schedule never rewrites or clears them. The footer shows the
summary and nothing else — never a weekly table, a weekday row or an open/closed badge — and links
to `#working-hours` on the contact page once a schedule exists.

Because the two can drift apart, saving a changed schedule sets `schedule_changed_at`, and the
dashboard then asks for the summary to be reviewed. Editing the summary clears the reminder, and so
does ticking **تمت مراجعة الملخص · Mark as reviewed**, which confirms the text is still right
without retyping it. The reminder never blocks a save.

## Numbers

`call_number` and `whatsapp_number` now accept any international number, landlines included:
digits only, no `+`, no leading zero, country code first — `971541981593` or `97143551234`. The
stored format did not change, so `static/js/site.js` still builds `https://wa.me/<number>` from the
`data-wa-number` attribute at click time, and the click log, the reference codes and the GA4 events
are untouched.

This has nothing to do with the phone number a customer types into the quote form. That one is still
a UAE mobile, validated by `core/forms.py`, and was not changed.

## Structured data

`{% local_business_jsonld %}` in `templates/base.html` publishes one `LocalBusiness` per public page
with a single `@id`, `<CANONICAL_BASE_URL>/#localbusiness`, so every page refers to the same
business. It publishes only what is stored: name, url, telephone, email, address, `hasMap` and
`openingHoursSpecification`. No coordinates, no ratings, no price range, and no hours inferred from
the summary text. Values are escaped so nothing typed in the admin can close the script tag.
