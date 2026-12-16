"""
Modul AI untuk edit foto lewat fal.ai (model: Nano Banana 3 dari Google).
"""

import base64
from typing import Any, Optional

import fal_client
import httpx


class AIEditError(Exception):
    """Error yang pesannya aman untuk ditampilkan ke user."""


class FalEditor:
    def __init__(
        self,
        api_key: str,
        model: str = "google/nano-banana-3/edit",
        resolution: Optional[str] = None,  # None = 1K. Bisa "2K" / "4K" (lebih mahal)
        timeout: float = 180,
        client: Any = None,  # bisa diganti saat testing
    ):
        self.model = model
        self.resolution = resolution
        self.timeout = timeout
        self.client = client or fal_client.AsyncClient(key=api_key, default_timeout=timeout)

    async def edit(self, image_bytes: bytes, prompt: str) -> bytes:
        """Kirim foto + prompt ke fal.ai, kembalikan gambar hasil (JPG)."""
        args = {
            "prompt": prompt,
            "image_urls": [fal_client.encode(image_bytes, "image/jpeg")],
            "output_format": "jpeg",  # JPG = format foto biasa di Telegram
            "background": "opaque",   # tanpa latar transparan
            "sync_mode": True,        # hasil langsung dikirim balik, tidak disimpan di riwayat fal
        }
        if self.resolution:
            args["resolution"] = self.resolution

        try:
            result = await self.client.subscribe(self.model, arguments=args, client_timeout=self.timeout)
        except fal_client.FalClientHTTPError as e:
            raise AIEditError(self._error_message(e)) from e
        except fal_client.FalClientTimeoutError as e:
            raise AIEditError("AI terlalu lama merespons. Coba lagi.") from e
        except (httpx.HTTPError, OSError) as e:
            raise AIEditError(f"Gagal menghubungi fal.ai: {e}") from e

        images = (result or {}).get("images") or []
        url = images[0].get("url") if images else None
        if not url:
            reason = ((result or {}).get("description") or "").strip()
            raise AIEditError(reason or "AI tidak mengembalikan gambar. Coba foto lain.")

        # Hasil sync_mode berupa data URI: "data:image/jpeg;base64,...."
        if url.startswith("data:"):
            return base64.b64decode(url.partition(",")[2])

        # Cadangan kalau model tetap mengembalikan link biasa
        try:
            async with httpx.AsyncClient(timeout=60) as http:
                resp = await http.get(url)
                resp.raise_for_status()
        except httpx.HTTPError as e:
            raise AIEditError(f"Gagal mengunduh hasil gambar: {e}") from e
        return resp.content

    @staticmethod
    def _error_message(e: "fal_client.FalClientHTTPError") -> str:
        if isinstance(e.message, list):  # error validasi (422): daftar pesan
            text = "; ".join(str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in e.message)
        else:
            text = str(e.message)
        if any(w in text.lower() for w in ("insufficient", "balance", "locked")):
            return "Saldo fal.ai habis. Isi ulang saldo dulu."
        friendly = {
            401: "API key fal.ai salah atau tidak aktif.",
            403: "Akses ditolak. Cek API key atau saldo fal.ai.",
            429: "Terlalu banyak permintaan. Coba lagi sebentar lagi.",
        }
        return friendly.get(e.status_code, f"{text} (kode {e.status_code})")
