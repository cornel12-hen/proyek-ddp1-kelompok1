"""
search_engine.py — Pencarian relevansi menggunakan BM25.

BM25 (Best Match 25) adalah algoritma ranking dokumen yang mempertimbangkan:
- Frekuensi kata dalam dokumen (term frequency)
- Kelangkaan kata di seluruh korpus (inverse document frequency)
- Panjang dokumen (normalisasi)
"""
import re
from typing import List, Tuple
from rank_bm25 import BM25Okapi


def tokenize(text: str) -> List[str]:
    """
    Ubah teks menjadi daftar kata (token).
    Huruf kecil semua, tanda baca dihapus.
    Contoh: "Apa itu rekursi?" -> ["apa", "itu", "rekursi"]
    """
    text = text.lower()
    text = re.sub(r'[^\w\s]', ' ', text)
    return text.split()


def search_questions(query: str, questions: List[dict]) -> List[Tuple[dict, float]]:
    """
    Cari pertanyaan yang paling relevan dengan query menggunakan BM25.

    Parameters
    ----------
    query     : kata kunci pencarian dari user
    questions : list dict pertanyaan, setiap dict punya key: title, body, topic_tag

    Returns
    -------
    List of (question_dict, score) diurutkan dari skor tertinggi.
    Jika query kosong atau tidak ada pertanyaan, kembalikan semua dengan skor 0.
    """
    if not questions or not query.strip():
        return [(q, 0.0) for q in questions]

    query_tokens = tokenize(query)
    if not query_tokens:
        return [(q, 0.0) for q in questions]

    corpus = []
    for q in questions:
        combined = f"{q.get('title', '')} {q.get('body', '')} {q.get('topic_tag', '')}"
        corpus.append(tokenize(combined))

    bm25 = BM25Okapi(corpus)
    scores = bm25.get_scores(query_tokens)

    query_set = set(query_tokens)
    matching_indices = [
        idx for idx, doc_tokens in enumerate(corpus)
        if query_set.intersection(doc_tokens)
    ]

    # Pada korpus kecil atau kata yang muncul di >= 50% dokumen, BM25Okapi
    # dapat menghasilkan skor <= 0 meskipun kata kunci ada di dokumen.
    # Geser skor dokumen yang cocok agar selalu > 0 sambil menjaga urutan BM25.
    shift = 0.0
    if matching_indices:
        min_matching = min(float(scores[idx]) for idx in matching_indices)
        if min_matching <= 0:
            shift = -min_matching + 0.01

    matching_set = set(matching_indices)
    scored = []
    for idx, q in enumerate(questions):
        if idx in matching_set:
            scored.append((q, float(scores[idx]) + shift))
        else:
            scored.append((q, 0.0))

    scored.sort(key=lambda x: x[1], reverse=True)
    return scored
