"""Tes alur bot dengan Telegram, fal.ai, dan server pembayaran tiruan."""

import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.update(
    API_ID="1", API_HASH="a", BOT_TOKEN="1:a", FAL_KEY="k", DB_PATH=":memory:",
    PAYMENT_API_URL="https://pay.invalid", PAYMENT_API_KEY="k", PAYMENT_USERNAME="toko", OWNER_ID="",
)  # fmt: skip
sys.path.insert(0, str(Path(__file__).parent.parent))

import fal_client  # noqa: E402

import bot  # noqa: E402
from ai_editor import AIEditError, FalEditor  # noqa: E402
from payment import Payment, PaymentStatus, PaymentUnavailable, Tip  # noqa: E402
from storage import Storage  # noqa: E402

USER = 7
NOW = datetime.now(timezone.utc)


def paid(amount=10_000, is_test=False):
    tip = Tip("t", amount, None, "IDR", "n", "m", is_test, NOW, NOW)
    return PaymentStatus("p1", "paid", None, tip)


EXPIRED = PaymentStatus("p1", "expired", None, None)
PENDING = PaymentStatus("p1", "pending", None, None)


class BotTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.storage = Storage(":memory:", free_credits=2)
        self.app = MagicMock(send_message=AsyncMock(), send_photo=AsyncMock())
        self.payments = MagicMock(check=AsyncMock(), wait=AsyncMock(), create=AsyncMock())
        self.editor = MagicMock(edit=AsyncMock(return_value=b"hasil"))
        for name in ("storage", "app", "payments", "editor"):
            patcher = patch.object(bot, name, getattr(self, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.storage.close)
        self.addCleanup(bot.busy_users.clear)

    def message(self):
        message = MagicMock(reply_photo=AsyncMock())
        message.from_user.id = USER
        message.status = MagicMock(delete=AsyncMock(), edit_text=AsyncMock())
        message.reply = AsyncMock(return_value=message.status)
        message.download = AsyncMock(return_value=MagicMock(getvalue=lambda: b"foto"))
        return message

    def bill(self, payment_id="p1"):
        return self.storage.add_payment(payment_id, USER, USER, 10_000, 5, time.time() + 600)

    # --- Pembayaran ---

    async def test_paid_adds_credits_once(self):
        row = self.bill()
        self.assertTrue(await bot.settle(row, paid()))
        self.assertFalse(await bot.settle(row, paid()))
        self.assertEqual(self.storage.credits(USER), 2 + 5)
        self.app.send_message.assert_awaited_once()

    async def test_wrong_payment_goes_to_review(self):
        for payment_id, result in (("p1", paid(is_test=True)), ("p2", paid(amount=9_999))):
            with self.assertLogs("bot", "ERROR"):
                await bot.settle(self.bill(payment_id), result)
            self.assertIn("admin", self.app.send_message.await_args.args[1])
        self.assertEqual(self.storage.credits(USER), 2)

    async def test_expired_then_paid_via_check(self):
        await bot.settle(self.bill(), EXPIRED)
        self.assertEqual(self.storage.credits(USER), 2)
        self.payments.check.return_value = paid()
        await bot.check_payments(None, self.message())
        self.assertEqual(self.storage.credits(USER), 7)

    async def test_expired_then_paid_after_restart(self):
        await bot.settle(self.bill(), EXPIRED)
        self.payments.wait.return_value = paid()

        async def idle():
            await bot.asyncio.gather(*bot.tasks)

        with (
            patch.object(bot, "idle", idle),
            patch.object(self.storage, "close"),
        ):
            self.app.__aenter__ = self.app.__aexit__ = AsyncMock(return_value=None)
            self.payments.__aenter__ = self.payments.__aexit__ = AsyncMock(return_value=None)
            await bot.main()
        self.assertEqual(self.storage.credits(USER), 7)

    async def test_check_still_pending(self):
        self.bill()
        self.payments.check.return_value = PENDING
        message = self.message()
        await bot.check_payments(None, message)
        self.assertIn("belum masuk", message.reply.await_args.args[0])

    def query(self, credits):
        query = MagicMock(answer=AsyncMock())
        query.from_user.id = query.message.chat.id = USER
        query.matches = [MagicMock(group=lambda _: str(credits))]
        return query

    async def test_buy_saves_bill_and_sends_qr(self):
        self.payments.create.return_value = Payment(
            "p1", "toko", 10_000, 10_100, "QRIS-TES", NOW + timedelta(minutes=10), "n", "m", {}
        )
        self.payments.wait.return_value = paid()
        await bot.choose_package(None, self.query(5))
        self.assertEqual(self.payments.create.await_args.args, (10_000,))
        _, photo = self.app.send_photo.await_args.args
        self.assertTrue(photo.getvalue().startswith(b"\x89PNG"))
        self.assertIn("Rp10.100", self.app.send_photo.await_args.kwargs["caption"])
        await bot.asyncio.gather(*bot.tasks)
        self.assertEqual(self.storage.credits(USER), 7)

    async def test_buy_limits_active_bills_and_never_retries(self):
        self.payments.create.side_effect = PaymentUnavailable("rahasia")
        with self.assertLogs("bot", "ERROR"):
            await bot.choose_package(None, self.query(5))
        self.payments.create.assert_awaited_once()
        self.assertNotIn("rahasia", self.app.send_message.await_args.args[1])
        self.assertFalse(bot.buying_users)

        for payment_id in ("a", "b", "c"):
            self.bill(payment_id)
        await bot.choose_package(None, self.query(5))
        self.payments.create.assert_awaited_once()

    # --- Edit foto ---

    async def test_edit_uses_free_credits_then_stops(self):
        for _ in range(3):
            message = self.message()
            await bot.handle_photo(None, message)
        self.assertEqual(self.editor.edit.await_count, 2)
        self.assertEqual(self.storage.credits(USER), 0)
        self.assertIn("/beli", message.reply.await_args.args[0])

    async def test_failed_edit_keeps_credit_and_hides_detail(self):
        self.editor.edit.side_effect = AIEditError("Saldo fal.ai habis")
        message = self.message()
        with self.assertLogs("bot", "WARNING") as logs:
            await bot.handle_photo(None, message)
        self.assertEqual(self.storage.credits(USER), 2)
        self.assertEqual(self.storage.usage_today(USER), 1)
        self.assertIn("Saldo fal.ai habis", logs.output[0])
        self.assertNotIn("fal.ai", message.status.edit_text.await_args.args[0])

    async def test_daily_limit(self):
        message = self.message()
        with patch.object(bot, "DAILY_LIMIT", 1):
            await bot.handle_photo(None, self.message())
            await bot.handle_photo(None, message)
        self.editor.edit.assert_awaited_once()
        self.assertIn("per hari", message.reply.await_args.args[0])

    async def test_owner_is_free_and_unlimited(self):
        with patch.object(bot, "OWNER_IDS", {USER}), patch.object(bot, "DAILY_LIMIT", 1):
            for _ in range(4):
                await bot.handle_photo(None, self.message())
            message = self.message()
            await bot.balance(None, message)
        self.assertEqual(self.editor.edit.await_count, 4)
        self.assertEqual(self.storage.credits(USER), 2)
        self.assertIn("gratis", message.reply.await_args.args[0])

    async def test_failed_status_message_does_not_lock_user(self):
        message = self.message()
        message.reply.side_effect = RuntimeError("FloodWait")
        with self.assertLogs("bot", "ERROR"):
            await bot.handle_photo(None, message)
        self.assertNotIn(USER, bot.busy_users)

    async def test_failed_status_delete_is_not_reported_as_failure(self):
        message = self.message()
        message.status.delete.side_effect = RuntimeError("gagal")
        with self.assertLogs("bot", "WARNING"):
            await bot.handle_photo(None, message)
        message.status.edit_text.assert_not_awaited()
        self.assertEqual(self.storage.credits(USER), 1)


class EditorErrorTest(unittest.IsolatedAsyncioTestCase):
    async def user_message(self, status, body):
        error = fal_client.FalClientHTTPError(body, status, {}, MagicMock())
        client = MagicMock(subscribe=AsyncMock(side_effect=error))
        with self.assertRaises(AIEditError) as caught:
            await FalEditor("k", client=client).edit(b"x", "p")
        self.assertIn(str(status), str(caught.exception))
        return caught.exception.user_message

    async def test_messages(self):
        for status, body in ((401, "bad key"), (403, "Exhausted balance"), (422, [{"msg": "x", "type": "enum"}])):
            self.assertIn("sedang bermasalah", await self.user_message(status, body))
        rejected = await self.user_message(422, [{"msg": "x", "type": "content_policy_violation"}])
        self.assertIn("filter keamanan", rejected)

    async def test_photo_is_not_logged(self):
        body = [{"msg": "x", "type": "enum", "input": "data:image/jpeg;base64,FOTO"}]
        error = FalEditor._http_error(fal_client.FalClientHTTPError(body, 422, {}, MagicMock()))
        self.assertNotIn("FOTO", str(error))


if __name__ == "__main__":
    unittest.main()
