Proyek DDP1 D

Install semua requirements

```bash
pip install -r requirements.txt
```

## Variabel environment

| Variabel | Wajib? | Keterangan |
| --- | --- | --- |
| `SECRET_KEY` | Wajib di produksi | String acak panjang untuk menandatangani cookie sesi. Aplikasi menolak start di Railway jika belum diset. Buat dengan `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `DATABASE_URL` | Produksi | URL PostgreSQL Supabase. Tanpa ini dipakai SQLite lokal. |
| `SUPABASE_URL`, `SUPABASE_ANON_KEY` | Untuk login Google | Tanpa ini login memakai username + password. |
| `SUPABASE_SERVICE_ROLE_KEY` | Wajib di produksi | Untuk upload file materi ke Supabase Storage. Tanpa ini file disimpan di disk dan hilang setiap redeploy Railway. Jangan pernah taruh key ini di kode/front-end. |
| `SUPABASE_STORAGE_BUCKET` | Opsional | Nama bucket materi, default `uploaded_files`. |
| `MAX_UPLOAD_MB` | Opsional | Batas ukuran file materi, default 20. |
| `ALLOWED_EMAIL_DOMAIN` | Opsional | Misal `ui.ac.id`: hanya email `@ui.ac.id` (dan subdomainnya) yang boleh login. |
| `OAUTH_REDIRECT_URL` | Opsional | URL callback OAuth jika berbeda dari `<domain>/auth/callback`. |

## Format URL

Halaman memakai ID publik 6 karakter + slug judul, misalnya
`/qna/k3x9ab/cara_menghitung_limit/` atau `/spaces/0p2m7c/kelompok_belajar_ddp/`.
ID publik dihitung dari ID database (lihat `app/urls.py`), jadi tidak perlu kolom baru.
URL lama seperti `/qna/8` atau `/spaces/3` otomatis diarahkan ke URL baru.
