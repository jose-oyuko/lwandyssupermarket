from django import template

from payments import phones

register = template.Library()


@register.filter
def shillings(value):
    """1250 -> 'KES 1,250'"""
    if value is None:
        return ""
    return f"KES {int(value):,}"


@register.filter
def masked(phone):
    return phones.mask(phone)
