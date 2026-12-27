"""Admin requests that edit objects Content MCP publishes (see ``admin_guard``)."""
from __future__ import annotations

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect

from .admin_guard import StaleAdminForm


class ContentMcpAdminMiddleware:
    """Two focused duties, both for Wagtail admin edit requests only.

    1. The admin page edit view saves a page in several steps (form, revision, publication)
       without an enclosing transaction. A POST to it runs in one transaction here, as Django's
       ``ATOMIC_REQUESTS`` would do for every view, so the form's save-time check against
       Content MCP keeps its row lock until the page is saved and published: an MCP execution
       either committed before (and the stale form is refused) or waits and then finds the page
       changed (and is cancelled). Snippet and settings edit views already save in a transaction.
    2. A ``StaleAdminForm`` raised at save time (an MCP execution committed between validation
       and save) has rolled the save back; it is shown as a message on the reloaded edit page
       instead of a server error.

    Place it last in ``MIDDLEWARE`` so every other middleware's ``process_view`` has run.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        if (request.method != "POST" or match is None
                or match.view_name != "wagtailadmin_pages:edit"):
            return None
        try:
            with transaction.atomic():
                return view_func(request, *view_args, **view_kwargs)
        except StaleAdminForm as problem:
            return self._refused(request, problem)

    def process_exception(self, request, exception):
        if isinstance(exception, StaleAdminForm):
            return self._refused(request, exception)
        return None

    @staticmethod
    def _refused(request, problem):
        messages.error(request, str(problem))
        return redirect(request.get_full_path())
