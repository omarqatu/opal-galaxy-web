# Uploading into an album (P4) — visual review

1440 and 390, `OPAL_GALLERY_ALBUMS_ENABLED=1`, from the throwaway database built out of the
repository's own approved field photographs. No production data was read or written.

**Thirty photographs, two of them made to fail.** The failures are real: Playwright aborted
the 4th and 8th upload mid-flight, the way a phone on a weak connection does.

| | |
|---|---|
| The upload tab | `1-the-upload-tab-*` |
| Thirty uploading, one after another | `2-thirty-uploading-*` |
| Twenty-eight done, two failed | `3-two-failed-*` |
| Retried — thirty of thirty | `4-retried-and-all-thirty-*` |
| Thirty in the album | `5-thirty-in-the-album-*` |
| And none of them approved | `6-none-of-them-approved-*` |

## Why one request per file

Thirty files in one request is one timeout away from losing all thirty. It gives nothing to
show progress against, and no way to retry the two that failed without re-sending the
twenty-eight that did not. So they go one after another and the tab keeps the score.

**Retrying sends only the failures.** Measured, not assumed: in a run with three induced
failures out of ten, the retry made **three** requests and the form ended with ten ids, all
distinct. A photograph that has uploaded is finished with — its id is already in the form, so
it is neither re-sent nor added to the album twice.

## Where the result goes

The form in the tab carries `data-multiple-choice-form`, the same attribute the Search tab's
form carries, so Wagtail's chooser modal ajaxifies it and hands the batch to the album exactly
as it does for photographs ticked off the list. Nothing reaches around the modal's own
machinery.

## What arrives

Unapproved, and with **no card of its own** — `show_in_feed` false. That is the change from
the first version of this PR: the signal leaves `show_in_feed` true, which is right for the
Field gallery's own bulk upload, where photographs are destined for the feed and approving one
has always put it there. It is wrong for a photograph uploaded *into an album*: approving the
album would otherwise also mint a standalone gallery card nobody asked for.

`6-none-of-them-approved-*` is the admin saying so in its own words.

## Mobile

390 is where thirty photographs are actually chosen from, so it is not an afterthought here.
The rows stack name over state rather than squeezing both onto one line, the list follows the
upload in flight, and when the run ends it scrolls back to the **first failure** rather than
leaving the person at the bottom of a list of successes.
