import uuid

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import channels, services
from .forms import ClaimForm, HistoryFilterForm, NewPaymentForm
from .models import Payment, Status
from .providers.fake import FakeProvider


def _visible_payment(request, payment_id):
    """Money rule 11: 404 (not 403) so payment ids of others reveal nothing."""
    payment = get_object_or_404(Payment.objects.select_related("initiated_by", "claimed_by"),
                                pk=payment_id)
    if not services.visible_to(request.user, payment):
        raise Http404
    return payment


def _new_form(enabled, data=None):
    return NewPaymentForm(data, enabled_channels=enabled,
                          initial={"form_token": uuid.uuid4()} if data is None else None)


@require_GET
@never_cache
def new_payment(request):
    enabled = channels.enabled_channels()
    return render(request, "payments/new.html", {"form": _new_form(enabled), "enabled": enabled})


@require_POST
def send_stk(request):
    enabled = channels.enabled_channels()
    form = _new_form(enabled, request.POST)
    if form.is_valid():
        data = form.cleaned_data
        try:
            payment = services.start_stk(
                user=request.user, channel=data["channel"], amount=data["amount"],
                phone=data["phone"], form_token=data["form_token"],
                pos_receipt_no=data["pos_receipt_no"], request=request)
            return redirect("payments:detail", payment.pk)
        except services.PhoneBusy as busy:
            form.add_error("phone", "A payment to this phone is still waiting for an answer.")
            if services.visible_to(request.user, busy.payment):
                return render(request, "payments/new.html", {
                    "form": form, "enabled": enabled, "busy": busy.payment}, status=409)
        except LookupError:
            form.add_error("channel", "That channel is not available.")
    return render(request, "payments/new.html", {"form": form, "enabled": enabled}, status=400)


def _panel_context(request, payment):
    return {
        "payment": payment,
        "can_claim": payment.can_be_claimed_by(request.user),
        "claim_form": ClaimForm(initial={"pos_receipt_no": payment.pos_receipt_no}),
        "can_simulate": channels.is_test_mode() and payment.status != Status.PAID,
    }


@require_GET
def detail(request, payment_id):
    payment = _visible_payment(request, payment_id)
    return render(request, "payments/detail.html", _panel_context(request, payment))


@require_GET
def panel(request, payment_id):
    payment = _visible_payment(request, payment_id)
    return render(request, "payments/_panel.html", _panel_context(request, payment))


@require_GET
def status(request, payment_id):
    """Fallback for when the websocket is down (section 10.1, step 6)."""
    payment = _visible_payment(request, payment_id)
    return JsonResponse({"id": payment.pk, "status": payment.status, "claimed": payment.is_claimed})


@require_POST
def claim(request, payment_id):
    payment = _visible_payment(request, payment_id)
    form = ClaimForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Check the receipt number.")
    elif services.claim(payment_id=payment.pk, user=request.user,
                        pos_receipt_no=form.cleaned_data["pos_receipt_no"], request=request):
        messages.success(request, "Settled.")
    else:
        payment.refresh_from_db()
        if payment.status != Status.PAID:
            messages.error(request, "Not settled: this payment is not paid.")
        elif payment.is_claimed:
            messages.error(request, "Not settled: it was already settled.")
        else:
            messages.error(request, "Not settled: only the cashier who sent it can settle it.")
    return redirect("payments:detail", payment.pk)


@require_POST
def simulate(request, payment_id):
    """TEST MODE only: play the customer's part, through the real callback pipeline."""
    if not channels.is_test_mode():
        raise Http404
    payment = _visible_payment(request, payment_id)
    outcome = request.POST.get("outcome")
    if outcome == "no_answer":
        services.mark_unconfirmed(payment, actor=request.user)
    elif payment.request_id and outcome in ("paid", "cancelled", "wrong_amount"):
        body = {
            "paid": lambda: FakeProvider.stk_body(payment, "paid"),
            "cancelled": lambda: FakeProvider.stk_body(payment, "failed", result_code="fake_cancelled"),
            "wrong_amount": lambda: FakeProvider.stk_body(payment, "paid", amount=payment.amount + 1),
        }[outcome]()
        services.receive_callback(FakeProvider(), "stk", body=body,
                                  source_ip=request.META.get("REMOTE_ADDR"))
    if request.headers.get("HX-Request"):
        payment.refresh_from_db()
        return render(request, "payments/_panel.html", _panel_context(request, payment))
    return redirect("payments:detail", payment.pk)


@require_GET
def history(request):
    form = HistoryFilterForm(request.GET or None)
    rows = Payment.objects.select_related("initiated_by", "claimed_by")
    if not request.user.is_admin:
        rows = rows.filter(Q(initiated_by=request.user) | Q(claimed_by=request.user))
    if form.is_valid():
        q = form.cleaned_data["q"].strip()
        if q:
            match = Q(receipt__icontains=q) | Q(pos_receipt_no__icontains=q)
            digits = q.replace(",", "")
            if digits.isdigit():
                match |= Q(amount=int(digits))
            rows = rows.filter(match)
        if form.cleaned_data["day"]:
            rows = rows.filter(created_at__date=form.cleaned_data["day"])
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "payments/history.html",
                  {"form": form, "page": page, "query": query.urlencode()})
