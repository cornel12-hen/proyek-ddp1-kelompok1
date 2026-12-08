"""
spaces.py — Router untuk Collaborative Spaces (List, Create, Join, Resource, Discussion, Checkpoint Quiz).

Format URL (ID publik 6 karakter + slug judul, lihat app/urls.py):
  /spaces/{space}/{slug}/                       -> detail Space (?tab=resource|discussion|checkpoint)
  /spaces/{space}/threads/{thread}/{slug}/      -> detail thread diskusi
  /spaces/{space}/quizzes/{quiz}/{slug}/        -> halaman pengerjaan quiz
  /spaces/{space}/quizzes/{quiz}/result/{sub}   -> hasil quiz
  /spaces/{space}/resources/{resource}/file     -> buka file materi (cek anggota dulu)

URL tanpa slug atau dengan ID angka lama (misal /spaces/3) diarahkan ke URL kanonik.
"""
import json
import random
import string
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import (
    AnonymityMode,
    Quiz,
    QuizSubmission,
    QuizType,
    Space,
    SpaceMember,
    SpaceReply,
    SpaceResource,
    SpaceThread,
    User,
)
from app.services import file_storage
from app.services.identity_service import generate_alias, resolve_display_name
from app.templating import templates
from app.urls import (
    decode_id,
    decode_id_or_legacy,
    quiz_result_url,
    quiz_url,
    safe_http_url,
    slugify,
    space_url,
    thread_url,
)

router = APIRouter(prefix="/spaces", tags=["spaces"])

TABS = ("resource", "discussion", "checkpoint")


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------

def _get_user(request: Request, db: Session) -> Optional[User]:
    """Ambil user yang sedang login dari session. Return None jika belum login."""
    uid = request.session.get("user_id")
    return db.query(User).filter(User.id == uid).first() if uid else None


def _is_member(db: Session, space_id: int, user_id: int) -> bool:
    """Cek apakah user terdaftar sebagai anggota Space."""
    return (
        db.query(SpaceMember)
        .filter(SpaceMember.space_id == space_id, SpaceMember.user_id == user_id)
        .first()
        is not None
    )


def _get_space(db: Session, space_key: str, allow_legacy: bool = False) -> Optional[Space]:
    """Ambil Space dari ID publik di URL. Return None jika tidak valid/tidak ada."""
    space_id = decode_id_or_legacy(space_key) if allow_legacy else decode_id(space_key)
    return db.get(Space, space_id) if space_id else None


def _member_space(db: Session, space_key: str, user: User, allow_legacy: bool = False) -> Optional[Space]:
    """Ambil Space hanya jika user adalah anggotanya."""
    space = _get_space(db, space_key, allow_legacy)
    if space and _is_member(db, space.id, user.id):
        return space
    return None


def _admin_space(db: Session, space_key: str, user: User) -> Optional[Space]:
    """Ambil Space hanya jika user adalah admin-nya."""
    space = _get_space(db, space_key)
    if space and space.admin_id == user.id:
        return space
    return None


def _get_thread(db: Session, space: Space, thread_key: str, allow_legacy: bool = False) -> Optional[SpaceThread]:
    """Ambil thread dari ID publik, dan pastikan thread itu milik Space ini."""
    thread_id = decode_id_or_legacy(thread_key) if allow_legacy else decode_id(thread_key)
    if not thread_id:
        return None
    return (
        db.query(SpaceThread)
        .filter(SpaceThread.id == thread_id, SpaceThread.space_id == space.id)
        .first()
    )


def _get_quiz(db: Session, space: Space, quiz_key: str, allow_legacy: bool = False) -> Optional[Quiz]:
    """Ambil quiz dari ID publik, dan pastikan quiz itu milik Space ini."""
    quiz_id = decode_id_or_legacy(quiz_key) if allow_legacy else decode_id(quiz_key)
    if not quiz_id:
        return None
    return db.query(Quiz).filter(Quiz.id == quiz_id, Quiz.space_id == space.id).first()


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=303)


def _gen_invite_code(db: Session) -> str:
    """Generate kode undangan 6 karakter alphanumeric unik."""
    while True:
        code = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
        exists = db.query(Space).filter(Space.invite_code == code).first()
        if not exists:
            return code


def _enforce_anon(mode: AnonymityMode, is_anonymous_form: bool, author_id: int, admin_id: int) -> bool:
    """
    Terapkan aturan anonimitas Space ke postingan:
    - OPEN_ONLY  : paksa False (selalu terbuka)
    - ANON_ONLY  : paksa True kecuali admin Space
    - USER_CHOICE: ikuti pilihan user dari form
    """
    if mode == AnonymityMode.OPEN_ONLY:
        return False
    if mode == AnonymityMode.ANON_ONLY:
        return author_id != admin_id
    return is_anonymous_form


def _author_name(author: Optional[User], is_anonymous: bool, space: Space) -> str:
    """Nama yang ditampilkan untuk penulis thread/balasan sesuai mode anonimitas Space."""
    if author is None:
        return "Pengguna Tidak Dikenal"
    return resolve_display_name(
        author_id=author.id,
        author_full_name=author.full_name,
        author_batch_year=author.batch_year,
        author_alias=author.anonymous_alias or generate_alias(author.id),
        is_anonymous=is_anonymous,
        space_anonymity_mode=space.anonymity_mode,
        space_admin_id=space.admin_id,
    )


def _to_int(value) -> Optional[int]:
    """int() yang tidak melempar exception untuk input form yang dimanipulasi."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _mark(answer) -> float:
    """Nilai 'mark' sebuah opsi jawaban sebagai float (0 jika tidak valid)."""
    try:
        return float(answer.get("mark", 0)) if isinstance(answer, dict) else 0.0
    except (TypeError, ValueError):
        return 0.0


def classify_question(answers: list) -> str:
    """
    Klasifikasi otomatis tipe soal berdasarkan jumlah jawaban benar:
    - len(answers) == 0    -> 'ESSAY'
    - count(mark > 0) == 1 -> 'SINGLE_CHOICE'
    - count(mark > 0) > 1  -> 'MULTIPLE_CHOICE'
    """
    if not answers:
        return "ESSAY"
    correct = sum(1 for a in answers if a.get("mark", 0) > 0)
    if correct == 1:
        return "SINGLE_CHOICE"
    elif correct > 1:
        return "MULTIPLE_CHOICE"
    return "SINGLE_CHOICE"


def parse_quiz_json(json_str: str) -> list:
    """
    Parse dan validasi JSON soal quiz.
    Setiap soal ditambahkan field 'classified_type' hasil klasifikasi otomatis.
    Raise ValueError jika format tidak valid.
    """
    questions = json.loads(json_str)
    if not isinstance(questions, list) or len(questions) == 0:
        raise ValueError("Quiz harus berupa array JSON dan minimal berisi 1 soal.")
    for i, q in enumerate(questions):
        if not isinstance(q, dict) or "question" not in q or not str(q["question"]).strip():
            raise ValueError(f"Soal #{i + 1} wajib memiliki field 'question'.")
        answers = q.get("answers", [])
        if not isinstance(answers, list):
            raise ValueError(f"Field 'answers' pada soal #{i + 1} harus berupa array.")
        for j, a in enumerate(answers):
            if not isinstance(a, dict):
                raise ValueError(f"Jawaban #{j + 1} pada soal #{i + 1} harus berupa object.")
            if not str(a.get("text", "")).strip():
                raise ValueError(f"Jawaban #{j + 1} pada soal #{i + 1} wajib memiliki field 'text'.")
            mark = a.get("mark", 0)
            if isinstance(mark, bool) or not isinstance(mark, (int, float)):
                raise ValueError(f"Field 'mark' pada soal #{i + 1} jawaban #{j + 1} harus berupa angka.")
        q["classified_type"] = classify_question(answers)
    return questions


# ---------------------------------------------------------------------------
# Routes: List, Create, Join
# ---------------------------------------------------------------------------

@router.get("", response_class=HTMLResponse)
def list_spaces(request: Request, db: Session = Depends(get_db)):
    """Tampilkan daftar Space yang diikuti oleh user."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    memberships = db.query(SpaceMember).filter(SpaceMember.user_id == user.id).all()
    spaces = [m.space for m in memberships if m.space]

    return templates.TemplateResponse(
        "spaces/list.html",
        {"request": request, "session_user": user, "spaces": spaces},
    )


@router.get("/create", response_class=HTMLResponse)
def create_space_form(request: Request, db: Session = Depends(get_db)):
    """Tampilkan form pembuatan Space baru."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    return templates.TemplateResponse(
        "spaces/create.html",
        {"request": request, "session_user": user, "error": None},
    )


@router.post("/create", response_class=HTMLResponse)
def create_space_submit(
    request: Request,
    title: str = Form(...),
    description: str = Form(""),
    anonymity_mode: str = Form("USER_CHOICE"),
    db: Session = Depends(get_db),
):
    """Simpan Space baru, buat invite_code 6 karakter, dan daftarkan pembuat sebagai admin & member."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    if not title.strip():
        return templates.TemplateResponse(
            "spaces/create.html",
            {"request": request, "session_user": user, "error": "Nama Space wajib diisi."},
        )

    try:
        mode_enum = AnonymityMode(anonymity_mode)
    except ValueError:
        mode_enum = AnonymityMode.USER_CHOICE

    new_space = Space(
        title=title.strip()[:200],
        description=description.strip(),
        invite_code=_gen_invite_code(db),
        admin_id=user.id,
        anonymity_mode=mode_enum,
    )
    db.add(new_space)
    db.commit()
    db.refresh(new_space)

    db.add(SpaceMember(space_id=new_space.id, user_id=user.id))
    db.commit()

    return _redirect(space_url(new_space.id, new_space.title))


@router.get("/join", response_class=HTMLResponse)
def join_space_form(request: Request, db: Session = Depends(get_db)):
    """Tampilkan form bergabung ke Space melalui kode undangan."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    return templates.TemplateResponse(
        "spaces/join.html",
        {"request": request, "session_user": user, "error": None},
    )


@router.post("/join", response_class=HTMLResponse)
def join_space_submit(
    request: Request,
    invite_code: str = Form(...),
    db: Session = Depends(get_db),
):
    """Proses bergabung ke Space menggunakan kode undangan 6 karakter."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    code_clean = invite_code.strip().upper()
    space = db.query(Space).filter(Space.invite_code == code_clean).first()
    if not space:
        return templates.TemplateResponse(
            "spaces/join.html",
            {"request": request, "session_user": user, "error": "Kode undangan tidak ditemukan."},
        )

    if not _is_member(db, space.id, user.id):
        db.add(SpaceMember(space_id=space.id, user_id=user.id))
        db.commit()

    return _redirect(space_url(space.id, space.title))


# ---------------------------------------------------------------------------
# Routes: Detail Space
# ---------------------------------------------------------------------------

@router.get("/{space_key}", include_in_schema=False)
def space_detail_redirect(space_key: str, request: Request, tab: str = "", db: Session = Depends(get_db)):
    """URL tanpa slug / URL lama (/spaces/3) -> URL kanonik."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")
    # Cek anggota dulu supaya judul Space (slug) tidak bocor ke non-anggota
    space = _member_space(db, space_key, user, allow_legacy=True)
    if not space:
        return _redirect("/spaces")
    return _redirect(space_url(space.id, space.title, tab if tab in TABS else None))


@router.get("/{space_key}/{slug}/", response_class=HTMLResponse)
def space_detail(
    space_key: str,
    slug: str,
    request: Request,
    tab: str = "resource",
    db: Session = Depends(get_db),
):
    """Tampilkan detail Space dengan 3 tab: resource, discussion, checkpoint."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _member_space(db, space_key, user)
    if not space:
        return _redirect("/spaces")

    active_tab = tab if tab in TABS else "resource"
    if slug != slugify(space.title):
        return _redirect(space_url(space.id, space.title, active_tab))

    resources = (
        db.query(SpaceResource)
        .filter(SpaceResource.space_id == space.id)
        .order_by(SpaceResource.created_at.desc())
        .all()
    )

    raw_threads = (
        db.query(SpaceThread)
        .filter(SpaceThread.space_id == space.id)
        .order_by(SpaceThread.created_at.desc())
        .all()
    )
    threads_data = [
        {
            "id": t.id,
            "title": t.title,
            "body": t.body,
            "display_name": _author_name(t.author, t.is_anonymous, space),
            "reply_count": len(t.replies),
            "created_at": t.created_at,
        }
        for t in raw_threads
    ]

    quizzes = (
        db.query(Quiz)
        .filter(Quiz.space_id == space.id)
        .order_by(Quiz.created_at.desc())
        .all()
    )
    # Diurutkan dari yang terlama, jadi submission terbaru yang tersimpan di dict
    submissions = (
        db.query(QuizSubmission)
        .join(Quiz, Quiz.id == QuizSubmission.quiz_id)
        .filter(QuizSubmission.user_id == user.id, Quiz.space_id == space.id)
        .order_by(QuizSubmission.submitted_at.asc(), QuizSubmission.id.asc())
        .all()
    )
    user_submissions = {sub.quiz_id: sub for sub in submissions}

    return templates.TemplateResponse(
        "spaces/detail.html",
        {
            "request": request,
            "session_user": user,
            "space": space,
            "active_tab": active_tab,
            "is_admin": space.admin_id == user.id,
            "resources": resources,
            "threads": threads_data,
            "quizzes": quizzes,
            "user_submissions": user_submissions,
        },
    )


# ---------------------------------------------------------------------------
# Routes: Tab Resource
# ---------------------------------------------------------------------------

def _resource_form(request: Request, user: User, space: Space, error: Optional[str] = None,
                   form: Optional[dict] = None, status_code: int = 200):
    return templates.TemplateResponse(
        "spaces/resource_add.html",
        {
            "request": request,
            "session_user": user,
            "space": space,
            "error": error,
            "form": form or {},
            "max_upload_mb": file_storage.MAX_UPLOAD_MB,
            "allowed_extensions": file_storage.ALLOWED_EXTENSIONS_LABEL,
        },
        status_code=status_code,
    )


@router.get("/{space_key}/resources/add", response_class=HTMLResponse)
def add_resource_form(space_key: str, request: Request, db: Session = Depends(get_db)):
    """Form tambah resource materi (khusus admin Space)."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _admin_space(db, space_key, user)
    if not space:
        return _redirect(f"/spaces/{space_key}?tab=resource")

    return _resource_form(request, user, space)


@router.post("/{space_key}/resources/add", response_class=HTMLResponse)
def add_resource_submit(
    space_key: str,
    request: Request,
    title: str = Form(...),
    content_md: str = Form(""),
    external_link: str = Form(""),
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
):
    """Simpan resource materi baru beserta file upload jika ada."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _admin_space(db, space_key, user)
    if not space:
        return _redirect(f"/spaces/{space_key}?tab=resource")

    form = {"title": title, "content_md": content_md, "external_link": external_link}

    if not title.strip():
        return _resource_form(request, user, space, "Judul materi wajib diisi.", form, 400)

    file_or_link_url = None
    if external_link.strip():
        file_or_link_url = safe_http_url(external_link)
        if not file_or_link_url:
            return _resource_form(
                request, user, space,
                "Tautan eksternal harus diawali http:// atau https://.", form, 400,
            )

    if file and file.filename:
        try:
            file_or_link_url = file_storage.save_upload(space.id, file)
        except file_storage.UploadError as exc:
            return _resource_form(request, user, space, str(exc), form, 400)

    db.add(SpaceResource(
        space_id=space.id,
        title=title.strip()[:200],
        content_md=content_md.strip(),
        file_or_link_url=file_or_link_url,
    ))
    db.commit()

    return _redirect(space_url(space.id, space.title, "resource"))


@router.get("/{space_key}/resources/{resource_key}/file")
def open_resource_file(space_key: str, resource_key: str, request: Request, db: Session = Depends(get_db)):
    """
    Buka file materi. Hanya anggota Space yang boleh. File di Supabase Storage
    dibuka lewat signed URL yang berlaku 5 menit.
    """
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _member_space(db, space_key, user)
    if not space:
        return _redirect("/spaces")

    resource_id = decode_id(resource_key)
    resource = (
        db.query(SpaceResource)
        .filter(SpaceResource.id == resource_id, SpaceResource.space_id == space.id)
        .first()
        if resource_id else None
    )
    if not resource or not resource.file_or_link_url:
        return _redirect(space_url(space.id, space.title, "resource"))

    link = safe_http_url(resource.file_or_link_url)
    if link:
        return RedirectResponse(url=link, status_code=302)

    stored = file_storage.resolve_file(resource.file_or_link_url)
    if not stored:
        return HTMLResponse(
            "<p>File materi ini sudah tidak tersedia. Minta admin Space untuk mengunggah ulang.</p>",
            status_code=404,
        )
    if stored.redirect_url:
        return RedirectResponse(url=stored.redirect_url, status_code=302)

    return FileResponse(
        stored.local_path,
        media_type=stored.media_type,
        filename=stored.download_name,
        content_disposition_type="inline" if stored.inline else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


# ---------------------------------------------------------------------------
# Routes: Tab Discussion
# ---------------------------------------------------------------------------

@router.get("/{space_key}/threads/new", response_class=HTMLResponse)
def new_thread_form(space_key: str, request: Request, db: Session = Depends(get_db)):
    """Form buat thread diskusi baru di Space."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _member_space(db, space_key, user)
    if not space:
        return _redirect("/spaces")

    return templates.TemplateResponse(
        "spaces/thread_new.html",
        {
            "request": request,
            "session_user": user,
            "space": space,
            "is_admin": space.admin_id == user.id,
        },
    )


@router.post("/{space_key}/threads/new", response_class=HTMLResponse)
def new_thread_submit(
    space_key: str,
    request: Request,
    title: str = Form(...),
    body: str = Form(...),
    is_anonymous: bool = Form(False),
    db: Session = Depends(get_db),
):
    """Simpan thread diskusi baru dengan penegakan aturan anonimitas Space."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _member_space(db, space_key, user)
    if not space:
        return _redirect("/spaces")

    if not title.strip() or not body.strip():
        return templates.TemplateResponse(
            "spaces/thread_new.html",
            {
                "request": request,
                "session_user": user,
                "space": space,
                "is_admin": space.admin_id == user.id,
                "error": "Judul dan isi diskusi wajib diisi.",
                "draft": {"title": title, "body": body, "is_anonymous": is_anonymous},
            },
            status_code=400,
        )

    thread = SpaceThread(
        space_id=space.id,
        author_id=user.id,
        title=title.strip()[:300],
        body=body.strip(),
        is_anonymous=_enforce_anon(space.anonymity_mode, is_anonymous, user.id, space.admin_id),
    )
    db.add(thread)
    db.commit()
    db.refresh(thread)

    return _redirect(thread_url(space.id, thread.id, thread.title))


@router.get("/{space_key}/threads/{thread_key}", include_in_schema=False)
def thread_detail_redirect(space_key: str, thread_key: str, request: Request, db: Session = Depends(get_db)):
    """URL thread tanpa slug / URL lama (/spaces/3/threads/4) -> URL kanonik."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")
    space = _member_space(db, space_key, user, allow_legacy=True)
    thread = _get_thread(db, space, thread_key, allow_legacy=True) if space else None
    if not thread:
        return _redirect("/spaces")
    return _redirect(thread_url(space.id, thread.id, thread.title))


@router.get("/{space_key}/threads/{thread_key}/{slug}/", response_class=HTMLResponse)
def thread_detail(
    space_key: str, thread_key: str, slug: str, request: Request, db: Session = Depends(get_db)
):
    """Tampilkan detail thread diskusi beserta seluruh balasan."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _member_space(db, space_key, user)
    if not space:
        return _redirect("/spaces")

    thread = _get_thread(db, space, thread_key)
    if not thread:
        return _redirect(space_url(space.id, space.title, "discussion"))

    if slug != slugify(thread.title):
        return _redirect(thread_url(space.id, thread.id, thread.title))

    replies_data = [
        {
            "id": r.id,
            "body": r.body,
            "display_name": _author_name(r.author, r.is_anonymous, space),
            "created_at": r.created_at,
        }
        for r in sorted(thread.replies, key=lambda x: x.created_at)
    ]

    return templates.TemplateResponse(
        "spaces/thread_detail.html",
        {
            "request": request,
            "session_user": user,
            "space": space,
            "thread": thread,
            "thread_author_name": _author_name(thread.author, thread.is_anonymous, space),
            "replies": replies_data,
            "is_admin": space.admin_id == user.id,
        },
    )


@router.post("/{space_key}/threads/{thread_key}/reply", response_class=HTMLResponse)
def reply_thread_submit(
    space_key: str,
    thread_key: str,
    request: Request,
    body: str = Form(...),
    is_anonymous: bool = Form(False),
    db: Session = Depends(get_db),
):
    """Simpan balasan pada thread diskusi Space."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _member_space(db, space_key, user)
    if not space:
        return _redirect("/spaces")

    # Thread harus ada DAN milik Space ini. Dulu tidak dicek, sehingga ID
    # thread yang salah memicu error foreign key (500) dan anggota satu Space
    # bisa membalas thread di Space lain.
    thread = _get_thread(db, space, thread_key)
    if not thread:
        return _redirect(space_url(space.id, space.title, "discussion"))

    if body.strip():
        db.add(SpaceReply(
            thread_id=thread.id,
            author_id=user.id,
            body=body.strip(),
            is_anonymous=_enforce_anon(space.anonymity_mode, is_anonymous, user.id, space.admin_id),
        ))
        db.commit()

    return _redirect(thread_url(space.id, thread.id, thread.title))


# ---------------------------------------------------------------------------
# Routes: Tab Checkpoint (Quiz)
# ---------------------------------------------------------------------------

SAMPLE_QUIZ_JSON = json.dumps(
    [
        {
            "question": "Apa output dari print(2 ** 3) di Python?",
            "answers": [
                {"text": "6", "mark": 0},
                {"text": "8", "mark": 10},
                {"text": "9", "mark": 0},
            ],
        }
    ],
    indent=2,
)


def _quiz_form(request: Request, user: User, space: Space, error: Optional[str] = None,
               form: Optional[dict] = None, status_code: int = 200):
    form = form or {}
    return templates.TemplateResponse(
        "spaces/quiz_create.html",
        {
            "request": request,
            "session_user": user,
            "space": space,
            "error": error,
            "form": form,
            "sample_json": form.get("questions_json") or SAMPLE_QUIZ_JSON,
        },
        status_code=status_code,
    )


@router.get("/{space_key}/quizzes/create", response_class=HTMLResponse)
def create_quiz_form(space_key: str, request: Request, db: Session = Depends(get_db)):
    """Form pembuatan quiz baru (khusus admin Space)."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _admin_space(db, space_key, user)
    if not space:
        return _redirect(f"/spaces/{space_key}?tab=checkpoint")

    return _quiz_form(request, user, space)


@router.post("/{space_key}/quizzes/create", response_class=HTMLResponse)
def create_quiz_submit(
    space_key: str,
    request: Request,
    title: str = Form(...),
    description: str = Form(""),
    quiz_type: str = Form("NATIVE"),
    external_url: str = Form(""),
    questions_json: str = Form(""),
    db: Session = Depends(get_db),
):
    """Simpan quiz baru setelah validasi format JSON soal."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _admin_space(db, space_key, user)
    if not space:
        return _redirect(f"/spaces/{space_key}?tab=checkpoint")

    form = {
        "title": title, "description": description, "quiz_type": quiz_type,
        "external_url": external_url, "questions_json": questions_json,
    }

    if not title.strip():
        return _quiz_form(request, user, space, "Judul quiz wajib diisi.", form, 400)

    try:
        q_type_enum = QuizType(quiz_type)
    except ValueError:
        q_type_enum = QuizType.NATIVE

    parsed_json_str = None
    clean_external_url = None
    if q_type_enum == QuizType.NATIVE:
        if not questions_json.strip():
            return _quiz_form(request, user, space, "Daftar soal JSON wajib diisi untuk quiz NATIVE.", form, 400)
        try:
            parsed_json_str = json.dumps(parse_quiz_json(questions_json))
        except Exception as exc:
            return _quiz_form(request, user, space, f"Format JSON tidak valid: {exc}", form, 400)
    else:
        clean_external_url = safe_http_url(external_url)
        if not clean_external_url:
            return _quiz_form(
                request, user, space,
                "Quiz EXTERNAL wajib memiliki link yang diawali http:// atau https://.", form, 400,
            )

    db.add(Quiz(
        space_id=space.id,
        title=title.strip()[:200],
        description=description.strip(),
        quiz_type=q_type_enum,
        external_url=clean_external_url,
        questions_json=parsed_json_str,
    ))
    db.commit()

    return _redirect(space_url(space.id, space.title, "checkpoint"))


@router.get("/{space_key}/quizzes/{quiz_key}", include_in_schema=False)
def take_quiz_redirect(space_key: str, quiz_key: str, request: Request, db: Session = Depends(get_db)):
    """URL quiz tanpa slug / URL lama -> URL kanonik."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")
    space = _member_space(db, space_key, user, allow_legacy=True)
    quiz = _get_quiz(db, space, quiz_key, allow_legacy=True) if space else None
    if not quiz:
        return _redirect("/spaces")
    return _redirect(quiz_url(space.id, quiz.id, quiz.title))


@router.get("/{space_key}/quizzes/{quiz_key}/{slug}/", response_class=HTMLResponse)
def take_quiz_page(
    space_key: str, quiz_key: str, slug: str, request: Request, db: Session = Depends(get_db)
):
    """Halaman pengerjaan quiz oleh anggota Space."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _member_space(db, space_key, user)
    if not space:
        return _redirect("/spaces")

    quiz = _get_quiz(db, space, quiz_key)
    if not quiz:
        return _redirect(space_url(space.id, space.title, "checkpoint"))

    if quiz.quiz_type == QuizType.EXTERNAL:
        link = safe_http_url(quiz.external_url)
        if link:
            return RedirectResponse(url=link, status_code=303)
        return _redirect(space_url(space.id, space.title, "checkpoint"))

    if slug != slugify(quiz.title):
        return _redirect(quiz_url(space.id, quiz.id, quiz.title))

    questions = json.loads(quiz.questions_json) if quiz.questions_json else []
    return templates.TemplateResponse(
        "spaces/quiz_take.html",
        {
            "request": request,
            "session_user": user,
            "space": space,
            "quiz": quiz,
            "questions": questions,
        },
    )


@router.post("/{space_key}/quizzes/{quiz_key}/submit", response_class=HTMLResponse)
async def submit_quiz(
    space_key: str, quiz_key: str, request: Request, db: Session = Depends(get_db)
):
    """Hitung skor pengerjaan quiz dan simpan ke database."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    space = _member_space(db, space_key, user)
    if not space:
        return _redirect("/spaces")

    quiz = _get_quiz(db, space, quiz_key)
    if not quiz or quiz.quiz_type != QuizType.NATIVE:
        return _redirect(space_url(space.id, space.title, "checkpoint"))

    form_data = await request.form()
    questions = json.loads(quiz.questions_json) if quiz.questions_json else []

    total_score = 0.0
    user_answers = {}

    for idx, q in enumerate(questions):
        answers = q.get("answers", [])
        q_type = q.get("classified_type", classify_question(answers))
        field_name = f"q_{idx}"
        if q_type == "ESSAY":
            user_answers[str(idx)] = str(form_data.get(field_name, ""))[:5000]
        elif q_type == "MULTIPLE_CHOICE":
            # Nilai yang bukan angka/di luar jangkauan/duplikat diabaikan
            selected = []
            for raw in form_data.getlist(field_name):
                ans_idx = _to_int(raw)
                if ans_idx is not None and 0 <= ans_idx < len(answers) and ans_idx not in selected:
                    selected.append(ans_idx)
            user_answers[str(idx)] = selected
            total_score += sum(_mark(answers[i]) for i in selected)
        else:
            ans_idx = _to_int(form_data.get(field_name))
            if ans_idx is not None and 0 <= ans_idx < len(answers):
                user_answers[str(idx)] = ans_idx
                total_score += _mark(answers[ans_idx])
            else:
                user_answers[str(idx)] = None

    submission = QuizSubmission(
        quiz_id=quiz.id,
        user_id=user.id,
        answers_json=json.dumps(user_answers),
        total_score=total_score,
    )
    db.add(submission)
    db.commit()
    db.refresh(submission)

    return _redirect(quiz_result_url(space.id, quiz.id, submission.id))


@router.get("/{space_key}/quizzes/{quiz_key}/result/{sub_key}", response_class=HTMLResponse)
def quiz_result_page(
    space_key: str,
    quiz_key: str,
    sub_key: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """Tampilkan hasil pengerjaan dan skor quiz (hanya untuk pemilik submission)."""
    user = _get_user(request, db)
    if not user:
        return _redirect("/login")

    # Dulu space.id dipakai sebelum dicek None (500), dan siapa pun yang
    # login bisa melihat hasil quiz orang lain dengan menebak ID.
    space = _member_space(db, space_key, user)
    if not space:
        return _redirect("/spaces")

    quiz = _get_quiz(db, space, quiz_key)
    sub_id = decode_id(sub_key)
    submission = (
        db.query(QuizSubmission)
        .filter(
            QuizSubmission.id == sub_id,
            QuizSubmission.quiz_id == quiz.id,
            QuizSubmission.user_id == user.id,
        )
        .first()
        if quiz and sub_id else None
    )
    if not quiz or not submission:
        return _redirect(space_url(space.id, space.title, "checkpoint"))

    questions = json.loads(quiz.questions_json) if quiz.questions_json else []
    user_answers = json.loads(submission.answers_json) if submission.answers_json else {}
    max_score = sum(
        sum(max(0.0, _mark(a)) for a in q.get("answers", []))
        for q in questions
    )

    return templates.TemplateResponse(
        "spaces/quiz_result.html",
        {
            "request": request,
            "session_user": user,
            "space": space,
            "quiz": quiz,
            "submission": submission,
            "questions": questions,
            "user_answers": user_answers,
            "max_score": max_score,
        },
    )
