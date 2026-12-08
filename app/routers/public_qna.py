"""
public_qna.py
-------------
Router untuk Forum Publik (Public QnA). {q} = ID publik 6 karakter (app/urls.py).
- GET  /qna                       → Feed semua pertanyaan publik (+ search)
- GET  /qna/ask                   → Formulir pertanyaan baru
- POST /qna/ask                   → Simpan pertanyaan baru
- GET  /qna/{q}/{slug}/           → Detail thread (pertanyaan + semua jawaban)
- GET  /qna/{q}                   → Redirect ke URL kanonik (termasuk URL lama /qna/8)
- POST /qna/{q}/reply             → Tambah jawaban ke thread
- POST /qna/upvote/{type}/{id}    → Toggle upvote (HTMX endpoint)
"""

import json
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.database import get_db
from app.models import PublicQuestion, PublicReply, Upvote, TargetType, User
from app.services.search_engine import search_questions
from app.services.identity_service import generate_alias
from app.templating import templates
from app.urls import decode_id, decode_id_or_legacy, encode_id, question_url, slugify

router = APIRouter(prefix="/qna", tags=["Public QnA"])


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

    Parameters
    ----------
    q    : kata kunci pencarian (BM25)
    tag  : filter berdasarkan tag topik
    sort : 'recent' (default) atau 'popular'
    """
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    # Filter tag dan sorting di level database
    query = db.query(PublicQuestion)
    if tag:
        query = query.filter(PublicQuestion.topic_tag.ilike(f"%{tag}%"))

    if sort == "popular":
        query = query.order_by(PublicQuestion.upvote_count.desc(),
                               PublicQuestion.created_at.desc())
    else:
        query = query.order_by(PublicQuestion.created_at.desc())

    all_questions = query.all()

    # Siapkan data untuk template
    questions_data = []
    for ques in all_questions:
        author = db.query(User).filter(User.id == ques.author_id).first()
        display = _display_name(author, ques.is_anonymous) if author else "Pengguna Tidak Dikenal"
        reply_count = db.query(PublicReply).filter(PublicReply.question_id == ques.id).count()

        # Cek apakah user sudah upvote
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
            "reply_count": reply_count,
            "created_at": ques.created_at,
        })

    # Pencarian BM25 jika ada kata kunci
    if q.strip():
        scored = search_questions(q, questions_data)
        questions_data = [item for item, score in scored if score > 0]

    # Tag paling sering dipakai, untuk chip filter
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

    if not title.strip() or not body.strip():
        return RedirectResponse(url="/qna/ask", status_code=302)

    question = PublicQuestion(
        author_id=user.id,
        title=title.strip()[:300],
        body=body.strip(),
        topic_tag=topic_tag.strip()[:100] or None,
        is_anonymous=is_anonymous,
        upvote_count=0,
    )
    db.add(question)
    db.commit()
    db.refresh(question)

    return RedirectResponse(url=question_url(question.id, question.title), status_code=302)


# ─────────────────────────────────────────────
# THREAD DETAIL
# ─────────────────────────────────────────────

@router.get("/{question_key}", include_in_schema=False)
def thread_detail_redirect(question_key: str, request: Request, db: Session = Depends(get_db)):
    """URL tanpa slug atau URL lama (/qna/8) -> URL kanonik /qna/{id}/{slug}/."""
    if not _get_user(request, db):
        return RedirectResponse(url="/login", status_code=302)
    question_id = decode_id_or_legacy(question_key)
    question = db.get(PublicQuestion, question_id) if question_id else None
    if not question:
        return RedirectResponse(url="/qna", status_code=302)
    return RedirectResponse(url=question_url(question.id, question.title), status_code=302)


@router.get("/{question_key}/{slug}/", response_class=HTMLResponse)
def thread_detail(question_key: str, slug: str, request: Request, db: Session = Depends(get_db)):
    """Tampilkan detail thread: pertanyaan + semua jawaban."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    question_id = decode_id(question_key)
    question = db.get(PublicQuestion, question_id) if question_id else None
    if not question:
        return RedirectResponse(url="/qna", status_code=302)

    # Slug salah/lama (misalnya judul sudah diedit) -> arahkan ke slug terbaru
    if slug != slugify(question.title):
        return RedirectResponse(url=question_url(question.id, question.title), status_code=302)

    # Resolve display name untuk pertanyaan
    author = db.query(User).filter(User.id == question.author_id).first()
    q_display = _display_name(author, question.is_anonymous) if author else "Pengguna Tidak Dikenal"

    # Check upvote status for question
    q_upvoted = db.query(Upvote).filter(
        Upvote.user_id == user.id,
        Upvote.target_type == TargetType.QUESTION,
        Upvote.target_id == question.id,
    ).first() is not None

    # Take all the answer
    replies_raw = db.query(PublicReply).filter(
        PublicReply.question_id == question.id
    ).order_by(PublicReply.upvote_count.desc(), PublicReply.created_at.asc()).all()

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
            "created_at": rep.created_at,
            "is_anonymous": rep.is_anonymous,
        })

    return templates.TemplateResponse("public_qna/thread.html", {
        "request": request,
        "session_user": user,
        "question": question,
        "q_display": q_display,
        "q_upvoted": q_upvoted,
        "replies": replies_data,
    })


# ─────────────────────────────────────────────
# REPLY
# ─────────────────────────────────────────────

@router.post("/{question_key}/reply")
def post_reply(
    question_key: str,
    request: Request,
    body: str = Form(...),
    is_anonymous: bool = Form(False),
    db: Session = Depends(get_db),
):
    """Tambah jawaban ke thread."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    question_id = decode_id(question_key)
    question = db.get(PublicQuestion, question_id) if question_id else None
    if not question:
        return RedirectResponse(url="/qna", status_code=302)

    if body.strip():
        db.add(PublicReply(
            question_id=question.id,
            author_id=user.id,
            body=body.strip(),
            is_anonymous=is_anonymous,
            upvote_count=0,
        ))
        db.commit()

    return RedirectResponse(url=question_url(question.id, question.title), status_code=302)


# ─────────────────────────────────────────────
# UPVOTE (HTMX)
# ─────────────────────────────────────────────

UPVOTE_TARGETS = {
    "question": (TargetType.QUESTION, PublicQuestion),
    "reply": (TargetType.REPLY, PublicReply),
}


def _upvote_button(kind: str, target_id: int, count: int, voted: bool) -> HTMLResponse:
    """Render tombol upvote dengan macro yang sama seperti di template."""
    macro = templates.get_template("public_qna/_upvote.html").module.upvote_button
    return HTMLResponse(str(macro(kind, target_id, count, voted)))


@router.post("/upvote/{target_type}/{target_key}", response_class=HTMLResponse)
def toggle_upvote(
    target_type: str,
    target_key: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Toggle upvote on a question or reply.
    Called by HTMX — returns HTML snippet for the upvote button.
    target_type: "question" or "reply"
    """
    user = _get_user(request, db)
    if not user:
        return HTMLResponse('<span class="text-red-500 text-xs">Login diperlukan</span>', status_code=401)

    kind = target_type.lower()
    if kind not in UPVOTE_TARGETS:
        return HTMLResponse("", status_code=400)
    t_type, model = UPVOTE_TARGETS[kind]

    target_id = decode_id(target_key)
    item = db.get(model, target_id) if target_id else None
    if not item:
        return HTMLResponse('<span class="text-xs">Tidak ditemukan</span>', status_code=404)

    vote_filter = (
        Upvote.user_id == user.id,
        Upvote.target_type == t_type,
        Upvote.target_id == item.id,
    )

    # Hapus/tambah dengan query langsung dan ubah counter secara atomik di
    # database (count = count + 1), supaya klik ganda yang cepat tidak
    # menghasilkan 500 karena melanggar unique constraint uq_upvote.
    removed = db.query(Upvote).filter(*vote_filter).delete(synchronize_session=False)
    if removed:
        db.query(model).filter(model.id == item.id, model.upvote_count > 0).update(
            {model.upvote_count: model.upvote_count - 1}, synchronize_session=False
        )
        db.commit()
        has_upvoted = False
    else:
        try:
            db.add(Upvote(user_id=user.id, target_type=t_type, target_id=item.id))
            db.flush()
            db.query(model).filter(model.id == item.id).update(
                {model.upvote_count: model.upvote_count + 1}, synchronize_session=False
            )
            db.commit()
        except IntegrityError:
            # Request lain dari user yang sama sudah menambahkan upvote ini
            db.rollback()
        has_upvoted = True

    db.refresh(item)
    return _upvote_button(kind, item.id, item.upvote_count, has_upvoted)



# ─────────────────────────────────────────────
# PERTANYAANKU & JAWABANKU
# ─────────────────────────────────────────────

@router.get("/saya/aktivitas", response_class=HTMLResponse)
def my_activity(request: Request, tab: str = "pertanyaan", db: Session = Depends(get_db)):
    """
    Halaman aktivitas pengguna: pertanyaan dan jawaban miliknya sendiri.

    Parameters
    ----------
    tab : 'pertanyaan' (default) atau 'jawaban'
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
        # Satu query: pertanyaan milik user + jumlah jawabannya
        questions = (
            db.query(PublicQuestion, func.count(PublicReply.id))
            .outerjoin(PublicReply, PublicReply.question_id == PublicQuestion.id)
            .filter(PublicQuestion.author_id == user.id)
            .group_by(PublicQuestion.id)
            .order_by(PublicQuestion.created_at.desc())
            .all()
        )
    else:
        # Satu query: jawaban milik user + judul pertanyaannya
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

def _own_question(db: Session, user: User, question_key: str):
    """Ambil pertanyaan milik user, atau None kalau tidak ada atau bukan miliknya."""
    question_id = decode_id(question_key)
    if not question_id:
        return None
    return db.query(PublicQuestion).filter(
        PublicQuestion.id == question_id,
        PublicQuestion.author_id == user.id,
    ).first()


def _own_reply(db: Session, user: User, reply_key: str):
    """Ambil jawaban milik user, atau None kalau tidak ada atau bukan miliknya."""
    reply_id = decode_id(reply_key)
    if not reply_id:
        return None
    return db.query(PublicReply).filter(
        PublicReply.id == reply_id,
        PublicReply.author_id == user.id,
    ).first()


@router.get("/{question_key}/edit", response_class=HTMLResponse)
def edit_question_page(question_key: str, request: Request, db: Session = Depends(get_db)):
    """Formulir edit pertanyaan (hanya untuk penulisnya)."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    question = _own_question(db, user, question_key)
    if not question:
        return RedirectResponse(url="/qna/saya/aktivitas", status_code=302)
    return templates.TemplateResponse("public_qna/edit.html", {
        "request": request, "session_user": user,
        "kind": "question", "item": question,
        "action": f"/qna/{encode_id(question.id)}/edit",
        "back_url": "/qna/saya/aktivitas?tab=pertanyaan",
    })


@router.post("/{question_key}/edit", response_class=HTMLResponse)
def edit_question_submit(
    question_key: str,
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
    question = _own_question(db, user, question_key)
    if not question:
        return RedirectResponse(url="/qna/saya/aktivitas", status_code=302)

    title, body, topic_tag = title.strip(), body.strip(), topic_tag.strip()
    if not title or not body:
        return templates.TemplateResponse("public_qna/edit.html", {
            "request": request, "session_user": user,
            "kind": "question", "item": question,
            "action": f"/qna/{encode_id(question.id)}/edit",
            "back_url": "/qna/saya/aktivitas?tab=pertanyaan",
            "draft": {"title": title, "body": body, "topic_tag": topic_tag},
            "error": "Judul dan isi pertanyaan tidak boleh kosong.",
        }, status_code=400)

    question.title = title[:300]
    question.body = body
    question.topic_tag = topic_tag[:100] or None
    db.commit()
    return RedirectResponse(url=question_url(question.id, question.title), status_code=302)


@router.post("/{question_key}/delete")
def delete_question(question_key: str, request: Request, db: Session = Depends(get_db)):
    """
    Hapus pertanyaan milik sendiri beserta semua jawaban dan upvote-nya.
    Urutan penghapusan penting: data yang menempel dihapus lebih dulu.
    """
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    question = _own_question(db, user, question_key)
    if not question:
        return RedirectResponse(url="/qna/saya/aktivitas", status_code=302)

    reply_ids = [rid for (rid,) in db.query(PublicReply.id).filter(
        PublicReply.question_id == question.id).all()]
    if reply_ids:
        db.query(Upvote).filter(
            Upvote.target_type == TargetType.REPLY,
            Upvote.target_id.in_(reply_ids),
        ).delete(synchronize_session=False)
        db.query(PublicReply).filter(
            PublicReply.question_id == question.id,
        ).delete(synchronize_session=False)
    db.query(Upvote).filter(
        Upvote.target_type == TargetType.QUESTION,
        Upvote.target_id == question.id,
    ).delete(synchronize_session=False)
    db.delete(question)
    db.commit()
    return RedirectResponse(url="/qna/saya/aktivitas?tab=pertanyaan", status_code=302)


@router.get("/reply/{reply_key}/edit", response_class=HTMLResponse)
def edit_reply_page(reply_key: str, request: Request, db: Session = Depends(get_db)):
    """Formulir edit jawaban (hanya untuk penulisnya)."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    reply = _own_reply(db, user, reply_key)
    if not reply:
        return RedirectResponse(url="/qna/saya/aktivitas?tab=jawaban", status_code=302)
    q_title = db.query(PublicQuestion.title).filter(PublicQuestion.id == reply.question_id).scalar()
    return templates.TemplateResponse("public_qna/edit.html", {
        "request": request, "session_user": user,
        "kind": "reply", "item": reply, "context_title": q_title,
        "action": f"/qna/reply/{encode_id(reply.id)}/edit",
        "back_url": "/qna/saya/aktivitas?tab=jawaban",
    })


@router.post("/reply/{reply_key}/edit", response_class=HTMLResponse)
def edit_reply_submit(
    reply_key: str,
    request: Request,
    body: str = Form(...),
    db: Session = Depends(get_db),
):
    """Simpan hasil edit jawaban. Status anonim tidak diubah."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    reply = _own_reply(db, user, reply_key)
    if not reply:
        return RedirectResponse(url="/qna/saya/aktivitas?tab=jawaban", status_code=302)

    body = body.strip()
    if not body:
        q_title = db.query(PublicQuestion.title).filter(PublicQuestion.id == reply.question_id).scalar()
        return templates.TemplateResponse("public_qna/edit.html", {
            "request": request, "session_user": user,
            "kind": "reply", "item": reply, "context_title": q_title,
            "action": f"/qna/reply/{encode_id(reply.id)}/edit",
            "back_url": "/qna/saya/aktivitas?tab=jawaban",
            "draft": {"body": body},
            "error": "Isi jawaban tidak boleh kosong.",
        }, status_code=400)

    reply.body = body
    db.commit()
    question = db.get(PublicQuestion, reply.question_id)
    return RedirectResponse(url=question_url(question.id, question.title), status_code=302)


@router.post("/reply/{reply_key}/delete")
def delete_reply(reply_key: str, request: Request, db: Session = Depends(get_db)):
    """Hapus jawaban milik sendiri beserta upvote-nya."""
    user = _get_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    reply = _own_reply(db, user, reply_key)
    if not reply:
        return RedirectResponse(url="/qna/saya/aktivitas?tab=jawaban", status_code=302)

    db.query(Upvote).filter(
        Upvote.target_type == TargetType.REPLY,
        Upvote.target_id == reply.id,
    ).delete(synchronize_session=False)
    db.delete(reply)
    db.commit()
    return RedirectResponse(url="/qna/saya/aktivitas?tab=jawaban", status_code=302)