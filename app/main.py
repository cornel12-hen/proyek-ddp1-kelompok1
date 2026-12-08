import os
from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse
from starlette.middleware.sessions import SessionMiddleware
from app.database import create_all_tables

# Railway selalu menyet variabel ini, jadi dipakai untuk mendeteksi produksi.
IS_PRODUCTION = bool(os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_ENVIRONMENT_NAME"))

_DEV_SECRET_KEY = "dev-only-secret-key-jangan-dipakai-di-produksi"
SECRET_KEY = os.getenv("SECRET_KEY", "")

if not SECRET_KEY:
    if IS_PRODUCTION:
        # Cookie sesi ditandatangani dengan SECRET_KEY. Jika memakai nilai
        # default yang ada di repo, siapa pun bisa memalsukan cookie dan
        # login sebagai user mana pun. Lebih aman gagal start daripada itu.
        raise RuntimeError(
            "SECRET_KEY belum diset. Tambahkan variabel SECRET_KEY (string acak panjang) "
            "di Railway sebelum deploy."
        )
    SECRET_KEY = _DEV_SECRET_KEY

app = FastAPI(
    title="Collaborative Learning Space",
    description="Platform belajar kolaboratif untuk mahasiswa DDP1",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    https_only=IS_PRODUCTION,  # cookie sesi hanya dikirim lewat HTTPS di produksi
    same_site="lax",
)

os.makedirs("app/static", exist_ok=True)
app.mount("/static", StaticFiles(directory="app/static"), name="static")

from app.routers import auth, public_qna, spaces
app.include_router(auth.router)
app.include_router(public_qna.router)
app.include_router(spaces.router)


@app.on_event("startup")
def on_startup():
    from app.services.file_storage import BUCKET, storage_enabled

    create_all_tables()
    db_url = os.getenv("DATABASE_URL", "sqlite (lokal)")
    supabase_url = os.getenv("SUPABASE_URL", "")
    print("[OK] Database siap.")
    print(f"     Mode    : {'PostgreSQL/Supabase' if 'postgresql' in db_url else 'SQLite lokal'}")
    print(f"     Auth    : {'Google OAuth (Supabase)' if supabase_url else 'Username+Password (lokal)'}")
    print(f"     Storage : {f'Supabase Storage (bucket {BUCKET})' if storage_enabled() else 'Disk lokal (app/uploads)'}")
    if IS_PRODUCTION and not storage_enabled():
        print("[PERINGATAN] SUPABASE_SERVICE_ROLE_KEY belum diset: file materi disimpan di disk "
              "container dan akan HILANG saat redeploy.", flush=True)
    print("[OK] CLS berjalan di http://127.0.0.1:8000")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/qna")
