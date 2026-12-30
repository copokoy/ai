"""
Bot Telegram edit foto dengan AI + prompt yang sudah disiapkan.
Alur: user kirim foto -> foto diedit AI pakai prompt.txt -> hasil dikirim balik.
Tiap foto memakai 1 kredit. Kredit dibeli lewat /beli dan dibayar dengan QRIS.

Jalankan:  python bot.py
"""

import asyncio
import io
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from pyrogram import Client, filters, idle
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ai_editor import AIEditError, FalEditor
from payment import PaymentClient, PaymentError, PaymentStatus
from storage import Storage

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # pengecekan tagihan tiap 5 detik memenuhi log
log = logging.getLogger("bot")

# ===================== KONFIGURASI =====================
API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["BOT_TOKEN"]
FAL_KEY = os.environ["FAL_KEY"]
AI_MODEL = os.getenv("AI_MODEL", "google/nano-banana-3/edit")
RESOLUTION = os.getenv("RESOLUTION") or None  # kosong = 1K (paling murah)

FREE_CREDITS = int(os.getenv("FREE_CREDITS") or 2)  # kredit gratis untuk user baru
DAILY_LIMIT = int(os.getenv("DAILY_LIMIT") or 20)  # maksimal foto per user per hari
# ID Telegram pemilik bot: gratis tanpa kredit dan tanpa batas harian. Boleh lebih dari satu, pisahkan koma.
OWNER_IDS = {int(x) for x in os.getenv("OWNER_ID", "").split(",") if x.strip()}
PACKAGES = {5: 10_000, 15: 25_000, 35: 50_000}  # jumlah foto: harga (Rp)
MAX_ACTIVE_PAYMENTS = 3  # tagihan belum dibayar per user

BASE_DIR = Path(__file__).parent
PROMPT = (BASE_DIR / "prompt.txt").read_text(encoding="utf-8").strip()
DB_PATH = os.getenv("DB_PATH") or BASE_DIR / "bot.db"
# =======================================================

app = Client("photo_edit_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN, workdir=str(BASE_DIR))
editor = FalEditor(api_key=FAL_KEY, model=AI_MODEL, resolution=RESOLUTION)
payments = PaymentClient()
storage = Storage(DB_PATH, free_credits=FREE_CREDITS)

busy_users: set[int] = set()  # anti-spam: satu user hanya satu foto dalam satu waktu
buying_users: set[int] = set()  # tombol paket yang ditekan berkali-kali hanya membuat satu tagihan
tasks: set[asyncio.Task] = set()  # pengecekan tagihan yang sedang berjalan


def rupiah(amount: int) -> str:
    return f"Rp{amount:,}".replace(",", ".")


def credit_text(user_id: int) -> str:
    return "gratis tanpa batas (pemilik bot)" if user_id in OWNER_IDS else f"{storage.credits(user_id)} foto"


# ===================== PERINTAH =====================


@app.on_message(filters.private & filters.command("start"))
async def start(_, message: Message):
    await message.reply(
        "👋 Halo! Kirimkan foto kamu, nanti saya edit otomatis pakai AI.\n\n"
        f"1 foto = 1 kredit. Kredit kamu sekarang: {credit_text(message.from_user.id)}\n\n"
        "/beli - beli kredit\n"
        "/saldo - lihat sisa kredit\n"
        "/cek - cek pembayaran yang belum masuk"
    )


@app.on_message(filters.private & filters.command("saldo"))
async def balance(_, message: Message):
    await message.reply(f"💳 Kredit kamu: {credit_text(message.from_user.id)}")


@app.on_message(filters.private & filters.command("beli"))
async def buy(_, message: Message):
    buttons = [
        [InlineKeyboardButton(f"{credits} foto - {rupiah(price)}", callback_data=f"beli:{credits}")]
        for credits, price in PACKAGES.items()
    ]
    await message.reply("Pilih paket kredit:", reply_markup=InlineKeyboardMarkup(buttons))


@app.on_message(filters.private & filters.command("cek"))
async def check_payments(_, message: Message):
    """Cek ulang tagihan 24 jam terakhir, misalnya yang dibayar di menit terakhir."""
    rows = storage.unpaid_payments(message.from_user.id)
    if not rows:
        await message.reply("Tidak ada tagihan yang menunggu pembayaran.")
        return

    processed = failed = False
    for row in rows:
        try:
            result = await payments.check(row["id"])
        except PaymentError as e:
            log.warning("Gagal mengecek tagihan %s: %s", row["id"], e)
            failed = True
            continue
        processed |= await settle(row, result)

    if failed:
        await message.reply("Sebagian status pembayaran belum bisa dicek. Coba /cek lagi nanti.")
    elif not processed:
        await message.reply("Pembayaran belum masuk. Kalau baru saja bayar, tunggu sebentar lalu /cek lagi.")


# ===================== PEMBAYARAN =====================


@app.on_callback_query(filters.regex(r"^beli:(\d+)$"))
async def choose_package(_, query: CallbackQuery):
    user_id = query.from_user.id
    credits = int(query.matches[0].group(1))
    price = PACKAGES.get(credits)
    if price is None:
        await query.answer("Paket ini sudah tidak tersedia. Ketik /beli lagi.", show_alert=True)
        return
    if user_id in buying_users:
        await query.answer("Tagihan sedang dibuat, tunggu sebentar.")
        return
    if storage.active_payments(user_id) >= MAX_ACTIVE_PAYMENTS:
        await query.answer(
            "Masih ada beberapa tagihan yang belum dibayar. Bayar salah satunya atau tunggu kedaluwarsa.",
            show_alert=True,
        )
        return

    buying_users.add(user_id)
    try:
        await query.answer("Membuat tagihan...")
        await send_invoice(user_id, query.message.chat.id, credits, price)
    finally:
        buying_users.discard(user_id)


async def send_invoice(user_id: int, chat_id: int, credits: int, price: int) -> None:
    try:
        # name & message diisi supaya server tidak memakai teks acak. Jangan isi data user di sini.
        payment = await payments.create(price, name="Pembeli", message=f"Kredit {credits} foto")
    except PaymentError as e:
        # Jangan diulang otomatis: tagihannya mungkin sudah terbuat.
        log.error("Gagal membuat tagihan untuk user %s: %s", user_id, e)
        await app.send_message(chat_id, "❌ Pembayaran sedang bermasalah. Coba /beli lagi nanti.")
        return

    # Simpan dulu sebelum QR dikirim, supaya pembayaran tidak pernah hilang
    row = storage.add_payment(payment.id, user_id, chat_id, price, credits, payment.expires_at.timestamp())
    watch_payment(row)

    qr = io.BytesIO(payment.qr_png())
    qr.name = "qris.png"
    await app.send_photo(
        chat_id,
        qr,
        caption=(
            f"🧾 {credits} foto\n"
            f"Bayar: {rupiah(payment.total)} (sudah termasuk biaya)\n"
            f"Berlaku sampai {payment.expires_wib} WIB\n\n"
            "Scan QRIS ini. Kredit masuk otomatis setelah pembayaran diterima."
        ),
    )


def watch_payment(row) -> None:
    task = asyncio.create_task(wait_payment(row))
    tasks.add(task)
    task.add_done_callback(tasks.discard)


async def wait_payment(row) -> None:
    try:
        await settle(row, await payments.wait(row["id"]))
    except PaymentError as e:
        log.error("Status tagihan %s belum bisa dicek: %s", row["id"], e)
        await notify(row["chat_id"], "⚠️ Status pembayaran belum bisa dicek. Kalau sudah bayar, ketik /cek nanti.")
    except Exception:
        log.exception("Error tak terduga saat memproses tagihan %s", row["id"])


async def settle(row, result: PaymentStatus) -> bool:
    """Proses hasil pengecekan tagihan. True bila tagihan ini baru saja dibayar."""
    payment_id, chat_id = row["id"], row["chat_id"]

    if result.is_paid_for(row["amount"]):
        if not storage.mark_paid(payment_id):
            return False  # sudah diproses sebelumnya
        log.info("Tagihan %s lunas, user %s mendapat %s kredit", payment_id, row["user_id"], row["credits"])
        await notify(
            chat_id,
            f"✅ Pembayaran diterima! {row['credits']} kredit sudah masuk.\n"
            f"Kredit kamu sekarang: {storage.credits(row['user_id'])}. Silakan kirim foto.",
        )
        return True

    if result.status == "paid":  # tip percobaan, mata uang lain, atau nominal kurang
        if not storage.mark_review(payment_id):
            return False
        log.error("Tagihan %s (user %s) perlu diperiksa: %s", payment_id, row["user_id"], result.tip)
        await notify(chat_id, f"⚠️ Pembayaran kamu perlu diperiksa. Hubungi admin dengan kode ini:\n{payment_id}")
        return True

    if result.is_expired and storage.mark_expired(payment_id):
        await notify(chat_id, "⌛ QRIS kedaluwarsa. Ketik /beli untuk membuat baru, atau /cek kalau sudah bayar.")
    return False


async def notify(chat_id: int, text: str) -> None:
    """Kirim pesan; kegagalannya (misalnya bot diblokir) tidak boleh mengganggu proses lain."""
    try:
        await app.send_message(chat_id, text)
    except Exception as e:
        log.warning("Gagal mengirim pesan ke %s: %s", chat_id, e)


# ===================== EDIT FOTO =====================


@app.on_message(filters.private & filters.photo)
async def handle_photo(_, message: Message):
    user_id = message.from_user.id
    if user_id in busy_users:
        await message.reply("⏳ Foto kamu sebelumnya masih diproses, tunggu sebentar ya.")
        return
    is_owner = user_id in OWNER_IDS
    if not is_owner and storage.credits(user_id) < 1:
        await message.reply("💳 Kredit kamu habis. Ketik /beli untuk membeli kredit.")
        return
    if not is_owner and storage.usage_today(user_id) >= DAILY_LIMIT:
        await message.reply(f"🚫 Batas {DAILY_LIMIT} foto per hari sudah tercapai. Coba lagi besok ya.")
        return

    busy_users.add(user_id)
    status = None
    sent = False
    error = None
    try:
        status = await message.reply("⏳ Sedang mengedit foto kamu dengan AI...")

        # 1. Download foto dari Telegram (langsung ke memori)
        photo = await message.download(in_memory=True)

        # 2. Edit dengan AI + prompt. Percobaan gagal ikut dihitung karena bisa tetap kena biaya.
        storage.add_usage(user_id)
        result = await editor.edit(photo.getvalue(), PROMPT)

        # 3. Kirim hasilnya sebagai foto biasa, tanpa caption. Kredit dipotong setelah terkirim.
        out = io.BytesIO(result)
        out.name = "hasil.jpg"
        await message.reply_photo(out)
        sent = True
        if not is_owner:
            storage.use_credit(user_id)
        log.info("Berhasil edit foto untuk user %s", user_id)

    except AIEditError as e:
        log.warning("AI gagal untuk user %s: %s", user_id, e)
        error = e.user_message
    except Exception:
        log.exception("Error tak terduga untuk user %s", user_id)
        error = "Terjadi kesalahan. Coba lagi beberapa saat lagi."
    finally:
        busy_users.discard(user_id)

    if status is None:
        return
    try:
        if sent:
            await status.delete()
        else:
            await status.edit_text(f"❌ Maaf, foto gagal diedit.\n{error[:300]}\n\nKredit kamu tidak terpotong.")
    except Exception as e:
        log.warning("Gagal memperbarui pesan status untuk user %s: %s", user_id, e)


# ===================== JALANKAN =====================


async def main():
    async with payments:
        async with app:
            # Lanjutkan tagihan yang belum selesai saat bot terakhir dimatikan
            for row in storage.unpaid_payments():
                watch_payment(row)
            log.info("Bot berjalan dengan model %s", AI_MODEL)
            await idle()
            for task in tasks:
                task.cancel()
    storage.close()


if __name__ == "__main__":
    asyncio.run(main())
