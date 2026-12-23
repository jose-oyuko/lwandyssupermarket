from .models import AuditLog


def record(action, *, actor=None, obj=None, before=None, after=None, request=None):
    """Write one audit row. Never pass passwords, PINs or other secrets in before/after."""
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None
    return AuditLog.objects.create(
        actor=actor,
        action=action,
        object_type=obj._meta.label_lower if obj is not None else "",
        object_id=str(obj.pk) if obj is not None else "",
        object_repr=str(obj)[:200] if obj is not None else "",
        before=before,
        after=after,
        ip=request.META.get("REMOTE_ADDR") if request is not None else None,
    )
