from django import forms

from .models import Dispute


class RaiseDisputeForm(forms.Form):
    reason = forms.CharField(label="What is wrong?", min_length=5, max_length=1000,
                             widget=forms.Textarea(attrs={"rows": 3}))


class DecideForm(forms.Form):
    decision = forms.ChoiceField(choices=[
        (Dispute.Decision.REASSIGNED, "Move to another cashier"),
        (Dispute.Decision.RELEASED, "Release the settlement so it can be settled again"),
        (Dispute.Decision.REJECTED, "Reject: nothing to change"),
    ], widget=forms.RadioSelect)
    new_user = forms.ModelChoiceField(label="Move to", queryset=None, required=False)
    note = forms.CharField(label="Reason (kept in the audit log)", min_length=5, max_length=1000,
                           widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, cashiers=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["new_user"].queryset = cashiers
        self.fields["new_user"].label_from_instance = lambda u: (
            f"{u.username}{' (admin)' if u.is_admin else ''}")

    def clean(self):
        data = super().clean()
        if data.get("decision") == Dispute.Decision.REASSIGNED and not data.get("new_user"):
            self.add_error("new_user", "Choose who it moves to.")
        return data
