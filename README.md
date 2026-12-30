# Bot Telegram Edit Foto AI (Kurigram + fal.ai)

Alur: user kirim foto → foto diedit AI memakai prompt di `prompt.txt` → hasil dikirim balik.
Tiap foto memakai 1 kredit; kredit dibeli lewat QRIS di dalam bot.
AI yang dipakai: **Nano Banana 3** (Google) lewat **fal.ai**.

## Struktur

| File | Isi |
|---|---|
| `bot.py` | Bot Telegram (Kurigram): terima foto, panggil AI, kirim hasil, jual kredit |
| `ai_editor.py` | Pemanggil AI lewat fal.ai |
| `payment.py` | Klien server pembayaran QRIS |
| `storage.py` | Database SQLite: kredit, tagihan, pemakaian harian |
| `tests/` | Tes otomatis |
| `prompt.txt` | Prompt edit kamu |
| `.env.example` | Contoh konfigurasi, salin jadi `.env` |

## Persiapan

1. **API_ID & API_HASH**: login ke https://my.telegram.org → *API development tools*.
2. **BOT_TOKEN**: chat @BotFather → `/newbot`.
3. **FAL_KEY**:
   - Daftar di https://fal.ai
   - Isi saldo di https://fal.ai/dashboard/billing
   - Buat API key di https://fal.ai/dashboard/keys
   - Disarankan: pasang batas pengeluaran (*Spending Controls*) supaya saldo tidak terkuras.
   - Coba prompt kamu dulu di playground: https://fal.ai/models/google/nano-banana-3/edit
4. **Pembayaran**: isi `PAYMENT_API_URL`, `PAYMENT_API_KEY`, dan `PAYMENT_USERNAME` di `.env`
   (panduan lengkap ada di awal `payment.py`).

Butuh Python 3.10 atau lebih baru.

## Instalasi & menjalankan

```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env            # lalu isi nilainya
# edit prompt.txt dengan prompt kamu

python bot.py
```

## Pengaturan (.env)

- `AI_MODEL`: default `google/nano-banana-3/edit`. Bisa diganti model edit lain di fal
  asalkan model itu memakai field `image_urls` (cek di tab API halaman modelnya).
- `RESOLUTION`: kosong = 1K (paling murah). `2K`/`4K` = lebih tajam tapi lebih mahal.
- `OWNER_ID`: ID Telegram pemilik bot (angka, bukan username). Edit gratis tanpa kredit dan tanpa batas harian;
  biaya fal.ai tetap berjalan. Lebih dari satu: pisahkan dengan koma. Restart bot setelah mengubahnya.
- `FREE_CREDITS`: kredit gratis untuk user baru, sekali per akun Telegram (default 2).
- `DAILY_LIMIT`: maksimal foto per user per hari, reset 00.00 WIB (default 20).
- `DB_PATH`: lokasi database (default `bot.db` di folder bot).

## Kredit & pembayaran

| Paket | Harga |
|---|---|
| 5 foto | Rp10.000 |
| 15 foto | Rp25.000 |
| 35 foto | Rp50.000 |

Harga diatur di `PACKAGES` dalam `bot.py`. Biaya QRIS ditambahkan ke total yang dibayar user.

- `/beli`: pilih paket lalu scan QRIS. Kredit masuk otomatis setelah lunas.
- `/saldo`: lihat sisa kredit.
- `/cek`: cek ulang tagihan 24 jam terakhir, misalnya yang dibayar di menit terakhir.

Kredit dipotong setelah hasil terkirim, jadi edit yang gagal tidak mengurangi kredit.
Tagihan yang belum selesai dilanjutkan saat bot dinyalakan lagi.
Pembayaran yang tidak sesuai (nominal kurang atau tip percobaan) dicatat di log untuk diperiksa admin.

**`bot.db` berisi saldo user.** Simpan di disk permanen dan cadangkan secara rutin.

## Tes

```bash
python -m unittest discover tests
```

## Perkiraan biaya (Nano Banana 3 di fal, 1K)

Sekitar $0,04 per foto (± Rp700-an). Saldo fal yang dibeli kedaluwarsa 365 hari setelah pembelian.

## Cara kerja

1. User kirim foto (sebagai foto biasa, bukan file).
2. Bot membalas "⏳ Sedang mengedit foto kamu dengan AI...".
3. Foto + prompt dikirim ke fal.ai.
4. Hasil (JPG) dikirim ke user sebagai foto biasa tanpa caption, pesan "⏳" dihapus. Kalau gagal, pesan "⏳" diganti pesan gagal; detail teknisnya ada di log.

Satu user hanya bisa memproses satu foto dalam satu waktu (anti-spam, supaya saldo tidak boros).
Kalau banyak user bersamaan, fal.ai otomatis mengantrekan permintaan.

## Tips prompt

- Sebutkan apa yang **diubah** dan apa yang **dipertahankan**
  (misal: "pertahankan wajah dan pose, ubah latar belakang menjadi pantai").
- Prompt bahasa Inggris biasanya sedikit lebih konsisten, tapi bahasa Indonesia juga bisa.
