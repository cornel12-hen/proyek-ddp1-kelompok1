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
- GET/POST /qna/report-*         → Formulir & pengiriman laporan (HTMX endpoint)
"""

import html
import json
from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.database import get_db
from app.models import PublicQuestion, PublicReply, Upvote, Report, TargetType, User
from app.services.search_engine import search_questions
from app.services.identity_service import generate_alias
from app.services.email_service import send_report_email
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
        PublicReply.question_id == question.id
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
    """
    user = _get_user(request, db)
    if not user:
        return HTMLResponse('<span class="text-red-500 text-xs">Login diperlukan</span>', status_code=401)

    kind = target_type.lower()
    if kind not in UPVOTE_TARGETS:
        return HTMLResponse("", status_code=400)
    t_type, model = UPVOTE_TARGETS[kind]

    existing = db.query(Upvote).filter(
    target_id = decode_id(target_key)
    item = db.get(model, target_id) if target_id else None
    if not item:
        return HTMLResponse('<span class="text-xs">Tidak ditemukan</span>', status_code=404)

    vote_filter = (
        Upvote.user_id == user.id,
        Upvote.target_type == t_type,
        Upvote.target_id == item.id,
    )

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
# REPORT
# ─────────────────────────────────────────────

def _report_icon_button_html(target_type: str, target_id: int) -> str:
    """Tombol ikon bendera awal."""
    title = "Laporkan pertanyaan ini" if target_type == "question" else "Laporkan jawaban ini"
    size = "13" if target_type == "question" else "12"
    return f"""
    <button type="button"
        hx-get="/qna/report-form/{target_type}/{target_id}"
        hx-target="#report-box-{target_type}-{target_id}"
        hx-swap="innerHTML"
        title="{title}"
        style="background:none; border:none; padding:2px 4px; cursor:pointer; color:var(--color-secondary); display:inline-flex; align-items:center; border-radius:4px; transition:color 0.15s;"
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
    """Menampilkan Modal Pop-up HTMX dengan Light Mode tetap dan Dark Mode abu-abu gelap netral sesuai kartu UI."""
    user = _get_user(request, db)
    if not user:
        return HTMLResponse('<span style="font-size:11px; color:#dc2626;">Login diperlukan</span>', status_code=401)

    if target_type not in ("question", "reply"):
        return HTMLResponse("", status_code=400)

    jenis_label = "Pertanyaan" if target_type == "question" else "Jawaban"

    return HTMLResponse(f"""
    {_report_icon_button_html(target_type, target_id)}

    <style>
        /* Default: Mode Terang (tetap seperti yang sudah pas) */
        #report-modal-box {{
            background-color: #ffffff;
            color: #0f172a;
            border: 1px solid #e2e8f0;
        }}
        #report-modal-box .rm-input {{
            background-color: #f8fafc;
            color: #0f172a;
            border: 1px solid #cbd5e1;
        }}
        #report-modal-box .rm-divider {{
            border-color: #e2e8f0;
        }}
        #report-modal-box .rm-muted {{
            color: #64748b;
        }}

        /* Mode Gelap: Abu-abu gelap netral menyatu dengan card UI */
        #report-modal-box.is-dark {{
            background-color: #1c1c1f !important;
            color: #f4f4f5 !important;
            border-color: #2e2e32 !important;
        }}
        #report-modal-box.is-dark .rm-input {{
            background-color: #121214 !important;
            color: #f4f4f5 !important;
            border-color: #323236 !important;
        }}
        #report-modal-box.is-dark .rm-input option {{
            background-color: #1c1c1f;
            color: #f4f4f5;
        }}
        #report-modal-box.is-dark .rm-divider {{
            border-color: #2e2e32 !important;
        }}
        #report-modal-box.is-dark .rm-muted {{
            color: #a1a1aa !important;
        }}
    </style>

    <!-- Backdrop Overlay -->
    <div id="report-modal-backdrop"
         hx-get="/qna/report-cancel/{target_type}/{target_id}"
         hx-target="#report-box-{target_type}-{target_id}"
         hx-swap="innerHTML"
         style="position:fixed; inset:0; z-index:9999; background:rgba(0, 0, 0, 0.65); backdrop-filter:blur(2px); display:flex; align-items:center; justify-content:center; padding:16px;">

        <!-- Kotak Modal Pop-up -->
        <div id="report-modal-box"
             onclick="event.stopPropagation()"
             style="width:100%; max-width:440px; border-radius:14px; box-shadow:0 20px 40px rgba(0,0,0,0.5); padding:20px; text-align:left; font-family:inherit; transition:background-color 0.2s, color 0.2s, border-color 0.2s;">

            <!-- Header Modal -->
            <div class="rm-divider" style="display:flex; align-items:center; justify-content:space-between; margin-bottom:12px; padding-bottom:10px; border-bottom-width:1px; border-bottom-style:solid;">
                <div style="display:flex; align-items:center; gap:8px;">
                    <span style="display:inline-flex; align-items:center; justify-content:center; width:28px; height:28px; border-radius:8px; background:rgba(220,38,38,0.15); color:#ef4444;">
                        <svg width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
                            <path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1zM4 22v-7"/>
                        </svg>
                    </span>
                    <div>
                        <div style="font-size:14px; font-weight:700;">Laporkan {jenis_label}</div>
                        <div class="rm-muted" style="font-size:11px;">Laporan akan diteruskan ke moderator</div>
                    </div>
                </div>
                <button type="button"
                        hx-get="/qna/report-cancel/{target_type}/{target_id}"
                        hx-target="#report-box-{target_type}-{target_id}"
                        hx-swap="innerHTML"
                        title="Tutup"
                        class="rm-muted"
                        style="background:none; border:none; font-size:18px; line-height:1; cursor:pointer; padding:4px 6px; border-radius:6px;">
                    &times;
                </button>
            </div>

            <!-- Form Isi Laporan -->
            <form hx-post="/qna/report/{target_type}/{target_id}"
                  hx-target="#report-box-{target_type}-{target_id}"
                  hx-swap="innerHTML"
                  style="display:flex; flex-direction:column; gap:12px;">

                <div style="display:flex; flex-direction:column; gap:5px;">
                    <label style="font-size:12px; font-weight:600;">
                        Kategori Pelanggaran <span style="color:#ef4444;">*</span>
                    </label>
                    <select name="category" required class="rm-input"
                            style="width:100%; font-size:13px; padding:8px 10px; border-radius:8px; outline:none;">
                        <option value="" disabled selected>Pilih kategori pelanggaran...</option>
                        <option value="Spam / Promosi">Spam / Promosi / Iklan</option>
                        <option value="Ujaran Kebencian / Pelecehan">Ujaran Kebencian / SARA / Pelecehan</option>
                        <option value="Kecurangan Akademik / Plagiarisme">Kecurangan Akademik / Plagiarisme</option>
                        <option value="Tidak Relevan / Out of Topic">Tidak Relevan / Out of Topic</option>
                        <option value="Informasi Palsu / Menyesatkan">Informasi Palsu / Menyesatkan</option>
                        <option value="Lainnya">Lainnya</option>
                    </select>
                </div>

                <div style="display:flex; flex-direction:column; gap:5px;">
                    <label style="font-size:12px; font-weight:600;">
                        Keterangan Tambahan
                    </label>
                    <textarea name="details" rows="4" maxlength="280" class="rm-input"
                              placeholder="Jelaskan detail laporanmu secara leluasa di sini (maks. 280 karakter)..."
                              style="width:100%; box-sizing:border-box; font-size:13px; padding:8px 10px; border-radius:8px; outline:none; resize:vertical; font-family:inherit;"></textarea>
                </div>

                <!-- Tombol Aksi -->
                <div class="rm-divider" style="display:flex; align-items:center; justify-content:flex-end; gap:8px; margin-top:4px; padding-top:10px; border-top-width:1px; border-top-style:solid;">
                    <button type="button"
                            hx-get="/qna/report-cancel/{target_type}/{target_id}"
                            hx-target="#report-box-{target_type}-{target_id}"
                            hx-swap="innerHTML"
                            class="rm-muted rm-divider"
                            style="font-size:12px; font-weight:500; padding:7px 14px; border-width:1px; border-style:solid; border-radius:8px; background:transparent; cursor:pointer;">
                        Batal
                    </button>
                    <button type="submit"
                            style="font-size:12px; font-weight:600; padding:7px 16px; border:none; border-radius:8px; background:#dc2626; color:#ffffff; cursor:pointer;">
                        Kirim Laporan
                    </button>
                </div>
            </form>
        </div>
    </div>

    <script>
        (function() {{
            function syncModalTheme() {{
                const box = document.getElementById('report-modal-box');
                if (!box) return;

                // Cek semua kemungkinan indikator dark mode di halaman
                const htmlEl = document.documentElement;
                const bodyEl = document.body;
                const hasDarkAttr =
                    htmlEl.classList.contains('dark') ||
                    bodyEl.classList.contains('dark') ||
                    htmlEl.getAttribute('data-theme') === 'dark' ||
                    bodyEl.getAttribute('data-theme') === 'dark' ||
                    localStorage.getItem('theme') === 'dark';

                // Cek juga kecerahan warna teks/latar aktual di halaman
                const textColor = getComputedStyle(bodyEl).color;
                const textRgb = textColor.match(/\\d+/g);
                const isLightText = textRgb
                    ? ((parseInt(textRgb[0]) * 299 + parseInt(textRgb[1]) * 587 + parseInt(textRgb[2]) * 114) / 1000) > 160
                    : false;

                if (hasDarkAttr || isLightText) {{
                    box.classList.add('is-dark');
                }} else {{
                    box.classList.remove('is-dark');
                }}
            }}

            syncModalTheme();

            // Pantau langsung jika user klik tombol Matahari/Bulan saat modal sedang terbuka
            const observer = new MutationObserver(syncModalTheme);
            observer.observe(document.documentElement, {{ attributes: true, attributeFilter: ['class', 'data-theme', 'style'] }});
            observer.observe(document.body, {{ attributes: true, attributeFilter: ['class', 'data-theme', 'style'] }});
        }})();
    </script>
    """)

@router.get("/report-cancel/{target_type}/{target_id}", response_class=HTMLResponse)
def cancel_report_form(target_type: str, target_id: int):
    """Menutup modal pop-up dan mengembalikan tombol ikon bendera."""
    if target_type not in ("question", "reply"):
        return HTMLResponse("", status_code=400)
    return HTMLResponse(_report_icon_button_html(target_type, target_id))


@router.post("/report/{target_type}/{target_id}", response_class=HTMLResponse)
def submit_report(
    target_type: str,
    target_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    category: str = Form(...),
    details: str = Form(""),
    db: Session = Depends(get_db),
):
    """Menyimpan laporan (kategori + keterangan detail) dan mengirim notifikasi ke email UI."""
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

    clean_category = category.strip()
    clean_details = details.strip()
    if not clean_category:
        return HTMLResponse(_report_icon_button_html(target_type, target_id))

    full_reason = f"[{clean_category}] {clean_details}" if clean_details else f"[{clean_category}]"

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
            reason=full_reason[:300],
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
            reason=full_reason[:300],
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
    Hapus pertanyaan milik sendiri beserta semua jawaban, upvote, dan laporan terkait.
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
    db.query(Report).filter(
        Report.target_type == "reply",
        Report.target_id == reply.id,
    ).delete(synchronize_session=False)
    db.delete(reply)
    db.commit()
    return RedirectResponse(url="/qna/saya/aktivitas?tab=jawaban", status_code=302)