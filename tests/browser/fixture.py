"""Content for the home-page dialog regression run: the brand video switched on and four
photographs on the home page, on top of a freshly seeded site.

    python manage.py seed_site
    python manage.py shell < tests/browser/fixture.py

By default the video files are tiny stand-ins (a genuine MP4 header and nothing playable): enough
to check that a request for them is or is not made. They are named PLACEHOLDER_PREFIX + cut, and
that name is the ONLY thing that lets homepage_dialogs.js skip its playback checks, and only on a
local run; any other video that fails to play is a failure. To also check playback and the 25/50/75/complete
analytics events, point these at real, playable files kept OUTSIDE the repository (see README.md):

    OPAL_BROWSER_VIDEO_LANDSCAPE=/path/landscape.mp4
    OPAL_BROWSER_VIDEO_PORTRAIT=/path/portrait.mp4
"""
import os
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from wagtail.documents import get_document_model
from wagtail.images import get_image_model

from core.models import FieldPhoto, HomePage

Document = get_document_model()
Image = get_image_model()
PLACEHOLDER_PREFIX = "opal-browser-placeholder-"   # homepage_dialogs.js matches this name
MP4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41" + bytes(range(256)) * 8


def a_video(cut, env):
    """The file named by the environment variable if there is one, otherwise the stand-in."""
    path = os.environ.get(env)
    if path:
        source = Path(path)
        assert source.is_file(), f"{env}: no such file {path}"
        assert settings.BASE_DIR.resolve() not in source.resolve().parents, \
            f"{env}: keep real video files outside the repository"
        assert "placeholder" not in source.name.lower(), \
            f"{env}: a real file must not be named like a placeholder ({source.name})"
        data, name = source.read_bytes(), f"browser-{cut}-{source.name}"
    else:
        data, name = MP4, f"{PLACEHOLDER_PREFIX}{cut}.mp4"
    doc = Document(title=name)
    doc.file = SimpleUploadedFile(name, data)
    doc.save()
    return doc


# Local test databases only: this publishes a page revision and adds photographs.
assert settings.DEBUG, "refusing to run with DEBUG off"
assert not FieldPhoto.objects.filter(title_en__startswith="Browser check").exists(), "already loaded"

images = list(Image.objects.order_by("pk")[:5])
assert len(images) == 5, "seed the site first: python manage.py seed_site"

page = HomePage.objects.first()
page.video_enabled = True
page.video_poster = images[0]
page.video_landscape, page.video_seconds_landscape = a_video("landscape", "OPAL_BROWSER_VIDEO_LANDSCAPE"), 46
page.video_portrait, page.video_seconds_portrait = a_video("portrait", "OPAL_BROWSER_VIDEO_PORTRAIT"), 34
page.save_revision().publish()

for order, image in enumerate(images[1:]):
    FieldPhoto.objects.create(
        image=image, title_en=f"Browser check {order + 1}", title_ar=f"صورة اختبار {order + 1}",
        alt_en=f"Test photograph {order + 1}", alt_ar=f"صورة اختبار {order + 1}",
        approved_for_publication=True, show_in_feed=True, show_on_homepage=True, home_order=order)

page = HomePage.objects.first()
print("brand video ready:", page.brand_video_ready, "| home gallery cards:", len(page.home_gallery()),
      "| video files:", "real" if os.environ.get("OPAL_BROWSER_VIDEO_LANDSCAPE") else "stand-ins")
