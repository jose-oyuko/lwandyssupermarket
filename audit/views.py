from django.core.paginator import Paginator
from django.shortcuts import render
from django.views.decorators.http import require_GET

from accounts.permissions import admin_required

from .models import AuditLog


@admin_required
@require_GET
def audit_list(request):
    rows = AuditLog.objects.select_related("actor")
    action = request.GET.get("action", "").strip()
    if action:
        rows = rows.filter(action=action)
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    return render(request, "audit/list.html", {"page": page, "action": action})
