import os
from supabase import create_client, Client

SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_ANON_KEY = os.getenv("SUPABASE_ANON_KEY", "")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")

# Client untuk Google OAuth. None jika env belum diset (dev lokal tanpa Supabase).
supabase: Client | None = None

if SUPABASE_URL and SUPABASE_ANON_KEY:
    supabase = create_client(SUPABASE_URL, SUPABASE_ANON_KEY)

# Client khusus server untuk Supabase Storage (upload & signed URL materi).
# Memakai service role key supaya tidak bergantung pada policy bucket, dan
# sengaja dipisah dari client OAuth karena client OAuth menyimpan sesi user
# terakhir yang login. Service role key TIDAK BOLEH dikirim ke browser.
supabase_admin: Client | None = None

if SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY:
    supabase_admin = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)
