#!/usr/bin/env python3
"""Experiments B/C/D: apply a TEMPORARY fixture change to a DISPOSABLE COPY of the checkout.

Usage: exp_fixture_patch.py <disposable copy dir> <B|D>

  B  sitemcp/tests/test_batches.py: BatchTestCase creates its three accounts, the gallery group
     and its permissions once per class (setUpTestData) instead of once per test (setUp).
     The category and the batch stay per test. (Covers experiment C: fewer user creations.)
  D  sitemcp/tests/test_batches.py: photo_bytes() memoises its encoded bytes per argument tuple,
     so identical synthetic photographs are encoded once per process.

The audited checkout is never touched: the script refuses to run on a directory containing .git.
"""
import os, sys

copy, which = sys.argv[1], sys.argv[2]
assert not os.path.exists(os.path.join(copy, ".git")), "refusing to patch a git checkout"
path = os.path.join(copy, "sitemcp/tests/test_batches.py")
src = open(path).read()

if which == "B":
    old_head = '''    def setUp(self):
        from django.contrib.auth.models import Permission
        from wagtail.models import Collection, GroupCollectionPermission
        from django.contrib.auth.models import Group

        self.uploader = User.objects.create_user("uploader", password="x" * 14)
        self.approver = User.objects.create_user("approver", password="x" * 14)
        self.stranger = User.objects.create_user("stranger", password="x" * 14)
'''
    new_head = '''    @classmethod
    def setUpTestData(cls):
        self = cls
        from django.contrib.auth.models import Permission
        from wagtail.models import Collection, GroupCollectionPermission
        from django.contrib.auth.models import Group

        self.uploader = User.objects.create_user("uploader", password="x" * 14)
        self.approver = User.objects.create_user("approver", password="x" * 14)
        self.stranger = User.objects.create_user("stranger", password="x" * 14)
'''
    old_tail = '''        self.category = GalleryCategory.objects.create(name_en="Installations", slug="installations")
        self.batch, self.token = PhotoBatch.start(self.uploader, "December rooftops")
'''
    new_tail = '''    def setUp(self):
        self.category = GalleryCategory.objects.create(name_en="Installations", slug="installations")
        self.batch, self.token = PhotoBatch.start(self.uploader, "December rooftops")
'''
    assert src.count(old_head) == 1 and src.count(old_tail) == 1
    src = src.replace(old_head, new_head).replace(old_tail, "\n" + new_tail)
elif which == "D":
    old = 'def photo_bytes(size=(800, 600), colour=(90, 110, 130), fmt="JPEG", exif=None) -> bytes:'
    new = '''def photo_bytes(size=(800, 600), colour=(90, 110, 130), fmt="JPEG", exif=None) -> bytes:
    key = (tuple(size), tuple(colour), fmt, bytes(exif.tobytes()) if exif is not None else None)
    if key not in _PHOTO_CACHE:
        _PHOTO_CACHE[key] = _photo_bytes_uncached(size, colour, fmt, exif)
    return _PHOTO_CACHE[key]


_PHOTO_CACHE = {}


def _photo_bytes_uncached(size=(800, 600), colour=(90, 110, 130), fmt="JPEG", exif=None) -> bytes:'''
    assert src.count(old) == 1
    src = src.replace(old, new)
open(path, "w").write(src)
print("patched", which, path)
