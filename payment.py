"""Klien API pembayaran untuk bot Telegram. Cukup salin file ini ke proyek bot Anda.

========================================================================================
PANDUAN
========================================================================================

1. PASANG (Python 3.10+)

    pip install httpx segno

2. ISI KONFIGURASI di environment / .env proyek bot

    PAYMENT_API_URL=https://api.domainanda.com
    PAYMENT_API_KEY=isi-dengan-APP_API_KEY-dari-/etc/pay.env
    PAYMENT_USERNAME=username-tiptap-anda

   Pakai https, dan jangan tulis API key langsung di kode. File .env tidak dibaca otomatis:
   muat dulu, misalnya dengan python-dotenv (load_dotenv()), sebelum membuat PaymentClient.

3. TES KONEKSI (tidak membuat pembayaran)

    python payment.py

4. DAFTAR FUNGSI

    client = PaymentClient()                       # baca dari environment
    await client.ping()                            # GET  /
    await client.create(10_000)                    # POST /api/v1/tiptap
    await client.check(payment_id)                 # GET  /api/v1/tiptap/{tip_id}
    await client.wait(payment_id)                  # cek berulang sampai paid / expired
    await client.list_tips(limit=20, offset=0)     # GET  /api/v1/tiptap
    await client.avatar_options()                  # GET  /api/v1/avatar/options
    await client.random_avatar()                   # GET  /api/v1/avatar/random
    await client.random_payer(category="rispek")   # GET  /api/v1/payer/random
    await client.close()                           # panggil saat bot berhenti

   POST /webhooks/tiptap/{token} sengaja tidak ada: itu hanya dipanggil oleh TipTap.

5. ALUR DI BOT

    payment = await client.create(10_000, message="Order 123")
    # a. Simpan payment.id, id user Telegram, dan nominalnya di database bot.
    # b. Kirim payment.qr_png() ke user, sebutkan payment.total (sudah termasuk biaya).
    result = await client.wait(payment.id)
    # c. Serahkan barang HANYA bila result.is_paid_for(10_000) bernilai True.

6. CONTOH aiogram 3

    import asyncio
    import os
    from aiogram import Bot, Dispatcher, F
    from aiogram.filters import Command
    from aiogram.types import BufferedInputFile, Message
    from payment import PaymentClient, PaymentError

    client = PaymentClient()
    dp = Dispatcher()
    tasks = set()
    PRICE = 10_000

    async def finish(message: Message, payment_id: str):
        try:
            result = await client.wait(payment_id)
        except PaymentError:
            await message.answer("Status belum bisa dicek, hubungi admin.")
            return
        if result.is_paid_for(PRICE):
            await message.answer("Pembayaran berhasil, terima kasih!")
            # TODO: serahkan barang, satu kali saja per payment_id
        elif result.is_expired:
            await message.answer("QRIS kedaluwarsa. Ketik /beli untuk membuat yang baru.")
        else:
            await message.answer("Pembayaran perlu diperiksa admin.")

    @dp.message(Command("beli"), F.chat.type == "private")
    async def buy(message: Message):
        try:
            payment = await client.create(PRICE, message=f"Order {message.message_id}")
        except PaymentError:
            await message.answer("Pembayaran sedang bermasalah, coba lagi nanti.")
            return
        # TODO: simpan payment.id + message.from_user.id di database
        await message.answer_photo(
            BufferedInputFile(payment.qr_png(), "qris.png"),
            caption=f"Bayar Rp{payment.total:,}\\nBerlaku sampai {payment.expires_wib} WIB",
        )
        task = asyncio.create_task(finish(message, payment.id))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def main():
        async with client:
            await dp.start_polling(Bot(os.environ["BOT_TOKEN"]))

    asyncio.run(main())

   python-telegram-bot 20+: alurnya sama. Kirim gambar dengan
   update.message.reply_photo(payment.qr_png(), caption=...), dan jalankan pengecekan dengan
   context.application.create_task(finish(update, payment.id)).

7. PENTING

   - create() tidak pernah diulang otomatis. Setiap panggilan yang berhasil membuat tagihan baru.
     Kalau muncul PaymentUnavailable, tagihannya mungkin sudah terbuat tetapi id-nya tidak
     diterima. Beri tahu user agar mencoba lagi, jangan diulang diam-diam.
   - wait() hilang bila bot dimatikan. Saat bot menyala lagi, panggil check() atau wait() untuk
     semua pembayaran di database yang belum selesai.
   - "expired" masih bisa berubah menjadi "paid" bila user membayar di menit terakhir. Kalau
     user protes sudah membayar, panggil check() sekali lagi.
   - Jangan hanya melihat status "paid": tip percobaan juga dihitung paid. is_paid_for() sudah
     memeriksa percobaan, mata uang, dan nominal.
   - Tandai pesanan yang sudah diserahkan, supaya barang tidak terkirim dua kali.
"""

from __future__ import annotations

import asyncio
import io
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx

__all__ = [
    "Payment",
    "PaymentAuthError",
    "PaymentClient",
    "PaymentError",
    "PaymentInvalid",
    "PaymentNotFound",
    "PaymentStatus",
    "PaymentUnavailable",
    "Tip",
]

MIN_AMOUNT = 1_000
MAX_AMOUNT = 10_000_000
WIB = timezone(timedelta(hours=7))


# ---------------------------------------------------------------------------------------
# Error. Tangkap PaymentError untuk menangani semuanya sekaligus.
# ---------------------------------------------------------------------------------------


class PaymentError(Exception):
    """Induk semua error dari file ini."""


class PaymentAuthError(PaymentError):
    """API key salah (401)."""


class PaymentNotFound(PaymentError):
    """Id pembayaran tidak dikenal (404)."""


class PaymentInvalid(PaymentError):
    """Data yang dikirim salah, misalnya nominal di luar batas (422)."""


class PaymentUnavailable(PaymentError):
    """Server atau TipTap sedang bermasalah, atau koneksi gagal."""


# ---------------------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------------------


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@dataclass(frozen=True)
class Tip:
    """Tip yang sudah dibayar."""

    id: str
    amount: float
    net_amount: float | None
    currency: str
    name: str
    message: str
    is_test: bool
    created_at: datetime
    received_at: datetime

    @classmethod
    def _parse(cls, data: dict[str, Any]) -> Tip:
        return cls(
            id=data["id"],
            amount=data["amount"],
            net_amount=data["net_amount"],
            currency=data["currency"],
            name=data["name"],
            message=data["message"],
            is_test=data["is_test"],
            created_at=_time(data["created_at"]),
            received_at=_time(data["received_at"]),
        )


@dataclass(frozen=True)
class Payment:
    """Tagihan yang baru dibuat."""

    id: str
    username: str
    amount: int
    total: int  # yang harus dibayar user: amount + biaya QRIS
    qr_string: str
    expires_at: datetime
    name: str
    message: str
    avatar: dict[str, str]

    @property
    def expires_wib(self) -> str:
        """Batas waktu dalam WIB, misalnya '14:25'."""
        return self.expires_at.astimezone(WIB).strftime("%H:%M")

    def qr_png(self, scale: int = 10) -> bytes:
        """Gambar QR dalam bentuk PNG, siap dikirim ke Telegram."""
        import segno

        buffer = io.BytesIO()
        segno.make(self.qr_string, error="m", micro=False).save(
            buffer, kind="png", scale=scale, border=4
        )
        return buffer.getvalue()


@dataclass(frozen=True)
class PaymentStatus:
    """Hasil pengecekan. `status` berisi 'pending', 'paid', atau 'expired'."""

    id: str
    status: str
    expires_at: datetime | None
    tip: Tip | None

    @property
    def is_pending(self) -> bool:
        return self.status == "pending"

    @property
    def is_expired(self) -> bool:
        return self.status == "expired"

    def is_paid_for(self, amount: int) -> bool:
        """True bila benar-benar lunas: bukan percobaan, IDR, dan nominalnya cukup."""
        return (
            self.status == "paid"
            and self.tip is not None
            and not self.tip.is_test
            and self.tip.currency == "IDR"
            and self.tip.amount >= amount
        )


# ---------------------------------------------------------------------------------------
# Klien
# ---------------------------------------------------------------------------------------


class PaymentClient:
    """Buat satu kali saat bot menyala, lalu pakai bersama-sama."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        username: str | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        base_url = base_url or os.getenv("PAYMENT_API_URL")
        api_key = api_key or os.getenv("PAYMENT_API_KEY")
        if not base_url or not api_key:
            raise ValueError("PAYMENT_API_URL dan PAYMENT_API_KEY wajib diisi")
        self._username = username or os.getenv("PAYMENT_USERNAME")
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"X-API-Key": api_key},
            timeout=30,  # lebih lama dari batas tunggu server ke TipTap (15 detik)
            transport=transport,
        )

    async def __aenter__(self) -> PaymentClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._http.aclose()

    # --- Pembayaran ---

    async def create(
        self,
        amount: int,
        *,
        username: str | None = None,
        name: str | None = None,
        message: str | None = None,
        avatar: dict[str, str] | None = None,
    ) -> Payment:
        """Buat tagihan QRIS. name, message, dan avatar dibuat acak bila tidak diisi."""
        username = username or self._username
        if not username:
            raise PaymentInvalid("username TipTap belum diisi (PAYMENT_USERNAME)")
        if not MIN_AMOUNT <= amount <= MAX_AMOUNT:
            raise PaymentInvalid(f"Nominal harus {MIN_AMOUNT} sampai {MAX_AMOUNT}")
        body = {
            "username": username,
            "amount": amount,
            "name": name,
            "message": message,
            "avatar": avatar,
        }
        data = await self._request(
            "POST", "/api/v1/tiptap", json={k: v for k, v in body.items() if v is not None}
        )
        return Payment(
            id=data["id"],
            username=data["username"],
            amount=data["amount"],
            total=data["total"],
            qr_string=data["qr_string"],
            expires_at=_time(data["expires_at"]),
            name=data["name"],
            message=data["message"],
            avatar=data["avatar"],
        )

    async def check(self, payment_id: str) -> PaymentStatus:
        """Cek status satu kali."""
        data = await self._request("GET", f"/api/v1/tiptap/{quote(payment_id, safe='')}")
        return PaymentStatus(
            id=data["id"],
            status=data["status"],
            expires_at=_time(data["expires_at"]) if data["expires_at"] else None,
            tip=Tip._parse(data["tip"]) if data["tip"] else None,
        )

    async def wait(
        self, payment_id: str, *, interval: float = 5, max_failures: int = 12
    ) -> PaymentStatus:
        """Cek berulang sampai 'paid' atau 'expired'.

        Gangguan sesaat diabaikan; error baru muncul setelah gagal `max_failures` kali beruntun.
        """
        failures = 0
        while True:
            try:
                result = await self.check(payment_id)
            except PaymentUnavailable:
                failures += 1
                if failures >= max_failures:
                    raise
            else:
                failures = 0
                if not result.is_pending:
                    return result
            await asyncio.sleep(interval)

    async def list_tips(self, *, limit: int = 20, offset: int = 0) -> tuple[list[Tip], int]:
        """Tip yang sudah masuk (terbaru dulu) dan jumlah seluruhnya. limit maksimal 100."""
        data = await self._request(
            "GET", "/api/v1/tiptap", params={"limit": limit, "offset": offset}
        )
        return [Tip._parse(item) for item in data["items"]], data["total"]

    # --- Pelengkap ---

    async def ping(self) -> bool:
        """True bila server menyala. Tidak memeriksa API key."""
        await self._request("GET", "/")
        return True

    async def avatar_options(self) -> dict[str, list[dict[str, str]]]:
        """Semua pilihan avatar per bagian, berisi value dan label."""
        return await self._request("GET", "/api/v1/avatar/options")

    async def random_avatar(self) -> dict[str, str]:
        """Avatar acak; hasilnya bisa langsung dipakai di create(avatar=...)."""
        return await self._request("GET", "/api/v1/avatar/random")

    async def random_payer(self, category: str | None = None) -> dict[str, str]:
        """Nama, email, dan pesan acak.

        category: roasting, sindiran, rispek, glazing, atau makian. Kosong = semua.
        """
        params = {"category": category} if category else None
        return await self._request("GET", "/api/v1/payer/random", params=params)

    # --- Internal ---

    async def _request(self, method: str, path: str, **options: Any) -> Any:
        try:
            response = await self._http.request(method, path, **options)
        except httpx.HTTPError as exc:
            raise PaymentUnavailable(f"Server tidak bisa dihubungi: {exc!r}") from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise PaymentUnavailable(
                f"Jawaban server bukan JSON (HTTP {response.status_code})"
            ) from exc
        if response.is_success:
            return data

        detail = data.get("detail", data) if isinstance(data, dict) else data
        message = f"HTTP {response.status_code}: {detail}"
        errors = {401: PaymentAuthError, 404: PaymentNotFound, 422: PaymentInvalid}
        raise errors.get(response.status_code, PaymentUnavailable)(message)


async def _test_connection() -> None:
    async with PaymentClient() as client:
        await client.ping()
        print("Server menyala")
        tips, total = await client.list_tips(limit=5)
        print(f"API key benar, {total} tip tercatat")
        for tip in tips:
            print(f"- {tip.id}  {tip.currency} {tip.amount:,}  {tip.name}")


if __name__ == "__main__":
    try:
        asyncio.run(_test_connection())
    except (PaymentError, ValueError) as error:
        raise SystemExit(f"Gagal: {error}") from None
