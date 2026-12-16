from __future__ import annotations

import json
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine


_ENGINE_CACHE: dict[str, Engine] = {}
_SCHEMA_CACHE: set[tuple[str, str, int]] = set()


def engine_for_database_url(database_url: str) -> Engine:
    cached = _ENGINE_CACHE.get(database_url)
    if cached is not None:
        return cached
    try:
        from ..config import get_settings

        configured = get_settings().database_url
    except Exception:
        configured = ""
    if configured and database_url == configured:
        from ..db import engine

        _ENGINE_CACHE[database_url] = engine
        return engine
    engine = create_engine(database_url, future=True, pool_pre_ping=True)
    _ENGINE_CACHE[database_url] = engine
    return engine


def _vector_literal(values: list[float]) -> str:
    return "[" + ",".join(f"{float(value):.8f}" for value in values) + "]"


class PgvectorPolicyIndex:
    """PostgreSQL/pgvector-backed chunk index for hybrid policy retrieval."""

    def __init__(
        self,
        database_url: str,
        *,
        embedding_dimensions: int = 128,
        table_name: str = "policy_retrieval_chunks",
        engine: Engine | None = None,
    ):
        if not database_url.lower().startswith("postgresql"):
            raise RuntimeError("pgvector backend requires a PostgreSQL DATABASE_URL")
        if not table_name.replace("_", "").isalnum():
            raise ValueError("Invalid pgvector table name")
        self.database_url = database_url
        self.embedding_dimensions = int(embedding_dimensions)
        self.table_name = table_name
        self.meta_table = f"{table_name}_meta"
        self.engine = engine or engine_for_database_url(database_url)
        self._ready = False

    def _ensure_schema(self, connection) -> None:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        connection.execute(
            text(
                f"""
                CREATE TABLE IF NOT EXISTS {self.table_name} (
                    chunk_id TEXT NOT NULL,
                    kb_version TEXT NOT NULL,
                    doc_id TEXT NOT NULL,
                    doc_title TEXT NOT NULL,
                    category TEXT NOT NULL,
                    version TEXT NOT NULL,
                    status TEXT NOT NULL,
                    section_id TEXT NOT NULL,
                    section_title TEXT NOT NULL,
                    text TEXT NOT NULL,
                    keywords_json JSONB NOT NULL,
                    regions_json JSONB NOT NULL,
                    channels_json JSONB NOT NULL,
                    currencies_json JSONB NOT NULL,
                    effective_from DATE NOT NULL,
                    effective_to DATE,
                    searchable TEXT NOT NULL,
                    embedding vector({self.embedding_dimensions}) NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (chunk_id, kb_version)
                )
                """
            )
        )
        connection.execute(
            text(
                f"""
                CREATE INDEX IF NOT EXISTS ix_{self.table_name}_metadata
                ON {self.table_name} (kb_version, status, category, effective_from, effective_to)
                """
            )
        )
        connection.execute(
            text(
                f"""
                CREATE INDEX IF NOT EXISTS ix_{self.table_name}_embedding
                ON {self.table_name}
                USING hnsw (embedding vector_cosine_ops)
                """
            )
        )
        connection.execute(
            text(
                f"""
                CREATE TABLE IF NOT EXISTS {self.meta_table} (
                    kb_version TEXT PRIMARY KEY,
                    content_hash TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
        )

    def ensure_ready(
        self,
        *,
        kb_version: str,
        content_hash: str,
        chunks: list[dict[str, Any]],
        force: bool = False,
    ) -> dict[str, Any]:
        insert_sql = text(
            f"""
            INSERT INTO {self.table_name} (
                chunk_id, kb_version, doc_id, doc_title, category, version, status,
                section_id, section_title, text, keywords_json, regions_json,
                channels_json, currencies_json, effective_from, effective_to,
                searchable, embedding, updated_at
            ) VALUES (
                :chunk_id, :kb_version, :doc_id, :doc_title, :category, :version, :status,
                :section_id, :section_title, :text, CAST(:keywords_json AS jsonb),
                CAST(:regions_json AS jsonb), CAST(:channels_json AS jsonb),
                CAST(:currencies_json AS jsonb), CAST(:effective_from AS date),
                CAST(:effective_to AS date), :searchable,
                CAST(:embedding AS vector), NOW()
            )
            ON CONFLICT (chunk_id, kb_version) DO UPDATE SET
                doc_title = EXCLUDED.doc_title,
                category = EXCLUDED.category,
                version = EXCLUDED.version,
                status = EXCLUDED.status,
                section_title = EXCLUDED.section_title,
                text = EXCLUDED.text,
                keywords_json = EXCLUDED.keywords_json,
                regions_json = EXCLUDED.regions_json,
                channels_json = EXCLUDED.channels_json,
                currencies_json = EXCLUDED.currencies_json,
                effective_from = EXCLUDED.effective_from,
                effective_to = EXCLUDED.effective_to,
                searchable = EXCLUDED.searchable,
                embedding = EXCLUDED.embedding,
                updated_at = NOW()
            """
        )
        meta_sql = text(
            f"""
            INSERT INTO {self.meta_table} (kb_version, content_hash, chunk_count, updated_at)
            VALUES (:kb_version, :content_hash, :chunk_count, NOW())
            ON CONFLICT (kb_version) DO UPDATE SET
                content_hash = EXCLUDED.content_hash,
                chunk_count = EXCLUDED.chunk_count,
                updated_at = NOW()
            """
        )
        synced = False
        schema_key = (
            self.database_url,
            self.table_name,
            self.embedding_dimensions,
        )
        with self.engine.begin() as connection:
            if schema_key not in _SCHEMA_CACHE:
                self._ensure_schema(connection)
            self._ready = True
            current = connection.execute(
                text(
                    f"SELECT content_hash, chunk_count FROM {self.meta_table} "
                    "WHERE kb_version = :kb_version"
                ),
                {"kb_version": kb_version},
            ).mappings().first()
            if (
                not force
                and current is not None
                and current["content_hash"] == content_hash
                and int(current["chunk_count"]) == len(chunks)
            ):
                unchanged = {
                    "backend": "pgvector",
                    "synced": True,
                    "reindexed": False,
                    "chunk_count": len(chunks),
                    "content_hash": content_hash,
                }
            else:
                unchanged = None
                connection.execute(
                    text(f"DELETE FROM {self.table_name} WHERE kb_version = :kb_version"),
                    {"kb_version": kb_version},
                )
                rows = []
                for chunk in chunks:
                    rows.append(
                        {
                            "chunk_id": chunk["chunk_id"],
                            "kb_version": kb_version,
                            "doc_id": chunk["doc_id"],
                            "doc_title": chunk["doc_title"],
                            "category": chunk["category"],
                            "version": chunk["version"],
                            "status": chunk["status"],
                            "section_id": chunk["section_id"],
                            "section_title": chunk["section_title"],
                            "text": chunk["text"],
                            "keywords_json": json.dumps(chunk["keywords"], ensure_ascii=False),
                            "regions_json": json.dumps(chunk["regions"], ensure_ascii=False),
                            "channels_json": json.dumps(chunk["channels"], ensure_ascii=False),
                            "currencies_json": json.dumps(chunk["currencies"], ensure_ascii=False),
                            "effective_from": chunk["effective_from"],
                            "effective_to": chunk["effective_to"],
                            "searchable": chunk["searchable"],
                            "embedding": _vector_literal(chunk["embedding"]),
                        }
                    )
                if rows:
                    connection.execute(insert_sql, rows)
                connection.execute(
                    meta_sql,
                    {
                        "kb_version": kb_version,
                        "content_hash": content_hash,
                        "chunk_count": len(rows),
                    },
                )
                synced = True
        _SCHEMA_CACHE.add(schema_key)
        if unchanged is not None:
            return unchanged
        return {
            "backend": "pgvector",
            "synced": True,
            "reindexed": synced,
            "chunk_count": len(chunks),
            "content_hash": content_hash,
        }

    def search(
        self,
        *,
        kb_version: str,
        query_embedding: list[float],
        query_terms: list[str],
        as_of,
        region: str | None,
        channel: str | None,
        currency: str | None,
        category: str | None,
        candidate_limit: int = 40,
    ) -> list[dict[str, Any]]:
        if not self._ready:
            raise RuntimeError("pgvector policy index has not been initialized")
        term_clauses = []
        params: dict[str, Any] = {
            "kb_version": kb_version,
            "query_embedding": _vector_literal(query_embedding),
            "as_of": as_of,
            "region": region,
            "channel": channel,
            "currency": currency,
            "category": category,
            "candidate_limit": max(1, int(candidate_limit)),
        }
        for index, term in enumerate(query_terms[:24]):
            key = f"term_{index}"
            term_clauses.append(f"searchable ILIKE :{key}")
            params[key] = f"%{term}%"
        keyword_filter = (
            " AND (" + " OR ".join(term_clauses) + ")" if term_clauses else ""
        )
        structured_filters = f"""
            kb_version = :kb_version
            AND status = 'published'
            AND effective_from <= CAST(:as_of AS date)
            AND (effective_to IS NULL OR effective_to >= CAST(:as_of AS date))
            AND (
                CAST(:category AS text) IS NULL
                OR category = CAST(:category AS text)
            )
            AND (
                CAST(:region AS text) IS NULL
                OR regions_json @> '["*"]'::jsonb
                OR regions_json @> jsonb_build_array(CAST(:region AS text))
            )
            AND (
                CAST(:channel AS text) IS NULL
                OR channels_json @> '["*"]'::jsonb
                OR channels_json @> jsonb_build_array(CAST(:channel AS text))
            )
            AND (
                CAST(:currency AS text) IS NULL
                OR currencies_json @> '["*"]'::jsonb
                OR currencies_json @> jsonb_build_array(CAST(:currency AS text))
            )
        """
        sql = f"""
            WITH vector_candidates AS (
                SELECT
                    chunk_id, kb_version, doc_id, doc_title, category, version,
                    status, section_id, section_title, text, searchable,
                    effective_from, effective_to,
                    (1 - (embedding <=> CAST(:query_embedding AS vector))) AS vector_score
                FROM {self.table_name}
                WHERE {structured_filters}
                ORDER BY embedding <=> CAST(:query_embedding AS vector)
                LIMIT :candidate_limit
            ),
            keyword_candidates AS (
                SELECT
                    chunk_id, kb_version, doc_id, doc_title, category, version,
                    status, section_id, section_title, text, searchable,
                    effective_from, effective_to,
                    (1 - (embedding <=> CAST(:query_embedding AS vector))) AS vector_score
                FROM {self.table_name}
                WHERE {structured_filters} {keyword_filter}
                ORDER BY embedding <=> CAST(:query_embedding AS vector)
                LIMIT :candidate_limit
            )
            SELECT * FROM vector_candidates
            UNION ALL
            SELECT * FROM keyword_candidates
        """
        with self.engine.connect() as connection:
            rows = connection.execute(text(sql), params).mappings().all()
        return [dict(row) for row in rows]
