from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from accounts.models import User

from .models import Payment
from .services import visible_to


def group_name(payment_id):
    return f"payment_{payment_id}"


class PaymentStatusConsumer(AsyncJsonWebsocketConsumer):
    """Live status for one payment (AGENTS.md 10.1). The Origin is checked by
    AllowedHostsOriginValidator in config/asgi.py before this runs."""

    async def connect(self):
        self.payment_id = self.scope["url_route"]["kwargs"]["payment_id"]
        user = self.scope.get("user")
        self.user_id = user.pk if user is not None and user.is_authenticated else None
        snapshot = await self.snapshot()
        if snapshot is None:
            await self.close(code=4403)
            return
        self.group = group_name(self.payment_id)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()
        # Sent at once, so a result that arrived before the socket opened is not missed.
        await self.send_json(snapshot)

    async def disconnect(self, code):
        if getattr(self, "group", None):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def payment_status(self, event):
        snapshot = await self.snapshot()  # the database is the truth, not the event
        if snapshot is None:
            await self.close(code=4403)
            return
        await self.send_json(snapshot)

    @database_sync_to_async
    def snapshot(self):
        if self.user_id is None:
            return None
        user = User.objects.filter(pk=self.user_id, is_active=True).first()
        payment = Payment.objects.filter(pk=self.payment_id).first()
        if user is None or payment is None or not visible_to(user, payment):
            return None
        return {"id": payment.pk, "status": payment.status, "claimed": payment.is_claimed}
