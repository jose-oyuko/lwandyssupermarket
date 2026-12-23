from asgiref.testing import ApplicationCommunicator
from django.test import SimpleTestCase, TestCase, override_settings

from channels.routing import URLRouter
from channels.security.websocket import AllowedHostsOriginValidator

from core.routing import websocket_urlpatterns


class PageTests(TestCase):
    def test_health_checks_database(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_login_page_shows_live_connection(self):
        # Every page has the indicator; the login page is the one anyone can open.
        self.assertContains(self.client.get("/login"), "Live connection")


class WebsocketTests(SimpleTestCase):
    async def open(self, origin):
        scope = {
            "type": "websocket",
            "path": "/ws/ping/",
            "query_string": b"",
            "headers": [(b"host", b"shop.example"), (b"origin", origin)],
        }
        # The validator reads ALLOWED_HOSTS when built, so build it here.
        with override_settings(ALLOWED_HOSTS=["shop.example"]):
            app = AllowedHostsOriginValidator(URLRouter(websocket_urlpatterns))
        socket = ApplicationCommunicator(app, scope)
        await socket.send_input({"type": "websocket.connect"})
        return socket, await socket.receive_output()

    async def test_same_origin_gets_hello(self):
        socket, reply = await self.open(b"https://shop.example")
        self.assertEqual(reply["type"], "websocket.accept")
        self.assertIn("hello", (await socket.receive_output())["text"])
        await socket.send_input({"type": "websocket.disconnect", "code": 1000})
        await socket.wait()

    async def test_foreign_origin_is_rejected(self):
        _, reply = await self.open(b"https://evil.example")
        self.assertEqual(reply["type"], "websocket.close")
