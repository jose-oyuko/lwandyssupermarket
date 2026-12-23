from django import forms
from django.contrib.auth.forms import PasswordChangeForm as DjangoPasswordChangeForm

from .models import User

PIN_ATTRS = {"inputmode": "numeric", "pattern": "[0-9]*", "autocomplete": "off"}


class LoginForm(forms.Form):
    username = forms.CharField(max_length=150, widget=forms.TextInput(
        attrs={"autocomplete": "username", "autocapitalize": "none", "autofocus": True}))
    password = forms.CharField(strip=False, widget=forms.PasswordInput(
        attrs={"autocomplete": "current-password"}))


class PasswordChangeForm(DjangoPasswordChangeForm):
    def clean_new_password1(self):
        new = self.cleaned_data.get("new_password1")
        if new and self.user.check_password(new):
            raise forms.ValidationError("Choose a password different from the current one.")
        return new


def _clean_pin(value):
    if not value.isdigit() or not 4 <= len(value) <= 6:
        raise forms.ValidationError("The PIN must be 4 to 6 digits.")
    if len(set(value)) == 1:
        raise forms.ValidationError("Do not use the same digit repeated.")
    return value


class PinSetForm(forms.Form):
    """Set or change the screen-lock PIN. Changing an existing PIN needs the password."""

    password = forms.CharField(label="Your password", strip=False, required=False,
                               widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))
    pin1 = forms.CharField(label="New PIN", widget=forms.PasswordInput(attrs=PIN_ATTRS))
    pin2 = forms.CharField(label="New PIN again", widget=forms.PasswordInput(attrs=PIN_ATTRS))

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        if not user.has_pin:
            del self.fields["password"]

    def clean_password(self):
        password = self.cleaned_data.get("password", "")
        if not self.user.check_password(password):
            raise forms.ValidationError("Wrong password.")
        return password

    def clean_pin1(self):
        return _clean_pin(self.cleaned_data["pin1"])

    def clean(self):
        data = super().clean()
        if data.get("pin1") and data.get("pin1") != data.get("pin2"):
            self.add_error("pin2", "The two PINs do not match.")
        return data


class UnlockForm(forms.Form):
    pin = forms.CharField(label="PIN", widget=forms.PasswordInput(
        attrs={**PIN_ATTRS, "autofocus": True}))


class UserCreateForm(forms.Form):
    username = forms.CharField(max_length=150, widget=forms.TextInput(
        attrs={"autocapitalize": "none", "autocomplete": "off"}))
    first_name = forms.CharField(label="Name", max_length=150, required=False)
    role = forms.ChoiceField(choices=User.Role.choices, initial=User.Role.CASHIER)

    def clean_username(self):
        username = self.cleaned_data["username"]
        User.username_validator(username)
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("That username is taken.")
        return username
