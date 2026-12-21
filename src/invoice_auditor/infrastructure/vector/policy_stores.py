"""PolicyVectorStorePort adapters: Local FAISS/NumPy store and production pgvector HNSW store."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import numpy as np
import pymupdf
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from pydantic import SecretStr

from invoice_auditor.infrastructure.pdf.pymupdf_parser import compute_file_sha256

logger = logging.getLogger(__name__)

_faiss: Any = None
try:
    import faiss as _faiss_mod  # type: ignore

    _faiss = _faiss_mod
    _FAISS_AVAILABLE = True
except Exception as exc:  # pragma: no cover
    _faiss = None
    _FAISS_AVAILABLE = False
    logger.warning(
        "FAISS native module unavailable (%s); using NumPy exact FlatIP cosine index fallback.",
        exc,
    )


@dataclass
class PolicyChunk:
    rule_id: str
    title: str
    text: str
    page: int


class _NumpyFlatIPIndex:
    def __init__(self, vectors: np.ndarray) -> None:
        self.vectors = vectors.astype(np.float32, copy=False)

    def search(self, queries: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
        scores_mat = queries.astype(np.float32, copy=False) @ self.vectors.T
        _, n_docs = scores_mat.shape
        top_k = min(k, n_docs)
        top_indices = np.argsort(-scores_mat, axis=1)[:, :top_k]
        top_scores = np.take_along_axis(scores_mat, top_indices, axis=1)
        return top_scores.astype(np.float32), top_indices.astype(np.int64)


def _l2_normalize(arr: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms = np.where(norms == 0, 1.0, norms)
    return cast(np.ndarray, (arr / norms).astype(np.float32))


class LocalHashEmbeddings:
    """Deterministic L2-normalized local embeddings for offline demo & unit tests."""

    def __init__(self, dim: int = 768) -> None:
        self.dim = dim

    def _embed_one(self, text: str) -> list[float]:
        vec = np.zeros(self.dim, dtype=np.float32)
        cleaned = re.sub(r"[^a-z0-9\s\-]", " ", text.lower())
        tokens = cleaned.split()
        features: list[str] = list(tokens)
        features.extend(f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1))
        for tok in tokens:
            if len(tok) >= 3:
                features.extend(tok[j : j + 3] for j in range(len(tok) - 2))
        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign
        norm = float(np.linalg.norm(vec))
        if norm > 0:
            vec /= norm
        return [float(x) for x in vec.tolist()]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed_one(text)


def extract_policy_chunks(policy_pdf_path: Path) -> list[PolicyChunk]:
    """Parse Company Policy PDF into rule-level chunks across page boundaries."""
    if not policy_pdf_path.exists():
        raise FileNotFoundError(f"Policy PDF not found at {policy_pdf_path}")

    full_parts: list[str] = []
    page_offsets: list[tuple[int, int]] = []
    cursor = 0
    with pymupdf.open(str(policy_pdf_path)) as doc:
        for i, page in enumerate(doc):
            txt = page.get_text("text")
            page_offsets.append((cursor, i + 1))
            full_parts.append(txt)
            cursor += len(txt) + 1

    full_text = "\n".join(full_parts)

    def _page_for_offset(pos: int) -> int:
        page_num = 1
        for start, pnum in page_offsets:
            if start <= pos:
                page_num = pnum
            else:
                break
        return page_num

    chunks: list[PolicyChunk] = []
    pattern = re.compile(
        r"(POL-\d{3})\s*:\s*([^\n]+)\n(.*?)(?=(?:POL-\d{3}\s*:)|\Z)",
        re.DOTALL,
    )
    matches = list(pattern.finditer(full_text))
    if matches:
        for m in matches:
            rule_id = m.group(1).strip()
            title = m.group(2).strip()
            body = " ".join(m.group(3).split())
            chunks.append(
                PolicyChunk(
                    rule_id=rule_id,
                    title=title,
                    text=f"{rule_id}: {title}. {body}",
                    page=_page_for_offset(m.start()),
                )
            )
    else:
        paras = [p.strip() for p in full_text.split("\n\n") if len(p.strip()) > 30]
        for idx, para in enumerate(paras, 1):
            pos = full_text.find(para)
            chunks.append(
                PolicyChunk(
                    rule_id=f"SEC-{idx}",
                    title=f"Policy Section {idx}",
                    text=" ".join(para.split()),
                    page=_page_for_offset(max(0, pos)),
                )
            )
    return chunks


class LocalPolicyVectorStore:
    """FAISS + NumPy fallback local PolicyVectorStorePort with SHA-256 rebuild."""

    def __init__(
        self,
        policy_pdf_path: Path,
        index_dir: Path,
        api_key: str = "",
        embedding_model: str = "gemini-embedding-001",
        embedding_dim: int = 768,
        use_live_embeddings: bool = False,
    ) -> None:
        self.policy_pdf_path = policy_pdf_path
        self.index_dir = index_dir
        self.embedding_dim = embedding_dim
        self.use_live_embeddings = bool(use_live_embeddings and api_key)
        self.embed_backend = (
            f"gemini:{embedding_model}" if self.use_live_embeddings else "local_hash"
        )
        self.index_engine = "faiss" if _FAISS_AVAILABLE else "numpy_flat_ip"

        if self.use_live_embeddings:
            self.embedder: Any = GoogleGenerativeAIEmbeddings(
                model=embedding_model,
                api_key=SecretStr(api_key),
                output_dimensionality=embedding_dim,
            )
        else:
            self.embedder = LocalHashEmbeddings(dim=embedding_dim)

        self.index: Any = None
        self.chunks: list[PolicyChunk] = []

    def ensure_loaded(self) -> None:
        self.index_dir.mkdir(parents=True, exist_ok=True)
        faiss_file = self.index_dir / "policy.faiss"
        npy_file = self.index_dir / "policy_vectors.npy"
        chunks_file = self.index_dir / "chunks.json"
        manifest_file = self.index_dir / "manifest.json"
        pdf_hash = compute_file_sha256(self.policy_pdf_path)

        if chunks_file.exists() and manifest_file.exists():
            try:
                manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
                cache_matches = (
                    manifest.get("pdf_sha256") == pdf_hash
                    and manifest.get("embed_backend") == self.embed_backend
                    and manifest.get("dim") == self.embedding_dim
                    and manifest.get("index_engine") == self.index_engine
                    and manifest.get("parser_version") == 2
                )
                if cache_matches:
                    if _FAISS_AVAILABLE and faiss_file.exists():
                        self.index = _faiss.read_index(str(faiss_file))
                        self.chunks = [PolicyChunk(**c) for c in json.loads(chunks_file.read_text(encoding="utf-8"))]
                        return
                    if not _FAISS_AVAILABLE and npy_file.exists():
                        self.index = _NumpyFlatIPIndex(np.load(str(npy_file)))
                        self.chunks = [PolicyChunk(**c) for c in json.loads(chunks_file.read_text(encoding="utf-8"))]
                        return
            except Exception:
                pass

        self.chunks = extract_policy_chunks(self.policy_pdf_path)
        if not self.chunks:
            raise ValueError(f"No policy chunks extracted from {self.policy_pdf_path}")

        vectors = _l2_normalize(
            np.array(self.embedder.embed_documents([c.text for c in self.chunks]), dtype=np.float32)
        )
        dim = vectors.shape[1]

        if _FAISS_AVAILABLE:
            index = _faiss.IndexFlatIP(dim)
            index.add(vectors)
            _faiss.write_index(index, str(faiss_file))
            self.index = index
        else:
            np.save(str(npy_file), vectors)
            self.index = _NumpyFlatIPIndex(vectors)

        chunks_file.write_text(json.dumps([c.__dict__ for c in self.chunks], indent=2), encoding="utf-8")
        manifest_file.write_text(
            json.dumps(
                {
                    "pdf_sha256": pdf_hash,
                    "embed_backend": self.embed_backend,
                    "index_engine": self.index_engine,
                    "dim": dim,
                    "chunk_count": len(self.chunks),
                    "parser_version": 2,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    def search(
        self, query: str, k: int = 5, tenant_id: str | None = None
    ) -> list[dict[str, Any]]:
        if self.index is None:
            self.ensure_loaded()
        assert self.index is not None

        q_vec = _l2_normalize(np.array([self.embedder.embed_query(query)], dtype=np.float32))
        top_k = min(k, len(self.chunks))
        scores, indices = self.index.search(q_vec, top_k)

        results: list[dict[str, Any]] = []
        for score, idx in zip(scores[0], indices[0], strict=True):
            if idx < 0 or idx >= len(self.chunks):
                continue
            chunk = self.chunks[idx]
            results.append(
                {
                    "rule_id": chunk.rule_id,
                    "title": chunk.title,
                    "text": chunk.text,
                    "page": chunk.page,
                    "score": round(float(score), 4),
                }
            )
        return results


class PgVectorPolicyStore:
    """Production pgvector HNSW PolicyVectorStorePort scoped by tenant_id."""

    def __init__(
        self,
        database_url: str,
        default_tenant_id: str,
        policy_pdf_path: Path,
        api_key: str = "",
        embedding_model: str = "gemini-embedding-001",
        embedding_dim: int = 768,
        use_live_embeddings: bool = False,
    ) -> None:
        self.database_url = database_url
        self.default_tenant_id = default_tenant_id
        self.policy_pdf_path = policy_pdf_path
        self.embedding_dim = embedding_dim
        self.use_live_embeddings = bool(use_live_embeddings and api_key)
        self.embed_backend = (
            f"gemini:{embedding_model}" if self.use_live_embeddings else "local_hash"
        )
        self.index_engine = "pgvector_hnsw"
        self.chunks: list[PolicyChunk] = []

        if self.use_live_embeddings:
            self.embedder: Any = GoogleGenerativeAIEmbeddings(
                model=embedding_model,
                api_key=SecretStr(api_key),
                output_dimensionality=embedding_dim,
            )
        else:
            self.embedder = LocalHashEmbeddings(dim=embedding_dim)

    def ensure_loaded(self) -> None:
        import uuid

        import psycopg
        from pgvector.psycopg import register_vector

        pdf_hash = compute_file_sha256(self.policy_pdf_path)
        self.chunks = extract_policy_chunks(self.policy_pdf_path)

        with psycopg.connect(self.database_url) as conn:
            register_vector(conn)
            with conn.transaction():
                row = conn.execute(
                    "SELECT id FROM policy_documents WHERE tenant_id = %s AND sha256 = %s AND is_active = TRUE LIMIT 1",
                    (self.default_tenant_id, pdf_hash),
                ).fetchone()
                if row:
                    return

                doc_id = str(uuid.uuid4())
                conn.execute(
                    "UPDATE policy_documents SET is_active = FALSE WHERE tenant_id = %s",
                    (self.default_tenant_id,),
                )
                conn.execute(
                    """
                    INSERT INTO policy_documents (id, tenant_id, version, filename, sha256, object_key, is_active)
                    VALUES (%s, %s, 1, %s, %s, %s, TRUE)
                    """,
                    (doc_id, self.default_tenant_id, self.policy_pdf_path.name, pdf_hash, self.policy_pdf_path.name),
                )
                vectors = _l2_normalize(
                    np.array(self.embedder.embed_documents([c.text for c in self.chunks]), dtype=np.float32)
                )
                for chunk, vec in zip(self.chunks, vectors, strict=True):
                    conn.execute(
                        """
                        INSERT INTO policy_chunks (id, tenant_id, policy_doc_id, rule_id, title, content, page_number, embedding)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            str(uuid.uuid4()),
                            self.default_tenant_id,
                            doc_id,
                            chunk.rule_id,
                            chunk.title,
                            chunk.text,
                            chunk.page,
                            vec.tolist(),
                        ),
                    )

    def search(
        self, query: str, k: int = 5, tenant_id: str | None = None
    ) -> list[dict[str, Any]]:
        import psycopg
        from pgvector.psycopg import register_vector

        tid = tenant_id or self.default_tenant_id
        q_vec = _l2_normalize(np.array([self.embedder.embed_query(query)], dtype=np.float32))[0].tolist()
        with psycopg.connect(self.database_url) as conn:
            register_vector(conn)
            rows = conn.execute(
                """
                SELECT pc.rule_id, pc.title, pc.content, pc.page_number,
                       1 - (pc.embedding <=> %s::vector) AS score
                FROM policy_chunks pc
                JOIN policy_documents pd ON pd.id = pc.policy_doc_id
                WHERE pc.tenant_id = %s AND pd.is_active = TRUE
                ORDER BY pc.embedding <=> %s::vector
                LIMIT %s
                """,
                (q_vec, tid, q_vec, k),
            ).fetchall()
        return [
            {
                "rule_id": r[0],
                "title": r[1],
                "text": r[2],
                "page": int(r[3]),
                "score": round(float(r[4]), 4),
            }
            for r in rows
        ]
