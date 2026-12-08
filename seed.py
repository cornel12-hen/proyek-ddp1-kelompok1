import json
import os
import sys

from dotenv import load_dotenv

load_dotenv()

sys.path.insert(0, os.path.dirname(__file__))

from passlib.context import CryptContext

from app.database import SessionLocal, create_all_tables
from app.models import (
    AnonymityMode,
    PublicQuestion,
    PublicReply,
    Quiz,
    QuizSubmission,
    QuizType,
    Space,
    SpaceMember,
    SpaceReply,
    SpaceResource,
    SpaceThread,
    TargetType,
    Upvote,
    User,
)
from app.routers.spaces import parse_quiz_json
from app.services.identity_service import generate_alias

pwd = CryptContext(schemes=["bcrypt"], deprecated="auto")


def _get_or_create_user(db, data: dict) -> User:
    user = db.query(User).filter(User.username == data["username"]).first()
    if user:
        if not user.anonymous_alias:
            user.anonymous_alias = generate_alias(user.id)
            db.commit()
        return user

    user = db.query(User).filter(User.email == data["email"]).first()
    if user:
        if not user.anonymous_alias:
            user.anonymous_alias = generate_alias(user.id)
            db.commit()
        return user

    user = User(
        username=data["username"],
        email=data["email"],
        full_name=data["full_name"],
        batch_year=data["batch_year"],
        password_hash=pwd.hash(data["password"]),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    user.anonymous_alias = generate_alias(user.id)
    db.commit()
    return user


def _ensure_member(db, space_id: int, user_id: int) -> None:
    exists = (
        db.query(SpaceMember)
        .filter(SpaceMember.space_id == space_id, SpaceMember.user_id == user_id)
        .first()
    )
    if not exists:
        db.add(SpaceMember(space_id=space_id, user_id=user_id))
        db.commit()


def _get_or_create_space(db, title: str, description: str, invite_code: str,
                         admin_id: int, anonymity_mode: AnonymityMode) -> Space:
    space = db.query(Space).filter(Space.invite_code == invite_code).first()
    if space:
        return space
    space = Space(
        title=title,
        description=description,
        invite_code=invite_code,
        admin_id=admin_id,
        anonymity_mode=anonymity_mode,
    )
    db.add(space)
    db.commit()
    db.refresh(space)
    return space


def _ensure_resource(db, space_id: int, title: str, content_md: str = None,
                     file_or_link_url: str = None) -> None:
    exists = (
        db.query(SpaceResource)
        .filter(SpaceResource.space_id == space_id, SpaceResource.title == title)
        .first()
    )
    if not exists:
        db.add(SpaceResource(
            space_id=space_id,
            title=title,
            content_md=content_md,
            file_or_link_url=file_or_link_url,
        ))
        db.commit()


def _get_or_create_thread(db, space_id: int, author_id: int, title: str,
                          body: str, is_anonymous: bool) -> SpaceThread:
    thread = (
        db.query(SpaceThread)
        .filter(SpaceThread.space_id == space_id, SpaceThread.title == title)
        .first()
    )
    if thread:
        return thread
    thread = SpaceThread(
        space_id=space_id,
        author_id=author_id,
        title=title,
        body=body,
        is_anonymous=is_anonymous,
    )
    db.add(thread)
    db.commit()
    db.refresh(thread)
    return thread


def _ensure_space_reply(db, thread_id: int, author_id: int, body: str,
                        is_anonymous: bool) -> None:
    exists = (
        db.query(SpaceReply)
        .filter(
            SpaceReply.thread_id == thread_id,
            SpaceReply.author_id == author_id,
            SpaceReply.body == body,
        )
        .first()
    )
    if not exists:
        db.add(SpaceReply(
            thread_id=thread_id,
            author_id=author_id,
            body=body,
            is_anonymous=is_anonymous,
        ))
        db.commit()


def _get_or_create_quiz(db, space_id: int, title: str, description: str,
                        quiz_type: QuizType, questions: list = None,
                        external_url: str = None) -> Quiz:
    quiz = (
        db.query(Quiz)
        .filter(Quiz.space_id == space_id, Quiz.title == title)
        .first()
    )
    if quiz:
        return quiz
    questions_json = None
    if quiz_type == QuizType.NATIVE and questions:
        questions_json = json.dumps(parse_quiz_json(json.dumps(questions)))
    quiz = Quiz(
        space_id=space_id,
        title=title,
        description=description,
        quiz_type=quiz_type,
        external_url=external_url,
        questions_json=questions_json,
    )
    db.add(quiz)
    db.commit()
    db.refresh(quiz)
    return quiz


def _ensure_quiz_submission(db, quiz: Quiz, user_id: int, answers: dict, total_score: float) -> None:
    exists = (
        db.query(QuizSubmission)
        .filter(QuizSubmission.quiz_id == quiz.id, QuizSubmission.user_id == user_id)
        .first()
    )
    if not exists:
        db.add(QuizSubmission(
            quiz_id=quiz.id,
            user_id=user_id,
            answers_json=json.dumps(answers),
            total_score=total_score,
        ))
        db.commit()


def _ensure_upvote(db, user_id: int, target_type: TargetType, target_id: int) -> None:
    exists = (
        db.query(Upvote)
        .filter(
            Upvote.user_id == user_id,
            Upvote.target_type == target_type,
            Upvote.target_id == target_id,
        )
        .first()
    )
    if not exists:
        db.add(Upvote(user_id=user_id, target_type=target_type, target_id=target_id))
        db.commit()


def main():
    create_all_tables()
    db = SessionLocal()

    try:
        print("Menjalankan seed database CLS (idempoten)...")

        # ── 1. Users ──────────────────────────────────────────────────────
        users_data = [
            {"username": "cornel_hw", "email": "cornel@ui.ac.id", "full_name": "Cornelius Henry", "batch_year": 2026, "password": "password123"},
            {"username": "hania_az", "email": "hania@ui.ac.id", "full_name": "Hania Aisyatu", "batch_year": 2026, "password": "password123"},
            {"username": "reja_ar", "email": "reja@ui.ac.id", "full_name": "Alfarreza Adiatna", "batch_year": 2026, "password": "password123"},
            {"username": "rahil_r", "email": "rahil@ui.ac.id", "full_name": "Rahil Ramadhan", "batch_year": 2026, "password": "password123"},
            {"username": "burhan_hayo", "email": "burhan@ui.ac.id", "full_name": "Burhan Hayuk", "batch_year": 2020, "password": "password123"},
        ]
        users = [_get_or_create_user(db, ud) for ud in users_data]
        cornel, hania, reja, rahil, burhan = users
        print(f"  [OK] {len(users)} pengguna siap")

        # ── 2. Collaborative Spaces ───────────────────────────────────────
        space_ddp = _get_or_create_space(
            db,
            title="DDP1 Kelas A 2026",
            description="Ruang diskusi mahasiswa DDP1 kelas A — materi kuliah, diskusi tugas, dan checkpoint kuis mingguan.",
            invite_code="DDP1A1",
            admin_id=cornel.id,
            anonymity_mode=AnonymityMode.USER_CHOICE,
        )
        for u in users:
            _ensure_member(db, space_ddp.id, u.id)

        _ensure_resource(
            db,
            space_ddp.id,
            title="Pengantar Python & Variabel",
            content_md=(
                "## Variabel di Python\n\n"
                "Variabel adalah wadah untuk menyimpan data.\n\n"
                "nama = 'Budi'\numur = 20\nprint(f'Halo, {nama}! Kamu berumur {umur} tahun.')\n\n"
                "Python bersifat dinamis — kamu tidak perlu mendeklarasikan tipe data secara eksplisit."
            ),
        )
        _ensure_resource(
            db,
            space_ddp.id,
            title="Slide Rekursi (Minggu 5)",
            content_md=(
                "## Rekursi\n\n"
                "Fungsi yang memanggil dirinya sendiri dengan masalah yang lebih kecil hingga mencapai base case."
            ),
            file_or_link_url="https://www.cs.cmu.edu/~15110-f12/Unit05PtB-handout.pdf",
        )
        _ensure_resource(
            db,
            space_ddp.id,
            title="Referensi: Python Official Docs",
            content_md="Dokumentasi resmi Python 3 untuk referensi built-in functions dan standard library.",
            file_or_link_url="https://docs.python.org/3/",
        )

        th1 = _get_or_create_thread(
            db,
            space_ddp.id,
            reja.id,
            title="Bingung dengan base case rekursi",
            body="Halo kak, aku bingung kapan harus berhenti rekursi. Kalau lupa menulis base case apa yang terjadi?",
            is_anonymous=False,
        )
        _ensure_space_reply(
            db,
            th1.id,
            cornel.id,
            "Kalau lupa base case, fungsi akan memanggil dirinya sendiri terus sampai batas call stack habis dan muncul RecursionError di Python. Pastikan setiap pemanggilan rekursif bergerak mendekati kondisi berhenti.",
            is_anonymous=False,
        )
        _ensure_space_reply(
            db,
            th1.id,
            hania.id,
            "Tips tambahan: selalu tulis base case di baris paling atas fungsi rekursif sebelum masuk ke recursive case.",
            is_anonymous=False,
        )

        th2 = _get_or_create_thread(
            db,
            space_ddp.id,
            rahil.id,
            title="Perbedaan list vs tuple dalam praktik?",
            body="Kapan sebaiknya kita pakai list dan kapan pakai tuple? Apa bedanya selain mutable/immutable?",
            is_anonymous=True,
        )
        _ensure_space_reply(
            db,
            th2.id,
            burhan.id,
            "Pakai list untuk kumpulan data homogen yang ukurannya bisa berubah (misal daftar nilai). Pakai tuple untuk data tetap/heterogen (misal koordinat (x, y) atau key dictionary).",
            is_anonymous=False,
        )

        quiz_ddp_questions = [
            {
                "question": "Fungsi yang memanggil dirinya sendiri disebut...",
                "answers": [
                    {"text": "Rekursi", "mark": 10},
                    {"text": "Iterasi", "mark": 0},
                    {"text": "Polimorfisme", "mark": 0},
                ],
            },
            {
                "question": "Struktur data Python manakah yang bersifat IMMUTABLE?",
                "answers": [
                    {"text": "List", "mark": 0},
                    {"text": "Tuple", "mark": 10},
                    {"text": "Dictionary", "mark": 0},
                    {"text": "Set", "mark": 0},
                ],
            },
            {
                "question": "Manakah tipe data urutan (sequence) di Python? (Pilih semua yang benar)",
                "answers": [
                    {"text": "List", "mark": 5},
                    {"text": "Tuple", "mark": 5},
                    {"text": "String", "mark": 5},
                    {"text": "Integer", "mark": 0},
                ],
            },
            {
                "question": "Jelaskan secara singkat mengapa base case wajib ada pada fungsi rekursif!",
                "answers": [],
            },
        ]
        quiz_ddp = _get_or_create_quiz(
            db,
            space_ddp.id,
            title="Kuis Rekursi & Tipe Data",
            description="Uji pemahamanmu tentang rekursi, mutability, dan tipe data Python.",
            quiz_type=QuizType.NATIVE,
            questions=quiz_ddp_questions,
        )
        _ensure_quiz_submission(
            db,
            quiz_ddp,
            reja.id,
            answers={
                "0": 0,
                "1": 1,
                "2": [0, 1, 2],
                "3": "Agar fungsi rekursif memiliki kondisi berhenti dan tidak menyebabkan RecursionError.",
            },
            total_score=35.0,
        )
        _get_or_create_quiz(
            db,
            space_ddp.id,
            title="Latihan Tambahan di Quizizz",
            description="Kerjakan soal tambahan di Quizizz untuk persiapan UTS.",
            quiz_type=QuizType.EXTERNAL,
            external_url="https://quizizz.com",
        )

        space_algo = _get_or_create_space(
            db,
            title="Klinik Algoritma & Kompleksitas",
            description="Space khusus tanya jawab anonim tentang analisis kompleksitas, rekurensi, dan pemecahan masalah.",
            invite_code="ALGO01",
            admin_id=hania.id,
            anonymity_mode=AnonymityMode.ANON_ONLY,
        )
        for u in (hania, cornel, reja, rahil):
            _ensure_member(db, space_algo.id, u.id)
        _ensure_resource(
            db,
            space_algo.id,
            title="Ringkasan Notasi Big-O",
            content_md="O(1) < O(log n) < O(n) < O(n log n) < O(n^2) < O(2^n).",
        )
        th_algo = _get_or_create_thread(
            db,
            space_algo.id,
            cornel.id,
            title="Cara cepat membedakan O(n log n) dan O(n^2)?",
            body="Kadang kalau ada nested loop tapi loop dalam dibagi dua tiap iterasi, kompleksitasnya jadi apa ya?",
            is_anonymous=True,
        )
        _ensure_space_reply(
            db,
            th_algo.id,
            hania.id,
            "Kalau loop luar jalan n kali dan loop dalam selalu dibagi 2 (i //= 2), total langkahnya sekitar n * log2(n), jadi O(n log n).",
            is_anonymous=False,
        )
        _get_or_create_quiz(
            db,
            space_algo.id,
            title="Checkpoint Kompleksitas Big-O",
            description="Evaluasi singkat analisis kompleksitas waktu dasar.",
            quiz_type=QuizType.NATIVE,
            questions=[
                {
                    "question": "Berapa kompleksitas waktu pencarian biner (binary search) pada array terurut?",
                    "answers": [
                        {"text": "O(1)", "mark": 0},
                        {"text": "O(log n)", "mark": 10},
                        {"text": "O(n)", "mark": 0},
                    ],
                }
            ],
        )
        print("  [OK] 2 Collaborative Spaces (materi, diskusi, dan kuis) siap")

        # ── 3. Public QnA & Upvotes ───────────────────────────────────────
        public_qs = [
            {
                "author": reja,
                "title": "Kenapa Python pakai indentasi bukan kurung kurawal?",
                "body": "Di bahasa lain seperti Java atau C++ ada {}, tapi Python pakai spasi/indentasi. Kenapa ya? Apakah ada alasan desainnya?",
                "topic_tag": "Python",
                "is_anonymous": False,
                "replies": [
                    (burhan, "Guido van Rossum mendesain Python dengan prinsip keterbacaan (readability counts). Indentasi memaksa semua kode punya struktur visual yang seragam.", False),
                    (cornel, "Setuju! Selain lebih rapi, kita juga terhindar dari bug klasik seperti dangling else akibat lupa kurung kurawal.", False),
                ],
                "upvoters": [cornel, hania, burhan],
            },
            {
                "author": rahil,
                "title": "Perbedaan == dan is di Python?",
                "body": "Saya sering bingung, kadang == dan is memberi hasil yang sama untuk angka kecil tapi berbeda untuk list atau string panjang. Kapan pakai yang mana?",
                "topic_tag": "Python",
                "is_anonymous": False,
                "replies": [
                    (hania, "== membandingkan nilai (value equality), sedangkan 'is' membandingkan identitas objek di memori (apakah menunjuk alamat yang sama). Untuk membandingkan dengan None selalu gunakan 'is None'.", False),
                ],
                "upvoters": [cornel, reja],
            },
            {
                "author": burhan,
                "title": "Cara debug infinite loop di Python?",
                "body": "Program saya stuck terus di terminal dan tidak mau berhenti. Bagaimana cara efektif melacak penyebab infinite loop?",
                "topic_tag": "Debugging",
                "is_anonymous": True,
                "replies": [
                    (reja, "Tekan Ctrl+C untuk menghentikan eksekusi, lalu lihat traceback baris mana yang sedang berjalan. Tambahkan print variabel kondisi loop di dalam while-nya.", False),
                ],
                "upvoters": [hania],
            },
            {
                "author": hania,
                "title": "Tips belajar algoritma untuk pemula dari nol?",
                "body": "Sebagai mahasiswa tahun pertama, strategi apa yang paling efektif untuk melatih logika pemrograman dan algoritma?",
                "topic_tag": "Tips",
                "is_anonymous": False,
                "replies": [
                    (burhan, "Biasakan trace kode di atas kertas sebelum ngoding, pahami alur loop & kondisi, lalu latihan soal bertahap dari level mudah setiap hari.", True),
                ],
                "upvoters": [cornel, rahil],
            },
            {
                "author": cornel,
                "title": "Apa itu time complexity O(n) dengan contoh sederhana?",
                "body": "Dosen sempat menyebut Big O notation saat membahas pencarian linear, tapi belum dijelaskan detail. Bisa bantu jelaskan?",
                "topic_tag": "Algoritma",
                "is_anonymous": False,
                "replies": [
                    (rahil, "O(n) artinya waktu eksekusi bertambah sebanding lurus dengan jumlah data n. Contohnya mencari angka tertentu di list yang belum terurut menggunakan satu for-loop.", False),
                ],
                "upvoters": [hania, reja, burhan],
            },
        ]

        for pq in public_qs:
            q = (
                db.query(PublicQuestion)
                .filter(PublicQuestion.title == pq["title"])
                .first()
            )
            if not q:
                q = PublicQuestion(
                    author_id=pq["author"].id,
                    title=pq["title"],
                    body=pq["body"],
                    topic_tag=pq.get("topic_tag"),
                    is_anonymous=pq["is_anonymous"],
                    upvote_count=0,
                )
                db.add(q)
                db.commit()
                db.refresh(q)

            for rep_author, rep_body, rep_anon in pq["replies"]:
                rep = (
                    db.query(PublicReply)
                    .filter(
                        PublicReply.question_id == q.id,
                        PublicReply.author_id == rep_author.id,
                        PublicReply.body == rep_body,
                    )
                    .first()
                )
                if not rep:
                    rep = PublicReply(
                        question_id=q.id,
                        author_id=rep_author.id,
                        body=rep_body,
                        is_anonymous=rep_anon,
                        upvote_count=0,
                    )
                    db.add(rep)
                    db.commit()
                    db.refresh(rep)

            for voter in pq["upvoters"]:
                _ensure_upvote(db, voter.id, TargetType.QUESTION, q.id)

            q.upvote_count = (
                db.query(Upvote)
                .filter(Upvote.target_type == TargetType.QUESTION, Upvote.target_id == q.id)
                .count()
            )
            db.commit()

        print("  [OK] 5 pertanyaan Forum Publik, jawaban, dan upvote siap")
        print("\n[OK] Seed selesai!")
        print("   Jalankan : uvicorn app.main:app --reload")
        print("   Username : cornel_hw / hania_az / reja_ar / rahil_r / burhan_hayo")
        print("   Password : password123")
        print("   Kode Space: DDP1A1 (User Choice), ALGO01 (Anon Only)")
    finally:
        db.close()


if __name__ == "__main__":
    main()
