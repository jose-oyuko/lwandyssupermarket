from .channels import is_test_mode


def payment_mode(request):
    return {"test_mode": is_test_mode()}
