from django import forms
from django.contrib.auth import get_user_model
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from accounts.permissions import admin_required

from . import services


class DayForm(forms.Form):
    day = forms.DateField(label="Day", required=False,
                          widget=forms.DateInput(attrs={"type": "date"}))


class ShiftForm(DayForm):
    cashier = forms.ModelChoiceField(label="Cashier", queryset=None, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cashier"].queryset = get_user_model().objects.order_by("username")


def _day(form):
    return (form.cleaned_data.get("day") if form.is_valid() else None) or timezone.localdate()


@require_GET
def shift(request):
    """A cashier sees their own day; an admin can pick any cashier."""
    if request.user.is_admin:
        form = ShiftForm(request.GET or None)
        user = (form.cleaned_data.get("cashier") if form.is_valid() else None) or request.user
    else:
        if "cashier" in request.GET and request.GET["cashier"] not in ("", str(request.user.pk)):
            raise Http404
        form = DayForm(request.GET or None)
        user = request.user
    day = _day(form)
    return render(request, "reports/shift.html",
                  {"form": form, "report": services.shift(user, day)})


@admin_required
@require_GET
def daily(request):
    form = DayForm(request.GET or None)
    return render(request, "reports/daily.html",
                  {"form": form, "report": services.daily(_day(form))})
