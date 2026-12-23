from functools import wraps

from django.core.exceptions import PermissionDenied


def admin_required(view):
    """Server-side role check (money rule 11). Login itself is enforced by middleware."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not (request.user.is_authenticated and request.user.is_admin):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper
