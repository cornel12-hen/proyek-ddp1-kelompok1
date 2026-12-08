"""
templating.py — Satu instance Jinja2Templates untuk semua router,
lengkap dengan fungsi pembuat URL yang bisa dipanggil dari template.
"""
from fastapi.templating import Jinja2Templates

from app import urls

templates = Jinja2Templates(directory="app/templates")


def format_score(value) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if num.is_integer():
        return str(int(num))
    return f"{num:.2f}".rstrip("0").rstrip(".")


_ANONYMITY_LABELS = {
    "OPEN_ONLY": "Wajib Nama Asli",
    "ANON_ONLY": "Mode Anonim",
    "USER_CHOICE": "Bebas Pilih Anonim",
}


def anonymity_label(mode) -> str:
    key = getattr(mode, "value", mode)
    return _ANONYMITY_LABELS.get(str(key), str(key))


templates.env.globals.update(
    pid=urls.encode_id,
    question_url=urls.question_url,
    space_url=urls.space_url,
    thread_url=urls.thread_url,
    quiz_url=urls.quiz_url,
    quiz_result_url=urls.quiz_result_url,
    resource_href=urls.resource_href,
    format_score=format_score,
    anonymity_label=anonymity_label,
)
