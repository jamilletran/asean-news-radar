"""
Phase 2B: ASEAN Cross-Border News Radar — Vector Embeddings & ChromaDB Search
=============================================================================
Converts English-translated articles into 384-dimensional normalized vector
embeddings using `sentence-transformers` (all-MiniLM-L6-v2) and stores them
in a persistent ChromaDB vector database (`data/chroma`).

Key JournalismAI Class Principles Applied (Week 8):
- SentenceTransformer("all-MiniLM-L6-v2") -> 384-dimensional semantic vectors.
- NumPy 2D arrays & vector normalization (`normalize_embeddings=True`).
- ChromaDB `get_or_create_collection` to prevent cache/duplicate errors on rerun.
- Cosine similarity search across countries (VN, MY, ID) to surface cross-border
  connections even when headlines use different wording.
- Prior BT coverage check against `country == 'SG'` (The Business Times feed).
"""

import argparse
import sqlite3
from pathlib import Path
from typing import Dict, List, Tuple

import chromadb
import numpy as np
import pandas as pd
from sentence_transformers import SentenceTransformer

from collect import DATA_DIR, DB_PATH, init_db

CHROMA_DIR = DATA_DIR / "chroma"
COLLECTION_NAME = "asean_news_articles"
EMBEDDING_MODEL_NAME = "all-MiniLM-L6-v2"

_MODEL_CACHE: Dict[str, SentenceTransformer] = {}


def get_embedding_model(model_name: str = EMBEDDING_MODEL_NAME) -> SentenceTransformer:
    """Load and cache the SentenceTransformer model (384 dimensions)."""
    if model_name not in _MODEL_CACHE:
        print(f"[*] Loading embedding model `{model_name}` (384 dimensions)...")
        _MODEL_CACHE[model_name] = SentenceTransformer(model_name)
    return _MODEL_CACHE[model_name]


def get_chroma_collection(chroma_dir: Path = CHROMA_DIR) -> chromadb.Collection:
    """
    Open persistent ChromaDB client and use get_or_create_collection with cosine space
    (JournalismAI Week 8 best practice to prevent cache errors when rerunning code).
    """
    chroma_dir.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(chroma_dir))
    return client.get_or_create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )


def build_document_text(title_en: str, summary_en: str) -> str:
    """Combine English headline and summary into a clean text string for embedding."""
    title_clean = (title_en or "").strip()
    summary_clean = (summary_en or "").strip()
    if summary_clean and summary_clean.lower() != title_clean.lower():
        return f"{title_clean}. {summary_clean}"
    return title_clean


def embed_translated_articles(db_path: Path = DB_PATH) -> int:
    """
    Encode all translated articles into normalized 384-d vectors and upsert into ChromaDB.
    """
    conn = init_db(db_path)
    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        """
        SELECT id, feed_id, source_name, country, language,
               title, title_en, summary_en, link, pub_date, keyword_topics
        FROM articles
        WHERE title_en IS NOT NULL AND title_en != ''
          AND (embedded IS NULL OR embedded = 0)
        ORDER BY collected_at DESC
        """
    ).fetchall()

    if not rows:
        collection = get_chroma_collection()
        print(f"[✓] All translated articles are already embedded (ChromaDB count: {collection.count()}).")
        conn.close()
        return 0

    model = get_embedding_model()
    collection = get_chroma_collection()

    ids: List[str] = []
    documents: List[str] = []
    metadatas: List[dict] = []

    for row in rows:
        doc_text = build_document_text(row["title_en"], row["summary_en"] or "")
        if not doc_text:
            continue
        ids.append(row["id"])
        documents.append(doc_text)
        metadatas.append(
            {
                "country": row["country"],
                "language": row["language"],
                "source_name": row["source_name"],
                "title_en": (row["title_en"] or "")[:300],
                "title_orig": (row["title"] or "")[:300],
                "link": row["link"],
                "pub_date": row["pub_date"] or "",
                "keyword_topics": row["keyword_topics"] or "[]",
            }
        )

    print(f"[*] Generating normalized 384-d embeddings for {len(documents)} articles...")
    embeddings_np: np.ndarray = model.encode(
        documents,
        batch_size=32,
        show_progress_bar=False,
        normalize_embeddings=True,
    )
    embeddings_list = embeddings_np.tolist()

    # Upsert into ChromaDB in safe batches
    batch_size = 100
    for i in range(0, len(ids), batch_size):
        collection.upsert(
            ids=ids[i : i + batch_size],
            documents=documents[i : i + batch_size],
            metadatas=metadatas[i : i + batch_size],
            embeddings=embeddings_list[i : i + batch_size],
        )

    # Mark as embedded in SQLite
    conn.executemany(
        "UPDATE articles SET embedded = 1 WHERE id = ?",
        [(art_id,) for art_id in ids],
    )
    conn.commit()
    conn.close()

    print(
        f"[✓] Embedded {len(ids)} articles into ChromaDB (`{COLLECTION_NAME}`). "
        f"Total vectors stored: {collection.count()}"
    )
    return len(ids)


def semantic_search(query: str, top_k: int = 8, country_filter: str = "") -> List[dict]:
    """
    Four-Step Embedding Search (Week 8):
    1. Articles already chunked & embedded in ChromaDB.
    2. Encode search query into a normalized 384-d vector using the same model.
    3. Query ChromaDB nearest neighbours by cosine similarity.
    4. Return ranked matches with cosine similarity score (1 - cosine_distance).
    """
    model = get_embedding_model()
    collection = get_chroma_collection()

    query_vec = model.encode([query], normalize_embeddings=True).tolist()
    where_clause = {"country": country_filter.upper()} if country_filter else None

    res = collection.query(
        query_embeddings=query_vec,
        n_results=top_k,
        where=where_clause,
        include=["documents", "metadatas", "distances"],
    )

    matches = []
    if not res["ids"] or not res["ids"][0]:
        return matches

    for art_id, doc, meta, dist in zip(
        res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0]
    ):
        # In cosine space on normalized vectors, cosine_similarity = 1.0 - cosine_distance
        cosine_sim = round(1.0 - float(dist), 4)
        matches.append(
            {
                "id": art_id,
                "similarity": cosine_sim,
                "country": meta.get("country"),
                "source": meta.get("source_name"),
                "title_en": meta.get("title_en"),
                "link": meta.get("link"),
            }
        )
    return matches


def find_cross_border_similar_pairs(
    min_similarity: float = 0.52, top_n: int = 12
) -> List[Dict[str, object]]:
    """
    Compare normalized embeddings across different ASEAN countries (VN, MY, ID)
    using matrix multiplication (cosine similarity) to discover stories covering
    related developments across borders, and check closest Business Times (SG) match.
    """
    collection = get_chroma_collection()
    stored = collection.get(include=["embeddings", "metadatas", "documents"])

    ids = stored["ids"]
    if not ids:
        return []

    embeddings = np.array(stored["embeddings"], dtype=np.float32)
    metadatas = stored["metadatas"]

    # Separate active ASEAN news feeds (including ST Asia) and Business Times benchmark (sg-businesstimes-coverage)
    asean_idx = [
        i
        for i, m in enumerate(metadatas)
        if m.get("country") in ("VN", "MY", "ID", "PH", "TH", "SG")
        and m.get("source_name") != "The Business Times (Prior Coverage Check)"
    ]
    sg_idx = [
        i
        for i, m in enumerate(metadatas)
        if m.get("source_name") == "The Business Times (Prior Coverage Check)"
    ]

    if len(asean_idx) < 2:
        return []

    asean_emb = embeddings[asean_idx]
    # Cosine similarity matrix via dot product of normalized vectors (Week 8 NumPy matrix math)
    sim_matrix = np.matmul(asean_emb, asean_emb.T)

    sg_emb = embeddings[sg_idx] if sg_idx else None

    pairs: List[Tuple[float, int, int]] = []
    n_asean = len(asean_idx)
    for a in range(n_asean):
        country_a = metadatas[asean_idx[a]].get("country")
        for b in range(a + 1, n_asean):
            country_b = metadatas[asean_idx[b]].get("country")
            # Only pair stories from DIFFERENT countries
            if country_a == country_b:
                continue
            sim_score = float(sim_matrix[a, b])
            if sim_score >= min_similarity:
                pairs.append((sim_score, asean_idx[a], asean_idx[b]))

    pairs.sort(key=lambda x: x[0], reverse=True)

    results = []
    seen_headlines = set()
    for sim_score, idx_a, idx_b in pairs:
        meta_a = metadatas[idx_a]
        meta_b = metadatas[idx_b]
        dedup_key = (meta_a.get("title_en", "")[:50], meta_b.get("title_en", "")[:50])
        if dedup_key in seen_headlines:
            continue
        seen_headlines.add(dedup_key)

        # Check closest Business Times (SG) article using average of the two embeddings
        bt_match_title = "None found in recent BT feed"
        bt_match_sim = 0.0
        if sg_emb is not None and len(sg_idx) > 0:
            midpoint = (embeddings[idx_a] + embeddings[idx_b]) / 2.0
            midpoint = midpoint / (np.linalg.norm(midpoint) + 1e-9)
            sg_sims = np.matmul(sg_emb, midpoint)
            best_sg_pos = int(np.argmax(sg_sims))
            bt_match_sim = float(sg_sims[best_sg_pos])
            if bt_match_sim >= 0.40:
                bt_meta = metadatas[sg_idx[best_sg_pos]]
                bt_match_title = f"{bt_meta.get('title_en', '')[:65]} (sim={bt_match_sim:.2f})"

        results.append(
            {
                "cosine_similarity": round(sim_score, 3),
                "market_1": f"{meta_a.get('country')} ({meta_a.get('source_name')})",
                "headline_1_en": meta_a.get("title_en", "")[:70],
                "market_2": f"{meta_b.get('country')} ({meta_b.get('source_name')})",
                "headline_2_en": meta_b.get("title_en", "")[:70],
                "closest_bt_coverage": bt_match_title,
            }
        )
        if len(results) >= top_n:
            break

    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ASEAN Cross-Border News Radar — Phase 2B Embeddings & ChromaDB")
    parser.add_argument("--query", type=str, help="Run semantic search across embedded ASEAN articles")
    parser.add_argument("--country", type=str, default="", help="Optional country filter for --query (VN, MY, ID, SG)")
    parser.add_argument("--cross-border", action="store_true", help="Find semantically similar article pairs across different countries")
    parser.add_argument("--min-sim", type=float, default=0.50, help="Minimum cosine similarity for --cross-border (default: 0.50)")
    args = parser.parse_args()

    if args.query:
        matches = semantic_search(args.query, top_k=8, country_filter=args.country)
        print(f"\n=== Semantic Search Results for: '{args.query}' ===")
        if not matches:
            print("No matches found. Run `python translate.py` and `python embed.py` first.")
        else:
            df = pd.DataFrame(matches)[["similarity", "country", "source", "title_en"]]
            print(df.to_string(index=False))
    elif args.cross_border:
        pairs = find_cross_border_similar_pairs(min_similarity=args.min_sim, top_n=10)
        print(f"\n=== Top Cross-Border Story Pairs Across VN / MY / ID (min cosine sim >= {args.min_sim}) ===")
        if not pairs:
            print("No cross-border pairs above threshold yet. Try translating more articles or lowering --min-sim.")
        else:
            for i, p in enumerate(pairs, 1):
                print(
                    f"\n[{i}] Cosine Similarity: {p['cosine_similarity']:.3f}\n"
                    f"    • {p['market_1']}: {p['headline_1_en']}\n"
                    f"    • {p['market_2']}: {p['headline_2_en']}\n"
                    f"    • BT Coverage Check: {p['closest_bt_coverage']}"
                )
    else:
        embed_translated_articles()
        pairs = find_cross_border_similar_pairs(min_similarity=0.50, top_n=8)
        if pairs:
            print("\n=== Top Cross-Border Story Pairs Discovered via Vector Embeddings ===")
            for i, p in enumerate(pairs, 1):
                print(
                    f"\n[{i}] Cosine Similarity: {p['cosine_similarity']:.3f}\n"
                    f"    • {p['market_1']}: {p['headline_1_en']}\n"
                    f"    • {p['market_2']}: {p['headline_2_en']}\n"
                    f"    • BT Coverage Check: {p['closest_bt_coverage']}"
                )
