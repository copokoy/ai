"""
Modul AI untuk edit foto lewat fal.ai (model: Nano Banana 3 dari Google).
"""

import base64
from typing import Any, Optional

import fal_client
import httpx


GENERIC_MESSAGE = "Layanan edit sedang bermasalah. Coba lagi beberapa saat lagi."


class AIEditError(Exception):
    """str(e) berisi detail untuk log; `user_message` aman ditampilkan ke user."""

    def __init__(self, detail: str, user_message: str = GENERIC_MESSAGE):
        super().__init__(detail)
        self.user_message = user_message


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
            raise self._http_error(e) from e
        except fal_client.FalClientTimeoutError as e:
            raise AIEditError(f"Timeout: {e}", "AI terlalu lama merespons. Coba lagi.") from e
        except (httpx.HTTPError, OSError) as e:
            raise AIEditError(f"Gagal menghubungi fal.ai: {e}") from e

        images = (result or {}).get("images") or []
        url = images[0].get("url") if images else None
        if not url:
            reason = ((result or {}).get("description") or "").strip()
            raise AIEditError(
                f"Tidak ada gambar: {reason or '-'}", reason or "AI tidak mengembalikan gambar. Coba foto lain."
            )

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
    def _http_error(e: "fal_client.FalClientHTTPError") -> AIEditError:
        """Masalah saldo, API key, dan server hanya masuk log. User cukup tahu soal fotonya sendiri."""
        # Error 422 berupa daftar masalah. Field "input" dibuang karena bisa berisi foto user.
        items = [d for d in e.message if isinstance(d, dict)] if isinstance(e.message, list) else []
        text = "; ".join(f"{d.get('type')} {d.get('loc')}: {d.get('msg')}" for d in items) or e.message
        detail = f"HTTP {e.status_code}: {text}"
        types = {d.get("type") for d in items} | {e.error_type}
        if "content_policy_violation" in types:
            return AIEditError(detail, "Foto ini ditolak filter keamanan AI. Coba foto lain.")
        if "no_media_generated" in types:
            return AIEditError(detail, "AI tidak bisa menghasilkan gambar dari foto ini. Coba foto lain.")
        if e.status_code == 429:
            return AIEditError(detail, "Terlalu banyak permintaan. Coba lagi sebentar lagi.")
        return AIEditError(detail)
