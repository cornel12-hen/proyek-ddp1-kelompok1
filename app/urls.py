"""
urls.py — ID publik pendek dan slug untuk URL ala Reddit.

Contoh: /qna/k3x9ab/cara_menghitung_limit/
         ^^^^^^ ID publik   ^^^^^^^^^^^^^^^^^^^^^ slug dari judul

ID publik dibuat dari ID integer di database lewat permutasi base36,
jadi tidak perlu kolom baru dan tidak perlu migrasi:

    encode(n) = basis36((n * PENGALI + GESER) mod 36^6)

Karena PENGALI tidak habis dibagi 2 maupun 3 (faktor prima 36), fungsi
ini bijektif dan bisa dibalik dengan invers modularnya. Hasilnya selalu
6 karakter dan ID yang berurutan tidak terlihat berurutan.

Catatan: ini hanya untuk tampilan URL, BUKAN pengamanan. Hak akses
tetap dicek di setiap route.
"""
import re
import unicodedata
from typing import Optional
from urllib.parse import urlparse

ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyz"
ID_LENGTH = 6
_MOD = 36 ** ID_LENGTH          # 2.176.782.336 kemungkinan ID
_MULTIPLIER = 1_580_030_173     # relatif prima terhadap 36^6
_OFFSET = 918_273_645
_INVERSE = pow(_MULTIPLIER, -1, _MOD)
_CHAR_INDEX = {c: i for i, c in enumerate(ALPHABET)}


def encode_id(n: int) -> str:
    """Ubah ID integer database menjadi ID publik 6 karakter."""
    x = (n * _MULTIPLIER + _OFFSET) % _MOD
    chars = []
    for _ in range(ID_LENGTH):
        x, r = divmod(x, 36)
        chars.append(ALPHABET[r])
    return "".join(reversed(chars))


def decode_id(key: str) -> Optional[int]:
    """Kebalikan encode_id. Return None jika format tidak valid."""
    if not key or len(key) != ID_LENGTH:
        return None
    x = 0
    for c in key.lower():
        if c not in _CHAR_INDEX:
            return None
        x = x * 36 + _CHAR_INDEX[c]
    n = ((x - _OFFSET) * _INVERSE) % _MOD
    return n if n > 0 else None


def decode_id_or_legacy(key: str) -> Optional[int]:
    """
    Seperti decode_id, tapi juga menerima ID angka lama (misal /qna/8)
    supaya tautan lama yang sudah tersebar tetap bisa diarahkan ulang.
    ID lama selalu < 6 digit, jadi tidak bentrok dengan ID publik.
    """
    if key and key.isdigit() and len(key) < ID_LENGTH:
        return int(key)
    return decode_id(key)


def slugify(text: str, max_len: int = 60) -> str:
    """
    "Cara Menghitung Limit?" -> "cara_menghitung_limit"
    Huruf beraksen diubah ke ASCII, selain huruf/angka jadi underscore.
    """
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    if len(text) > max_len:
        cut = text[:max_len]
        text = cut.rsplit("_", 1)[0] if "_" in cut else cut
    return text or "tanpa_judul"


def safe_http_url(url: str) -> Optional[str]:
    """
    Terima hanya URL http/https yang lengkap. Mencegah tautan seperti
    `javascript:alert(1)` disimpan lalu dirender sebagai href.
    """
    url = (url or "").strip()
    if not url:
        return None
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return url


# ---------------------------------------------------------------------------
# Pembuat URL kanonik (dipakai di router dan template)
# ---------------------------------------------------------------------------

def question_url(question_id: int, title: str) -> str:
    return f"/qna/{encode_id(question_id)}/{slugify(title)}/"


def space_url(space_id: int, title: str, tab: Optional[str] = None) -> str:
    url = f"/spaces/{encode_id(space_id)}/{slugify(title)}/"
    return f"{url}?tab={tab}" if tab else url


def thread_url(space_id: int, thread_id: int, title: str) -> str:
    return f"/spaces/{encode_id(space_id)}/threads/{encode_id(thread_id)}/{slugify(title)}/"


def quiz_url(space_id: int, quiz_id: int, title: str) -> str:
    return f"/spaces/{encode_id(space_id)}/quizzes/{encode_id(quiz_id)}/{slugify(title)}/"


def quiz_result_url(space_id: int, quiz_id: int, submission_id: int) -> str:
    return (
        f"/spaces/{encode_id(space_id)}/quizzes/{encode_id(quiz_id)}"
        f"/result/{encode_id(submission_id)}"
    )


def resource_href(space_id: int, resource) -> Optional[str]:
    """
    Tautan tombol "Buka / Unduh" sebuah materi:
    - tautan eksternal http(s) -> langsung ke tautannya
    - file yang diunggah        -> lewat route yang mengecek keanggotaan Space
    """
    value = resource.file_or_link_url
    if not value:
        return None
    if safe_http_url(value):
        return value
    return f"/spaces/{encode_id(space_id)}/resources/{encode_id(resource.id)}/file"
