import os
from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "sqlite:///./collaborative_learning.db"
)

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    # Supabase/pooler bisa menutup koneksi yang lama menganggur. Tanpa
    # pool_pre_ping, request pertama setelah idle memakai koneksi yang sudah
    # mati dan gagal dengan 500 ("server closed the connection unexpectedly").
    engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,   # cek koneksi sebelum dipakai, ganti jika mati
        pool_recycle=300,     # buang koneksi yang berumur > 5 menit
    )
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def create_all_tables():
    import app.models
    Base.metadata.create_all(bind=engine)
