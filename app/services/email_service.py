import os
import smtplib
from email.message import EmailMessage
from dotenv import load_dotenv

# Muat variabel dari file .env di root proyek
load_dotenv()


def send_report_email(
    target_type: str,
    target_id: int,
    reason: str,
    reporter_email: str,
    content_preview: str,
    thread_url: str,
) -> None:
    """Mengirim notifikasi laporan konten ke email moderator (@ui.ac.id)."""
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER")
    smtp_password = os.getenv("SMTP_PASSWORD")
    # receiver_email = os.getenv("REPORT_RECEIVER_EMAIL")
    receiver_email = ["cornelius.henry61@ui.ac.id", "muhammad.alif63@ui.ac.id"]

    # Jika .env belum diisi, tampilkan log di terminal saja agar tidak crash
    if not all([smtp_user, smtp_password, receiver_email]):
        print(f"[REPORT LOG] {target_type} #{target_id} dilaporkan oleh {reporter_email}: {reason}")
        return

    jenis = "Pertanyaan" if target_type == "question" else "Jawaban"

    msg = EmailMessage()
    msg["Subject"] = f"[CLS Report] Laporan {jenis} #{target_id}"
    msg["From"] = smtp_user
    msg["To"] = receiver_email

    body = (
        f"Ada laporan konten baru di Forum Publik CLS:\n\n"
        f"- Jenis Konten  : {jenis} (ID: {target_id})\n"
        f"- Pelapor       : {reporter_email}\n"
        f"- Alasan        : {reason}\n"
        f"- Cuplikan Isi  : {content_preview[:200]}\n"
        f"- Tautan Thread : {thread_url}\n"
    )
    msg.set_content(body)

    for email in receiver_email:
        try:
            with smtplib.SMTP(smtp_host, smtp_port) as server:
                server.starttls()
                server.login(smtp_user, smtp_password)
                server.send_message(msg)
            print(f"[REPORT EMAIL] Berhasil dikirim ke {email}")
        except Exception as e:
            print(f"[ERROR] Gagal mengirim email report ke {email}: {e}") 