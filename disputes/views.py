from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from accounts.permissions import admin_required
from core.ratelimit import limit
from payments import services as payment_services
from payments.models import Payment

from . import services
from .forms import DecideForm, RaiseDisputeForm
from .models import Dispute


@limit("dispute", rate=10, per=600)
@require_POST
def raise_dispute(request, payment_id):
    payment = get_object_or_404(Payment, pk=payment_id)
    if not payment_services.visible_to(request.user, payment):
        raise Http404
    form = RaiseDisputeForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Say what is wrong (at least 5 characters).")
        return redirect("payments:detail", payment.pk)
    try:
        dispute = services.raise_dispute(payment_id=payment.pk, user=request.user,
                                         reason=form.cleaned_data["reason"], request=request)
    except services.DisputeError as error:
        messages.error(request, str(error))
        return redirect("payments:detail", payment.pk)
    messages.success(request, "Dispute raised. An admin will decide.")
    return redirect("disputes:detail", dispute.pk)


def _visible_dispute(request, dispute_id):
    dispute = get_object_or_404(Dispute.objects.select_related(
        "payment", "raised_by", "resolved_by", "reassigned_to", "payment__initiated_by",
        "payment__claimed_by"), pk=dispute_id)
    if not (request.user.is_admin or dispute.raised_by_id == request.user.pk):
        raise Http404
    return dispute


def _context(request, dispute, form=None):
    can = services.can_decide(dispute, request.user)
    return {
        "dispute": dispute,
        "can_decide": can,
        "waiting_for_other_admin": request.user.is_admin and dispute.is_open and not can,
        "form": (form or DecideForm(cashiers=services.eligible_cashiers(dispute.payment)))
        if can else None,
    }


@require_GET
def detail(request, dispute_id):
    dispute = _visible_dispute(request, dispute_id)
    return render(request, "disputes/detail.html", _context(request, dispute))


@require_GET
def dispute_list(request):
    rows = Dispute.objects.select_related("payment", "raised_by", "resolved_by")
    if not request.user.is_admin:
        rows = rows.filter(raised_by=request.user)
    return render(request, "disputes/list.html", {
        "open": rows.filter(status=Dispute.Status.OPEN).order_by("created_at"),
        "decided": rows.filter(status=Dispute.Status.RESOLVED).order_by("-resolved_at")[:50],
    })


@admin_required
@require_POST
def resolve(request, dispute_id):
    dispute = _visible_dispute(request, dispute_id)
    form = DecideForm(request.POST, cashiers=services.eligible_cashiers(dispute.payment))
    if form.is_valid():
        data = form.cleaned_data
        try:
            services.decide(dispute_id=dispute.pk, admin=request.user, decision=data["decision"],
                            note=data["note"], new_user=data.get("new_user"), request=request)
            messages.success(request, "Decision saved.")
            return redirect("disputes:detail", dispute.pk)
        except services.DisputeError as error:
            form.add_error(None, str(error))
    dispute.refresh_from_db()
    if not services.can_decide(dispute, request.user):
        messages.error(request, "; ".join(form.non_field_errors()) or "Not saved.")
        return redirect("disputes:detail", dispute.pk)
    return render(request, "disputes/detail.html", _context(request, dispute, form), status=400)
