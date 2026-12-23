import re

_DIGITS = re.compile(r"\D")


def normalize(raw):
    """07XX / 01XX / 7XX / 1XX / 2547XX / +2547XX -> 2547XXXXXXXX or 2541XXXXXXXX, else None."""
    digits = _DIGITS.sub("", raw or "")
    if len(digits) == 10 and digits[0] == "0":
        digits = "254" + digits[1:]
    elif len(digits) == 9:
        digits = "254" + digits
    if len(digits) == 12 and digits.startswith(("2547", "2541")):
        return digits
    return None


def mask(phone):
    """2547XXXXX678 -> 07*****678. Shown on screens and written to logs instead of the number."""
    if not phone or len(phone) != 12:
        return "***"
    return "0" + phone[3] + "*****" + phone[-3:]
