"""
file_storage.py — Penyimpanan file materi Space.

- Produksi (SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY diset):
  file disimpan di Supabase Storage, bucket "uploaded_files". Filesystem
  container Railway bersifat sementara, jadi file yang disimpan di disk
  akan hilang setiap redeploy/restart.
- Dev lokal (tanpa service role key): file disimpan di folder app/uploads
  (TIDAK di app/static, supaya tidak bisa diakses langsung tanpa login).

Nilai yang disimpan di kolom SpaceResource.file_or_link_url:
  "storage:<path>"  -> file di Supabase Storage
  "local:<path>"    -> file di app/uploads
  "https://..."     -> tautan eksternal
  "/static/uploads/..." -> data lama sebelum perubahan ini

Browser tidak pernah menerima URL file secara langsung. Tombol "Buka / Unduh"
mengarah ke route yang mengecek keanggotaan Space, lalu route itu membuat
signed URL Supabase yang berlaku sebentar.
"""
import logging
import os
import re
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Optional

from fastapi import UploadFile

from app.services.supabase_client import supabase_admin

logger = logging.getLogger(__name__)

BUCKET = os.getenv("SUPABASE_STORAGE_BUCKET", "uploaded_files")
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "20"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
SIGNED_URL_TTL_SECONDS = 300
LOCAL_DIR = "app/uploads"

STORAGE_PREFIX = "storage:"
LOCAL_PREFIX = "local:"
LEGACY_STATIC_PREFIX = "/static/uploads/"

# Hanya tipe file yang aman. HTML, SVG, JS, dll. sengaja tidak diizinkan
# karena bisa berisi script yang berjalan di browser orang yang membukanya.
# Tipe teks dipaksa text/plain supaya tidak pernah dirender sebagai halaman.
ALLOWED_TYPES = {
    ".pdf": "application/pdf",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".py": "text/plain; charset=utf-8",
    ".ipynb": "application/json",
    ".json": "application/json",
    ".zip": "application/zip",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
ALLOWED_EXTENSIONS_LABEL = ", ".join(ext.lstrip(".").upper() for ext in ALLOWED_TYPES)

# Tipe yang boleh dibuka langsung di tab browser; sisanya diunduh.
INLINE_TYPES = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".txt", ".md", ".py"}


class UploadError(Exception):
    """Pesan error untuk ditampilkan ke user di form tambah materi."""


@dataclass
class StoredFile:
    """Hasil resolve file: salah satu dari redirect_url atau local_path terisi."""
    redirect_url: Optional[str] = None
    local_path: Optional[str] = None
    media_type: Optional[str] = None
    download_name: Optional[str] = None
    inline: bool = False


def storage_enabled() -> bool:
    return supabase_admin is not None


def _extension(filename: str) -> str:
    return os.path.splitext(filename)[1].lower()


def _safe_filename(filename: str) -> str:
    """'[2026] Soal TK 1.pdf' -> '2026_Soal_TK_1.pdf' (aman untuk key Storage)."""
    name = os.path.basename(filename or "")
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    stem, ext = os.path.splitext(name)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_")[:80] or "file"
    return f"{stem}{ext.lower()}"


def _display_name(key: str) -> str:
    """Buang prefix acak 'a1b2c3d4e5_' dari nama file yang disimpan."""
    base = os.path.basename(key)
    return base.split("_", 1)[1] if "_" in base else base


def save_upload(space_id: int, upload: UploadFile) -> str:
    """
    Validasi lalu simpan file upload. Return nilai untuk file_or_link_url.
    Raise UploadError dengan pesan yang ramah jika gagal.
    """
    ext = _extension(upload.filename or "")
    if ext not in ALLOWED_TYPES:
        raise UploadError(
            f"Tipe file tidak diizinkan. Gunakan salah satu: {ALLOWED_EXTENSIONS_LABEL}."
        )

    data = upload.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadError(f"Ukuran file maksimal {MAX_UPLOAD_MB} MB.")
    if not data:
        raise UploadError("File kosong.")

    key = f"space_{space_id}/{uuid.uuid4().hex[:10]}_{_safe_filename(upload.filename)}"
    content_type = ALLOWED_TYPES[ext]

    if storage_enabled():
        try:
            supabase_admin.storage.from_(BUCKET).upload(
                key, data, {"content-type": content_type, "upsert": "false"}
            )
        except Exception:
            logger.exception("Upload ke Supabase Storage gagal (bucket=%s, key=%s)", BUCKET, key)
            raise UploadError("Gagal mengunggah file ke penyimpanan. Coba lagi beberapa saat lagi.")
        return STORAGE_PREFIX + key

    dest = os.path.join(LOCAL_DIR, *key.split("/"))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as fh:
        fh.write(data)
    return LOCAL_PREFIX + key


def resolve_file(value: str) -> Optional[StoredFile]:
    """
    Ubah nilai file_or_link_url menjadi cara membuka file.
    Return None jika file tidak tersedia (misalnya file lokal lama yang
    sudah hilang karena redeploy).
    """
    if not value:
        return None

    if value.startswith(STORAGE_PREFIX):
        if not storage_enabled():
            return None
        key = value[len(STORAGE_PREFIX):]
        options = {} if _extension(key) in INLINE_TYPES else {"download": _display_name(key)}
        try:
            signed = supabase_admin.storage.from_(BUCKET).create_signed_url(
                key, SIGNED_URL_TTL_SECONDS, options
            )
        except Exception:
            logger.exception("Gagal membuat signed URL untuk %s", key)
            return None
        url = signed.get("signedURL") or signed.get("signedUrl")
        return StoredFile(redirect_url=url) if url else None

    if value.startswith(LOCAL_PREFIX):
        key = value[len(LOCAL_PREFIX):]
        path = os.path.normpath(os.path.join(LOCAL_DIR, *key.split("/")))
        # Cegah path traversal keluar dari LOCAL_DIR
        if not path.startswith(os.path.normpath(LOCAL_DIR) + os.sep) or not os.path.isfile(path):
            return None
        ext = _extension(key)
        return StoredFile(
            local_path=path,
            media_type=ALLOWED_TYPES.get(ext, "application/octet-stream"),
            download_name=_display_name(key),
            inline=ext in INLINE_TYPES,
        )

    if value.startswith(LEGACY_STATIC_PREFIX):
        path = os.path.normpath(os.path.join("app", value.lstrip("/")))
        if not os.path.isfile(path):
            return None
        ext = _extension(path)
        return StoredFile(
            local_path=path,
            media_type=ALLOWED_TYPES.get(ext, "application/octet-stream"),
            download_name=os.path.basename(path),
            inline=ext in INLINE_TYPES,
        )

    return None
