# Bot Telegram Edit Foto AI (Kurigram + fal.ai)

Alur: user kirim foto → foto diedit AI memakai prompt di `prompt.txt` → hasil dikirim balik.
AI yang dipakai: **Nano Banana 3** (Google) lewat **fal.ai**.

## Struktur

| File | Isi |
|---|---|
| `bot.py` | Bot Telegram (Kurigram): terima foto, panggil AI, kirim hasil |
| `ai_editor.py` | Pemanggil AI lewat fal.ai |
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

## Perkiraan biaya (Nano Banana 3 di fal, 1K)

Sekitar $0,04 per foto (± Rp700-an). Saldo fal yang dibeli kedaluwarsa 365 hari setelah pembelian.

## Cara kerja

1. User kirim foto (sebagai foto biasa, bukan file).
2. Bot membalas "⏳ Sedang mengedit foto kamu dengan AI...".
3. Foto + prompt dikirim ke fal.ai.
4. Hasil (JPG) dikirim ke user sebagai foto biasa tanpa caption, pesan "⏳" dihapus. Kalau gagal, pesan "⏳" diganti alasan gagalnya.

Satu user hanya bisa memproses satu foto dalam satu waktu (anti-spam, supaya saldo tidak boros).
Kalau banyak user bersamaan, fal.ai otomatis mengantrekan permintaan.

## Tips prompt

- Sebutkan apa yang **diubah** dan apa yang **dipertahankan**
  (misal: "pertahankan wajah dan pose, ubah latar belakang menjadi pantai").
- Prompt bahasa Inggris biasanya sedikit lebih konsisten, tapi bahasa Indonesia juga bisa.
