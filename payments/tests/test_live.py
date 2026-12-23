"""Websocket status, NOTIFY and concurrent claims. These need real commits, so they use
TransactionTestCase."""

import json
import threading

import psycopg
from asgiref.sync import async_to_sync
from asgiref.testing import ApplicationCommunicator
from channels.auth import AuthMiddlewareStack
from channels.routing import URLRouter
from django.db import close_old_connections, connection, transaction
from django.test import Client, TransactionTestCase

from accounts.tests.helpers import make_admin, make_user
from core.routing import websocket_urlpatterns
from payments import listener, services
from payments.models import Status
from payments.providers.fake import FakeProvider

from .helpers import ALL_FAKE, make_payment

APP = AuthMiddlewareStack(URLRouter(websocket_urlpatterns))


def session_cookie(user):
    client = Client()
    client.force_login(user)
    return [(b"cookie", f"sessionid={client.cookies['sessionid'].value}".encode())]


class Socket(ApplicationCommunicator):
    """A minimal websocket test client (channels.testing needs daphne, which we do not use)."""

    def __init__(self, path, headers):
        super().__init__(APP, {"type": "websocket", "path": path, "query_string": b"",
                               "headers": headers, "subprotocols": []})

    async def connect(self):
        await self.send_input({"type": "websocket.connect"})
        return (await self.receive_output(2))["type"] == "websocket.accept"

    async def receive_json_from(self):
        message = await self.receive_output(2)
        assert message["type"] == "websocket.send", message
        return json.loads(message["text"])

    async def disconnect(self):
        await self.send_input({"type": "websocket.disconnect", "code": 1000})
        await self.wait(1)


async def open_socket(payment, headers):
    socket = Socket(f"/ws/payments/{payment.pk}/", headers)
    return socket, await socket.connect()


@ALL_FAKE
class WebsocketTests(TransactionTestCase):
    def setUp(self):
        self.owner = make_user()
        self.payment = make_payment(self.owner)

    def test_owner_gets_the_current_status_at_once(self):
        headers = session_cookie(self.owner)

        async def run():
            socket, connected = await open_socket(self.payment, headers)
            self.assertTrue(connected)
            self.assertEqual(await socket.receive_json_from(),
                             {"id": self.payment.pk, "status": "PENDING", "claimed": False})
            await socket.disconnect()
        async_to_sync(run)()

    def test_status_already_final_when_the_socket_connects(self):
        services.receive_callback(FakeProvider(), "stk",
                                  body=FakeProvider.stk_body(self.payment, "paid"))
        headers = session_cookie(self.owner)

        async def run():
            socket, _ = await open_socket(self.payment, headers)
            self.assertEqual((await socket.receive_json_from())["status"], "PAID")
            await socket.disconnect()
        async_to_sync(run)()

    def test_refused_for_another_cashier_and_for_anonymous(self):
        refused = [session_cookie(make_user("cashier2")), []]

        async def run():
            for headers in refused:
                socket, connected = await open_socket(self.payment, headers)
                self.assertFalse(connected)
        async_to_sync(run)()

    def test_admin_may_watch(self):
        headers = session_cookie(make_admin())

        async def run():
            socket, connected = await open_socket(self.payment, headers)
            self.assertTrue(connected)
            await socket.disconnect()
        async_to_sync(run)()

    def test_change_is_pushed_to_the_open_socket(self):
        headers = session_cookie(self.owner)

        async def run():
            socket, _ = await open_socket(self.payment, headers)
            await socket.receive_json_from()
            # What the listener does when Postgres announces the change.
            await sync_paid(self.payment)
            await listener.forward(json.dumps({"id": self.payment.pk, "status": "PAID"}))
            self.assertEqual((await socket.receive_json_from())["status"], "PAID")
            await socket.disconnect()
        async_to_sync(run)()


async def sync_paid(payment):
    from channels.db import database_sync_to_async

    await database_sync_to_async(services.receive_callback)(
        FakeProvider(), "stk", body=FakeProvider.stk_body(payment, "paid"))


@ALL_FAKE
class NotifyTests(TransactionTestCase):
    def listen(self):
        conn = psycopg.connect(listener._conninfo(), autocommit=True)
        conn.execute(f"LISTEN {services.NOTIFY_CHANNEL}")
        self.addCleanup(conn.close)
        return conn

    def test_committed_change_is_announced_with_id_and_status_only(self):
        payment = make_payment(make_user())
        conn = self.listen()
        services.mark_unconfirmed(payment)
        notes = list(conn.notifies(timeout=3, stop_after=1))
        self.assertEqual(json.loads(notes[0].payload), {"id": payment.pk, "status": "UNCONFIRMED"})

    def test_rolled_back_change_is_not_announced(self):
        payment = make_payment(make_user())
        conn = self.listen()
        try:
            with transaction.atomic():
                services.mark_unconfirmed(payment)
                raise RuntimeError("roll back")
        except RuntimeError:
            pass
        self.assertEqual(list(conn.notifies(timeout=1, stop_after=1)), [])


class ConcurrentClaimTests(TransactionTestCase):
    def race(self, payment, users):
        barrier = threading.Barrier(len(users))
        results = {}

        def attempt(user):
            try:
                barrier.wait()
                results[user.username] = services.claim(payment_id=payment.pk, user=user)
            finally:
                close_old_connections()
                connection.close()

        threads = [threading.Thread(target=attempt, args=(u,)) for u in users]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results

    def test_two_users_claiming_at_once(self):
        payment = make_payment(None, status=Status.PAID, source="manual")
        users = [make_user(f"cashier{i}") for i in range(2)]
        for _ in range(5):
            results = self.race(payment, users)
            self.assertEqual(sorted(results.values()), [False, True])
            payment.refresh_from_db()
            self.assertIn(payment.claimed_by.username, results)
            # reset for the next round (test only; the app never un-claims)
            type(payment).objects.filter(pk=payment.pk).update(claimed_by=None, claimed_at=None)

    def test_same_cashier_double_tap_on_settle(self):
        user = make_user()
        payment = make_payment(user, status=Status.PAID)
        barrier = threading.Barrier(2)
        results = []

        def attempt():
            try:
                barrier.wait()
                results.append(services.claim(payment_id=payment.pk, user=user))
            finally:
                connection.close()

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), [False, True])
