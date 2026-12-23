from django import forms
from django.conf import settings
from django.core.validators import MaxValueValidator

from . import phones
from .models import Channel


class NewPaymentForm(forms.Form):
    amount = forms.IntegerField(label="Amount (KES)", min_value=1, widget=forms.NumberInput(
        attrs={"inputmode": "numeric", "pattern": "[0-9]*", "autocomplete": "off", "autofocus": True}))
    phone = forms.CharField(label="Customer phone", max_length=20, widget=forms.TextInput(
        attrs={"inputmode": "tel", "autocomplete": "off", "placeholder": "07XX XXX XXX"}))
    channel = forms.ChoiceField(label="Pay to", choices=())
    pos_receipt_no = forms.CharField(label="POS receipt number", max_length=40, required=False,
                                     widget=forms.TextInput(attrs={"autocomplete": "off"}))
    form_token = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, *args, enabled_channels=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["amount"].validators.append(MaxValueValidator(settings.SMPAY_MAX_AMOUNT))
        self.fields["channel"].choices = [(c.value, Channel(c).label) for c in enabled_channels]
        if enabled_channels:
            self.fields["channel"].initial = enabled_channels[0].value
        if len(enabled_channels) <= 1:
            self.fields["channel"].widget = forms.HiddenInput()

    def clean_phone(self):
        phone = phones.normalize(self.cleaned_data["phone"])
        if phone is None:
            raise forms.ValidationError("Enter a Safaricom or Airtel number like 0712 345 678.")
        return phone

    def clean_pos_receipt_no(self):
        return self.cleaned_data["pos_receipt_no"].strip() or None


class ClaimForm(forms.Form):
    pos_receipt_no = forms.CharField(label="POS receipt number (optional)", max_length=40,
                                     required=False,
                                     widget=forms.TextInput(attrs={"autocomplete": "off"}))

    def clean_pos_receipt_no(self):
        return self.cleaned_data["pos_receipt_no"].strip() or None


class HistoryFilterForm(forms.Form):
    q = forms.CharField(label="Amount or receipt", required=False, max_length=40)
    day = forms.DateField(label="Day", required=False,
                          widget=forms.DateInput(attrs={"type": "date"}))
