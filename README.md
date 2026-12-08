# Collaborative Learning Space (CLS)

Platform belajar kolaboratif untuk mahasiswa Fasilkom UI, dibuat sebagai proyek akhir mata kuliah Dasar-dasar Pemrograman 1 (DDP1).

---

## Daftar Isi

1. [Tentang Proyek](#tentang-proyek)
2. [Fitur Utama](#fitur-utama)
3. [Arsitektur Singkat](#arsitektur-singkat)
4. [Instalasi & Menjalankan Secara Lokal](#instalasi--menjalankan-secara-lokal)
5. [Variabel Environment](#variabel-environment)
6. [Seed Data (Opsional)](#seed-data-opsional)
7. [Struktur Folder](#struktur-folder)
8. [Pembagian Tugas](#pembagian-tugas)

---

## Tentang Proyek

### Masalah

Di perkuliahan, dua masalah belajar ini sangat umum — dan hampir tidak pernah benar-benar diselesaikan:

**Mahasiswa enggan bertanya.** Banyak yang diam meski bingung karena takut dianggap tidak kompeten, atau malu terlihat tidak paham di depan teman seangkatan. Menfess dan grup chat memang ada, tapi menfess prosesnya lambat (harus mengirim ke akun pengelola, lalu menunggu diposting dan dijawab), tidak interaktif, dan tidak bisa dicari. Grup chat bercampur dengan obrolan sehari-hari. Pertanyaan tenggelam, dan orang lain yang punya pertanyaan sama harus bertanya ulang dari nol.

**Belajar kelompok tidak terorganisir.** Koordinasi biasanya lewat grup WhatsApp. Materi, file, pengumuman, dan diskusi bercampur jadi satu. Kalau mau mencari file yang dikirim tiga hari lalu, harus scroll panjang. Tidak ada tempat latihan soal yang hasilnya langsung terlihat.

### Solusi

CLS menjawab kedua masalah itu dengan dua fitur utama:

**Forum Q&A Publik** — ruang bertanya terbuka untuk semua mahasiswa. Siapa pun boleh bertanya secara anonim. Nama diganti alias seperti "Anonim Rubah #042" sehingga penanya tidak bisa dikenali. Semua pertanyaan tersimpan permanen, bisa dicari, dan bisa ditemukan siapa pun yang punya pertanyaan serupa.

**Spaces** — ruang kelompok belajar tertutup, dimasuki lewat kode undangan. Setiap Space punya tiga bagian: Resource (materi dan file), Discussion (thread diskusi), dan Checkpoint (quiz dengan penilaian otomatis).

### Stack

| Komponen | Teknologi |
|---|---|
| Backend | Python 3, FastAPI |
| Template / UI | Jinja2, HTMX, Tailwind CSS |
| Database | SQLAlchemy ORM → PostgreSQL (Supabase) / SQLite (lokal) |
| Autentikasi | Supabase Auth (Google OAuth) + fallback username-password |
| Penyimpanan file | Supabase Storage (produksi) / disk lokal (dev) |
| Deploy | Railway |

---

## Fitur Utama

- Login dengan akun Google (atau username-password untuk dev lokal)
- Forum publik dengan pencarian relevansi (BM25), filter tag, dan upvote
- Posting anonim — nama diganti alias konsisten yang tidak bisa ditelusuri ke identitas asli
- Spaces dengan tiga tab: Resource, Discussion, Checkpoint
- Tiga mode anonimitas per Space: semua nama asli, semua anonim, atau bebas pilih per postingan
- Quiz native dengan penilaian otomatis, atau tautan ke platform eksternal (Google Form, Quizizz)
- Upload file materi (PDF, DOCX, PPTX, dll.) dengan batas akses per keanggotaan Space
- Laporan konten dengan notifikasi email ke moderator

---

## Arsitektur Singkat

```
Browser (HTML + HTMX)
        │
   FastAPI (Railway)
        ├── auth.py        → login, register, logout
        ├── public_qna.py  → forum publik
        └── spaces.py      → ruang kelompok
                │
           Services
           ├── search_engine.py    → pencarian BM25
           ├── identity_service.py → alias anonim
           └── file_storage.py     → upload & akses file
                │
         SQLAlchemy ORM
                │
         PostgreSQL (Supabase) + Supabase Storage
```

Aplikasi memakai server-side rendering: setiap halaman di-render penuh di server oleh Jinja2. HTMX hanya dipakai untuk pembaruan parsial tanpa reload penuh, yaitu di tombol upvote dan modal laporan.

---

## Instalasi & Menjalankan Secara Lokal

### Prasyarat

- Python 3.10 atau lebih baru
- pip

### Langkah-langkah

**1. Clone repository dan masuk ke foldernya**

```bash
git clone <url-repo>
cd proyek_ddp1_kelompok1
```

**2. Buat virtual environment dan aktifkan**

```bash
python -m venv .venv

# Windows
.venv\Scripts\activate

# macOS / Linux
source .venv/bin/activate
```

**3. Install semua dependensi**

```bash
pip install -r requirements.txt
```

**4. Siapkan file environment**

Salin contoh di bawah ke file `.env` di root project. Untuk dev lokal, hanya `SECRET_KEY` yang wajib diisi.

```
SECRET_KEY=ganti-dengan-string-acak-panjang
```

Generate `SECRET_KEY` yang aman:
```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

**5. (Opsional) Isi database dengan data contoh**

```bash
python seed.py
```

Ini membuat beberapa user, Space, pertanyaan publik, dan thread diskusi supaya aplikasi tidak terlihat kosong saat pertama dibuka. Password semua akun: `password123`. Kode undangan Space contoh: `DDP1A1`.

**6. Jalankan server**

```bash
uvicorn app.main:app --reload
```

Buka `http://127.0.0.1:8000` di browser.

> **Mode dev lokal:** tanpa variabel Supabase, aplikasi otomatis memakai SQLite sebagai database, login username-password sebagai pengganti Google OAuth, dan folder `app/uploads/` sebagai pengganti Supabase Storage.

---

## Variabel Environment

| Variabel | Wajib? | Keterangan |
|---|---|---|
| `SECRET_KEY` | **Wajib di produksi** | String acak untuk menandatangani cookie sesi. Aplikasi menolak start di Railway jika belum diset. |
| `DATABASE_URL` | Produksi | URL PostgreSQL Supabase. Tanpa ini, dipakai SQLite lokal. |
| `SUPABASE_URL`, `SUPABASE_ANON_KEY` | Untuk login Google | Tanpa ini, login memakai username + password. |
| `SUPABASE_SERVICE_ROLE_KEY` | **Wajib di produksi** | Untuk upload file ke Supabase Storage. Tanpa ini, file disimpan di disk container dan hilang setiap redeploy Railway. Jangan taruh key ini di kode atau front-end. |
| `SUPABASE_STORAGE_BUCKET` | Opsional | Nama bucket untuk file materi. Default: `uploaded_files`. |
| `MAX_UPLOAD_MB` | Opsional | Batas ukuran file. Default: `20`. |
| `ALLOWED_EMAIL_DOMAIN` | Opsional | Contoh: `ui.ac.id`. Hanya email dengan domain ini (dan subdomainnya) yang bisa login. |
| `OAUTH_REDIRECT_URL` | Opsional | URL callback OAuth jika berbeda dari `<domain>/auth/callback`. |

---

## Seed Data (Opsional)

Script `seed.py` mengisi database dengan:
- 5 akun pengguna
- 1 Space dengan materi, thread diskusi, dan anggota
- 5 pertanyaan publik beserta jawabannya

Jalankan `python seed.py`. Script tidak akan menimpa data yang sudah ada (dicek sebelum jalan).

---

## Struktur Folder

```
app/
├── main.py              # Titik masuk aplikasi
├── models.py            # Definisi tabel database (SQLAlchemy ORM)
├── database.py          # Koneksi database dan session
├── urls.py              # ID publik 6 karakter dan URL builder
├── templating.py        # Setup Jinja2
├── routers/
│   ├── auth.py          # Login, register, logout, profil
│   ├── public_qna.py    # Forum publik
│   └── spaces.py        # Ruang kelompok
├── services/
│   ├── search_engine.py    # Pencarian BM25
│   ├── identity_service.py # Alias anonim & resolusi nama
│   ├── file_storage.py     # Upload dan akses file materi
│   └── supabase_client.py  # Inisialisasi Supabase SDK
└── templates/           # Template HTML (Jinja2)
seed.py                  # Script pengisi data contoh
requirements.txt         # Daftar dependensi Python
Procfile                 # Konfigurasi deploy Railway
```

---

## Pembagian Tugas

| Anggota | Kontribusi Utama |
|---|---|
| Cornelius Henry | Backend forum Q&A, search engine BM25, identity service, URL encoding |
| Hania Aisyatu | Template HTML forum Q&A, halaman profil dan aktivitas, desain UI |
| Alfarreza Adiatna | Backend Spaces (resource, discussion, quiz), file storage service |
| Rahil Ramadhan | Autentikasi (Google OAuth, Supabase), middleware, deploy Railway |
