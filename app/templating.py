"""
templating.py — Satu instance Jinja2Templates untuk semua router,
lengkap dengan fungsi pembuat URL yang bisa dipanggil dari template.
"""
from fastapi.templating import Jinja2Templates

from app import urls

templates = Jinja2Templates(directory="app/templates")

templates.env.globals.update(
    pid=urls.encode_id,
    question_url=urls.question_url,
    space_url=urls.space_url,
    thread_url=urls.thread_url,
    quiz_url=urls.quiz_url,
    quiz_result_url=urls.quiz_result_url,
    resource_href=urls.resource_href,
)
