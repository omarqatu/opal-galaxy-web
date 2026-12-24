"""Admin panels that show something rather than edit it."""
from __future__ import annotations

from wagtail.admin.panels import Panel

from . import usage


class PhotoUsagePanel(Panel):
    """"Where used", on a field photograph's edit page.

    A central media library needs this before it needs anything else: reusing a photograph is
    only safe if "what would notice if this went away?" can be answered without reading code.
    The panel is read-only by design -- it answers a question, and a panel that could also act
    on its answer would be a second route to publication beside the one that is guarded.

    It renders nothing on the add form, where there is no photograph to have usage yet.
    """

    class BoundPanel(Panel.BoundPanel):
        template_name = "core/admin/field_photo_usage.html"

        def is_shown(self):
            return bool(getattr(self.instance, "pk", None))

        def get_context_data(self, parent_context=None):
            context = super().get_context_data(parent_context)
            context["summary"] = usage.summary(self.instance)
            return context
