from channels.generic.websocket import AsyncJsonWebsocketConsumer


class PingConsumer(AsyncJsonWebsocketConsumer):
    """Proves websockets work through the proxy. Carries no data."""

    async def connect(self):
        await self.accept()
        await self.send_json({"type": "hello"})
