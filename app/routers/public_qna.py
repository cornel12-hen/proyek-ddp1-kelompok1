"""
public_qna.py
-------------
Router untuk Forum Publik (Public QnA):
- GET  /qna                      → Feed semua pertanyaan publik (+ search)
- GET  /qna/ask                  → Formulir pertanyaan baru
- POST /qna/ask                  → Simpan pertanyaan baru
- GET  /qna/{question_id}        → Detail thread (pertanyaan + semua jawaban)
- POST /qna/{question_id}/reply  → Tambah jawaban ke thread
- POST /qna/upvote               → Toggle upvote (HTMX endpoint)
- GET/POST /qna/report-*         → Formulir & pengiriman laporan (HTMX endpoint)
"""

import html
import json
from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.database import get_db
from app.models import PublicQuestion, PublicReply, Upvote, Report, TargetType, User
from app.services.search_engine import search_questions
from app.services.identity_service import generate_alias
from app.services.email_service import send_report_email

router = APIRouter(prefix="/qna", tags=["Public QnA"])
templates = Jinja2Templates(directory="app/templates")


def _get_user(request: Request, db: Session) -> User | None:
    uid = request.session.get("user_id")
    if not uid:
        return None
    return db.query(User).filter(User.id == uid).first()


def _display_name(author: User, is_anonymous: bool) -> str:
    """Resolve display name for public feed (no space anonymity mode here)."""
    if is_anonymous:
        return author.anonymous_alias or generate_alias(author.id)
    return f"{author.full_name} ({author.batch_year})"


# ─────────────────────────────────────────────
# FEED
# ─────────────────────────────────────────────

@router.get("", response_class=HTMLResponse)
def qna_feed(request: Request, q: str = "", tag: str = "",
             sort: str = "recent", db: Session = Depends(get_db)):
    """
    Feed forum publik dengan pencarian BM25, filter tag, dan sorting.
    """
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    query = db.query(PublicQuestion)
    if tag:
        query = query.filter(PublicQuestion.topic_tag.ilike(f"%{tag}%"))

    if sort == "popular":
        query = query.order_by(PublicQuestion.upvote_count.desc(),
                               PublicQuestion.created_at.desc())
    else:
        query = query.order_by(PublicQuestion.created_at.desc())

    all_questions = query.all()

    # Ambil semua ID pertanyaan yang sudah pernah dilaporkan oleh user ini
    reported_q_ids = {
        r.target_id for r in db.query(Report.target_id).filter(
            Report.reporter_id == user.id,
            Report.target_type == "question",
        ).all()
    }

    questions_data = []
    for ques in all_questions:
        author = db.query(User).filter(User.id == ques.author_id).first()
        display = _display_name(author, ques.is_anonymous) if author else "Pengguna Tidak Dikenal"
        reply_count = db.query(PublicReply).filter(PublicReply.question_id == ques.id).count()

        has_upvoted = db.query(Upvote).filter(
            Upvote.user_id == user.id,
            Upvote.target_type == TargetType.QUESTION,
            Upvote.target_id == ques.id,
        ).first() is not None

        questions_data.append({
            "id": ques.id,
            "title": ques.title,
            "body": ques.body[:200] + ("..." if len(ques.body) > 200 else ""),
            "topic_tag": ques.topic_tag,
            "display_name": display,
            "upvote_count": ques.upvote_count,
            "has_upvoted": has_upvoted,
            "has_reported": ques.id in reported_q_ids,
            "is_owner": ques.author_id == user.id,
            "reply_count": reply_count,
            "created_at": ques.created_at,
        })

    if q.strip():
        scored = search_questions(q, questions_data)
        questions_data = [item for item, score in scored if score > 0]

    popular_tags = [
        row.topic_tag for row in
        db.query(PublicQuestion.topic_tag, func.count(PublicQuestion.id))
        .filter(PublicQuestion.topic_tag.isnot(None))
        .group_by(PublicQuestion.topic_tag)
        .order_by(func.count(PublicQuestion.id).desc())
        .limit(10).all()
    ]

    return templates.TemplateResponse("public_qna/feed.html", {
        "request": request,
        "session_user": user,
        "questions": questions_data,
        "search_query": q,
        "search_tag": tag,
        "search_sort": sort,
        "popular_tags": popular_tags,
    })


# ─────────────────────────────────────────────
# ASK A QUESTION
# ─────────────────────────────────────────────

@router.get("/ask", response_class=HTMLResponse)
def ask_page(request: Request, db: Session = Depends(get_db)):
    """Formulir untuk mengajukan pertanyaan baru."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    return templates.TemplateResponse("public_qna/ask.html", {
        "request": request, "session_user": user
    })


@router.post("/ask", response_class=HTMLResponse)
def ask_submit(
    request: Request,
    title: str = Form(...),
    body: str = Form(...),
    topic_tag: str = Form(""),
    is_anonymous: bool = Form(False),
    db: Session = Depends(get_db),
):
    """Simpan pertanyaan baru ke database."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    question = PublicQuestion(
        author_id=user.id,
        title=title.strip(),
        body=body.strip(),
        topic_tag=topic_tag.strip() or None,
        is_anonymous=is_anonymous,
        upvote_count=0,
    )
    db.add(question)
    db.commit()
    db.refresh(question)

    return RedirectResponse(url=f"/qna/{question.id}", status_code=302)


# ─────────────────────────────────────────────
# THREAD DETAIL
# ─────────────────────────────────────────────

@router.get("/{question_id}", response_class=HTMLResponse)
def thread_detail(question_id: int, request: Request, db: Session = Depends(get_db)):
    """Tampilkan detail thread: pertanyaan + semua jawaban."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    question = db.query(PublicQuestion).filter(PublicQuestion.id == question_id).first()
    if not question:
        return RedirectResponse(url="/qna", status_code=302)

    author = db.query(User).filter(User.id == question.author_id).first()
    q_display = _display_name(author, question.is_anonymous) if author else "Pengguna Tidak Dikenal"

    q_upvoted = db.query(Upvote).filter(
        Upvote.user_id == user.id,
        Upvote.target_type == TargetType.QUESTION,
        Upvote.target_id == question.id,
    ).first() is not None

    q_reported = db.query(Report).filter(
        Report.reporter_id == user.id,
        Report.target_type == "question",
        Report.target_id == question.id,
    ).first() is not None

    replies_raw = db.query(PublicReply).filter(
        PublicReply.question_id == question_id
    ).order_by(PublicReply.upvote_count.desc(), PublicReply.created_at.asc()).all()

    reported_reply_ids = {
        r.target_id for r in db.query(Report.target_id).filter(
            Report.reporter_id == user.id,
            Report.target_type == "reply",
        ).all()
    }

    replies_data = []
    for rep in replies_raw:
        rep_author = db.query(User).filter(User.id == rep.author_id).first()
        rep_display = _display_name(rep_author, rep.is_anonymous) if rep_author else "Pengguna Tidak Dikenal"
        rep_upvoted = db.query(Upvote).filter(
            Upvote.user_id == user.id,
            Upvote.target_type == TargetType.REPLY,
            Upvote.target_id == rep.id,
        ).first() is not None
        replies_data.append({
            "id": rep.id,
            "body": rep.body,
            "display_name": rep_display,
            "upvote_count": rep.upvote_count,
            "has_upvoted": rep_upvoted,
            "has_reported": rep.id in reported_reply_ids,
            "is_owner": rep.author_id == user.id,
            "created_at": rep.created_at,
            "is_anonymous": rep.is_anonymous,
        })

    return templates.TemplateResponse("public_qna/thread.html", {
        "request": request,
        "session_user": user,
        "question": question,
        "q_display": q_display,
        "q_upvoted": q_upvoted,
        "q_reported": q_reported,
        "q_is_owner": question.author_id == user.id,
        "replies": replies_data,
    })


# ─────────────────────────────────────────────
# REPLY
# ─────────────────────────────────────────────

@router.post("/{question_id}/reply")
def post_reply(
    question_id: int,
    request: Request,
    body: str = Form(...),
    is_anonymous: bool = Form(False),
    db: Session = Depends(get_db),
):
    """Tambah jawaban ke thread."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    question = db.query(PublicQuestion).filter(PublicQuestion.id == question_id).first()
    if not question:
        return RedirectResponse(url="/qna", status_code=302)

    reply = PublicReply(
        question_id=question_id,
        author_id=user.id,
        body=body.strip(),
        is_anonymous=is_anonymous,
        upvote_count=0,
    )
    db.add(reply)
    db.commit()

    return RedirectResponse(url=f"/qna/{question_id}", status_code=302)


# ─────────────────────────────────────────────
# UPVOTE (HTMX)
# ─────────────────────────────────────────────

@router.post("/upvote/{target_type}/{target_id}", response_class=HTMLResponse)
def toggle_upvote(
    target_type: str,
    target_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Toggle upvote on a question or reply.
    Called by HTMX — returns HTML snippet for the upvote button.
    """
    user = _get_user(request, db)
    if not user:
        return HTMLResponse('<span class="text-red-500 text-xs">Login diperlukan</span>', status_code=401)

    t_type = TargetType.QUESTION if target_type.upper() == "QUESTION" else TargetType.REPLY

    existing = db.query(Upvote).filter(
        Upvote.user_id == user.id,
        Upvote.target_type == t_type,
        Upvote.target_id == target_id,
    ).first()

    if existing:
        db.delete(existing)
        new_count = -1
        has_upvoted = False
    else:
        new_upvote = Upvote(user_id=user.id, target_type=t_type, target_id=target_id)
        db.add(new_upvote)
        new_count = 1
        has_upvoted = True

    if t_type == TargetType.QUESTION:
        item = db.query(PublicQuestion).filter(PublicQuestion.id == target_id).first()
    else:
        item = db.query(PublicReply).filter(PublicReply.id == target_id).first()

    if item:
        item.upvote_count = max(0, item.upvote_count + new_count)
        db.commit()
        count = item.upvote_count
    else:
        db.commit()
        count = 0

    btn_class = "text-primary-600 font-semibold" if has_upvoted else "text-slate-500"
    icon = "▲"
    return HTMLResponse(f'''
        <button
            hx-post="/qna/upvote/{target_type}/{target_id}"
            hx-target="this"
            hx-swap="outerHTML"
            class="flex items-center gap-1 text-sm {btn_class} hover:text-primary-600 transition-colors"
        >
            {icon} {count}
        </button>
    ''')


# ─────────────────────────────────────────────
# REPORT (HTMX)
# ─────────────────────────────────────────────

def _report_icon_button_html(target_type: str, target_id: int) -> str:
    """Tombol ikon bendera awal (dipakai ulang jika user menekan Batal)."""
    title = "Laporkan pertanyaan ini" if target_type == "question" else "Laporkan jawaban ini"
    size = "13" if target_type == "question" else "12"
    return f"""
    <button type="button"
        hx-get="/qna/report-form/{target_type}/{target_id}"
        hx-target="#report-box-{target_type}-{target_id}"
        hx-swap="innerHTML"
        title="{title}"
        style="background:none; border:none; padding:2px 4px; cursor:pointer; color:var(--color-secondary); display:inline-flex; align-items:center; border-radius:4px;"
        onmouseover="this.style.color='#dc2626'" onmouseout="this.style.color='var(--color-secondary)'">
        <svg width="{size}" height="{size}" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
            <path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1zM4 22v-7"/>
        </svg>
    </button>
    """


def _reported_badge_html() -> str:
    """Label status setelah berhasil dilaporkan."""
    return """
    <span style="display:inline-flex; align-items:center; gap:4px; font-size:11px; color:var(--color-secondary);">
        <svg width="12" height="12" fill="var(--color-secondary)" viewBox="0 0 24 24">
            <path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1zM4 22v-7"/>
        </svg>
        Dilaporkan
    </span>
    """


@router.get("/report-form/{target_type}/{target_id}", response_class=HTMLResponse)
def get_report_form(
    target_type: str,
    target_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """Menampilkan form mini HTMX untuk mengisi alasan laporan."""
    user = _get_user(request, db)
    if not user:
        return HTMLResponse('<span style="font-size:11px; color:#dc2626;">Login diperlukan</span>', status_code=401)

    if target_type not in ("question", "reply"):
        return HTMLResponse("", status_code=400)

    return HTMLResponse(f"""
    <form hx-post="/qna/report/{target_type}/{target_id}"
          hx-target="#report-box-{target_type}-{target_id}"
          hx-swap="innerHTML"
          style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
        <input type="text" name="reason" required maxlength="300"
               placeholder="Alasan laporan..."
               style="font-size:12px; padding:4px 8px; border:1px solid var(--color-border); border-radius:6px; width:170px; outline:none;" />
        <button type="submit"
                style="font-size:11px; font-weight:600; padding:4px 10px; border:none; border-radius:6px; background:#dc2626; color:#fff; cursor:pointer;">
            Kirim
        </button>
        <button type="button"
                hx-get="/qna/report-cancel/{target_type}/{target_id}"
                hx-target="#report-box-{target_type}-{target_id}"
                hx-swap="innerHTML"
                style="font-size:11px; padding:4px 8px; border:1px solid var(--color-border); border-radius:6px; background:transparent; color:var(--color-secondary); cursor:pointer;">
            Batal
        </button>
    </form>
    """)


@router.get("/report-cancel/{target_type}/{target_id}", response_class=HTMLResponse)
def cancel_report_form(target_type: str, target_id: int):
    """Mengembalikan tombol ikon bendera jika user membatalkan laporan."""
    if target_type not in ("question", "reply"):
        return HTMLResponse("", status_code=400)
    return HTMLResponse(_report_icon_button_html(target_type, target_id))


@router.post("/report/{target_type}/{target_id}", response_class=HTMLResponse)
def submit_report(
    target_type: str,
    target_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    reason: str = Form(...),
    db: Session = Depends(get_db),
):
    """Menyimpan laporan ke tabel reports dan mengirim notifikasi ke email UI."""
    user = _get_user(request, db)
    if not user:
        return HTMLResponse('<span style="font-size:11px; color:#dc2626;">Login diperlukan</span>', status_code=401)

    if target_type not in ("question", "reply"):
        return HTMLResponse("", status_code=400)

    # Validasi target ada & ambil preview konten
    if target_type == "question":
        target = db.query(PublicQuestion).filter(PublicQuestion.id == target_id).first()
        question_id = target.id if target else None
        preview = f"{target.title} — {target.body}" if target else ""
    else:
        target = db.query(PublicReply).filter(PublicReply.id == target_id).first()
        question_id = target.question_id if target else None
        preview = target.body if target else ""

    if not target:
        return HTMLResponse('<span style="font-size:11px; color:#dc2626;">Konten tidak ditemukan</span>', status_code=404)

    if target.author_id == user.id:
        return HTMLResponse('<span style="font-size:11px; color:#dc2626;">Tidak bisa melapor konten sendiri</span>', status_code=400)

    clean_reason = reason.strip()
    if not clean_reason:
        return HTMLResponse(_report_icon_button_html(target_type, target_id))

    # Cek duplikasi laporan dari user yang sama
    existing = db.query(Report).filter(
        Report.reporter_id == user.id,
        Report.target_type == target_type,
        Report.target_id == target_id,
    ).first()

    if not existing:
        new_report = Report(
            reporter_id=user.id,
            target_type=target_type,
            target_id=target_id,
            reason=clean_reason[:300],
        )
        db.add(new_report)
        db.commit()

        # Kirim notifikasi email di background
        base_url = str(request.base_url).rstrip("/")
        thread_url = f"{base_url}/qna/{question_id}"
        background_tasks.add_task(
            send_report_email,
            target_type=target_type,
            target_id=target_id,
            reason=clean_reason[:300],
            reporter_email=user.email,
            content_preview=preview,
            thread_url=thread_url,
        )

    return HTMLResponse(_reported_badge_html())


# ─────────────────────────────────────────────
# PERTANYAANKU & JAWABANKU
# ─────────────────────────────────────────────

@router.get("/saya/aktivitas", response_class=HTMLResponse)
def my_activity(request: Request, tab: str = "pertanyaan", db: Session = Depends(get_db)):
    """
    Halaman aktivitas pengguna: pertanyaan dan jawaban miliknya sendiri.
    """
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    if tab != "jawaban":
        tab = "pertanyaan"

    question_total = db.query(PublicQuestion).filter(PublicQuestion.author_id == user.id).count()
    reply_total = db.query(PublicReply).filter(PublicReply.author_id == user.id).count()

    questions, replies = [], []
    if tab == "pertanyaan":
        questions = (
            db.query(PublicQuestion, func.count(PublicReply.id))
            .outerjoin(PublicReply, PublicReply.question_id == PublicQuestion.id)
            .filter(PublicQuestion.author_id == user.id)
            .group_by(PublicQuestion.id)
            .order_by(PublicQuestion.created_at.desc())
            .all()
        )
    else:
        replies = (
            db.query(PublicReply, PublicQuestion.title)
            .join(PublicQuestion, PublicQuestion.id == PublicReply.question_id)
            .filter(PublicReply.author_id == user.id)
            .order_by(PublicReply.created_at.desc())
            .all()
        )

    return templates.TemplateResponse("public_qna/mine.html", {
        "request": request,
        "session_user": user,
        "tab": tab,
        "question_total": question_total,
        "reply_total": reply_total,
        "questions": questions,
        "replies": replies,
    })


# ─────────────────────────────────────────────
# EDIT & HAPUS TULISAN SENDIRI
# ─────────────────────────────────────────────

def _own_question(db: Session, user: User, question_id: int):
    """Ambil pertanyaan milik user, atau None kalau tidak ada atau bukan miliknya."""
    return db.query(PublicQuestion).filter(
        PublicQuestion.id == question_id,
        PublicQuestion.author_id == user.id,
    ).first()


def _own_reply(db: Session, user: User, reply_id: int):
    """Ambil jawaban milik user, atau None kalau tidak ada atau bukan miliknya."""
    return db.query(PublicReply).filter(
        PublicReply.id == reply_id,
        PublicReply.author_id == user.id,
    ).first()


@router.get("/{question_id}/edit", response_class=HTMLResponse)
def edit_question_page(question_id: int, request: Request, db: Session = Depends(get_db)):
    """Formulir edit pertanyaan (hanya untuk penulisnya)."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    question = _own_question(db, user, question_id)
    if not question:
        return RedirectResponse(url="/qna/saya/aktivitas", status_code=302)
    return templates.TemplateResponse("public_qna/edit.html", {
        "request": request, "session_user": user,
        "kind": "question", "item": question,
        "action": f"/qna/{question.id}/edit",
        "back_url": "/qna/saya/aktivitas?tab=pertanyaan",
    })


@router.post("/{question_id}/edit", response_class=HTMLResponse)
def edit_question_submit(
    question_id: int,
    request: Request,
    title: str = Form(...),
    body: str = Form(...),
    topic_tag: str = Form(""),
    db: Session = Depends(get_db),
):
    """Simpan hasil edit pertanyaan. Status anonim tidak diubah."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    question = _own_question(db, user, question_id)
    if not question:
        return RedirectResponse(url="/qna/saya/aktivitas", status_code=302)

    title, body, topic_tag = title.strip(), body.strip(), topic_tag.strip()
    if not title or not body:
        return templates.TemplateResponse("public_qna/edit.html", {
            "request": request, "session_user": user,
            "kind": "question", "item": question,
            "action": f"/qna/{question.id}/edit",
            "back_url": "/qna/saya/aktivitas?tab=pertanyaan",
            "draft": {"title": title, "body": body, "topic_tag": topic_tag},
            "error": "Judul dan isi pertanyaan tidak boleh kosong.",
        }, status_code=400)

    question.title = title[:300]
    question.body = body
    question.topic_tag = topic_tag[:100] or None
    db.commit()
    return RedirectResponse(url=f"/qna/{question.id}", status_code=302)


@router.post("/{question_id}/delete")
def delete_question(question_id: int, request: Request, db: Session = Depends(get_db)):
    """
    Hapus pertanyaan milik sendiri beserta semua jawaban, upvote, dan laporan terkait.
    """
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    question = _own_question(db, user, question_id)
    if not question:
        return RedirectResponse(url="/qna/saya/aktivitas", status_code=302)

    reply_ids = [rid for (rid,) in db.query(PublicReply.id).filter(
        PublicReply.question_id == question.id).all()]
    if reply_ids:
        db.query(Upvote).filter(
            Upvote.target_type == TargetType.REPLY,
            Upvote.target_id.in_(reply_ids),
        ).delete(synchronize_session=False)
        db.query(Report).filter(
            Report.target_type == "reply",
            Report.target_id.in_(reply_ids),
        ).delete(synchronize_session=False)
        db.query(PublicReply).filter(
            PublicReply.question_id == question.id,
        ).delete(synchronize_session=False)
    db.query(Upvote).filter(
        Upvote.target_type == TargetType.QUESTION,
        Upvote.target_id == question.id,
    ).delete(synchronize_session=False)
    db.query(Report).filter(
        Report.target_type == "question",
        Report.target_id == question.id,
    ).delete(synchronize_session=False)
    db.delete(question)
    db.commit()
    return RedirectResponse(url="/qna/saya/aktivitas?tab=pertanyaan", status_code=302)


@router.get("/reply/{reply_id}/edit", response_class=HTMLResponse)
def edit_reply_page(reply_id: int, request: Request, db: Session = Depends(get_db)):
    """Formulir edit jawaban (hanya untuk penulisnya)."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    reply = _own_reply(db, user, reply_id)
    if not reply:
        return RedirectResponse(url="/qna/saya/aktivitas?tab=jawaban", status_code=302)
    q_title = db.query(PublicQuestion.title).filter(PublicQuestion.id == reply.question_id).scalar()
    return templates.TemplateResponse("public_qna/edit.html", {
        "request": request, "session_user": user,
        "kind": "reply", "item": reply, "context_title": q_title,
        "action": f"/qna/reply/{reply.id}/edit",
        "back_url": "/qna/saya/aktivitas?tab=jawaban",
    })


@router.post("/reply/{reply_id}/edit", response_class=HTMLResponse)
def edit_reply_submit(
    reply_id: int,
    request: Request,
    body: str = Form(...),
    db: Session = Depends(get_db),
):
    """Simpan hasil edit jawaban. Status anonim tidak diubah."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    reply = _own_reply(db, user, reply_id)
    if not reply:
        return RedirectResponse(url="/qna/saya/aktivitas?tab=jawaban", status_code=302)

    body = body.strip()
    if not body:
        q_title = db.query(PublicQuestion.title).filter(PublicQuestion.id == reply.question_id).scalar()
        return templates.TemplateResponse("public_qna/edit.html", {
            "request": request, "session_user": user,
            "kind": "reply", "item": reply, "context_title": q_title,
            "action": f"/qna/reply/{reply.id}/edit",
            "back_url": "/qna/saya/aktivitas?tab=jawaban",
            "draft": {"body": body},
            "error": "Isi jawaban tidak boleh kosong.",
        }, status_code=400)

    reply.body = body
    db.commit()
    return RedirectResponse(url=f"/qna/{reply.question_id}", status_code=302)


@router.post("/reply/{reply_id}/delete")
def delete_reply(reply_id: int, request: Request, db: Session = Depends(get_db)):
    """Hapus jawaban milik sendiri beserta upvote dan laporan terkait."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    reply = _own_reply(db, user, reply_id)
    if not reply:
        return RedirectResponse(url="/qna/saya/aktivitas?tab=jawaban", status_code=302)

    db.query(Upvote).filter(
        Upvote.target_type == TargetType.REPLY,
        Upvote.target_id == reply.id,
    ).delete(synchronize_session=False)
    db.query(Report).filter(
        Report.target_type == "reply",
        Report.target_id == reply.id,
    ).delete(synchronize_session=False)
    db.delete(reply)
    db.commit()
    return RedirectResponse(url="/qna/saya/aktivitas?tab=jawaban", status_code=302)