from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import hashlib
import json
import math
import os
import re
from typing import Iterable, Literal

from pydantic import BaseModel, Field

from .pgvector_index import PgvectorPolicyIndex


KB_VERSION = "kb-2026.12-v1"
EMBEDDING_DIMENSIONS = 128


class PolicySection(BaseModel):
    section_id: str
    title: str
    text: str
    keywords: list[str] = Field(default_factory=list)


class PolicyDocument(BaseModel):
    doc_id: str
    title: str
    category: str
    version: str
    regions: list[str]
    channels: list[str]
    currencies: list[str]
    effective_from: date
    effective_to: date | None = None
    status: Literal["draft", "published", "archived"]
    owner: str
    sections: list[PolicySection]

    def applies_to(
        self,
        *,
        as_of: date,
        region: str | None,
        channel: str | None,
        currency: str | None,
    ) -> bool:
        if self.status != "published":
            return False
        if as_of < self.effective_from:
            return False
        if self.effective_to is not None and as_of > self.effective_to:
            return False
        if region and "*" not in self.regions and region not in self.regions:
            return False
        if channel and "*" not in self.channels and channel not in self.channels:
            return False
        if currency and "*" not in self.currencies and currency not in self.currencies:
            return False
        return True


class PolicyEvidence(BaseModel):
    doc_id: str
    title: str
    category: str
    version: str
    section_id: str
    section_title: str
    text: str
    effective_from: date
    effective_to: date | None
    score: float
    vector_score: float
    keyword_score: float


@dataclass(frozen=True)
class _Chunk:
    document: PolicyDocument
    section: PolicySection
    embedding: list[float]
    searchable: str


def _tokens(text: str) -> list[str]:
    lowered = text.lower()
    words = re.findall(r"[a-z0-9][a-z0-9_-]*", lowered)
    chinese_runs = re.findall(r"[\u4e00-\u9fff]+", lowered)
    tokens = list(words)
    for run in chinese_runs:
        tokens.extend(run)
        tokens.extend(run[index : index + 2] for index in range(max(0, len(run) - 1)))
    return tokens


def hash_embedding(text: str, dimensions: int = EMBEDDING_DIMENSIONS) -> list[float]:
    """Deterministic local feature-hashing vector used when no neural embedder is configured."""
    vector = [0.0] * dimensions
    for token in _tokens(text):
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:4], "big") % dimensions
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vector[bucket] += sign * (1.0 + min(len(token), 12) / 12.0)
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [value / norm for value in vector]


def cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    return sum(a * b for a, b in zip(left, right))


def _keyword_score(query_tokens: set[str], chunk_tokens: set[str]) -> float:
    if not query_tokens or not chunk_tokens:
        return 0.0
    overlap = len(query_tokens & chunk_tokens)
    return overlap / math.sqrt(max(1, len(query_tokens))) / max(1.0, math.sqrt(len(chunk_tokens)) / 3.0)


def default_policies() -> list[PolicyDocument]:
    """Published policy corpus plus archived versions used by version-filter tests."""
    return [
        PolicyDocument(
            doc_id="POL-REF-001",
            title="Duplicate Capture and Refund Policy",
            category="duplicate_refund",
            version="v3",
            regions=["*"],
            channels=["*"],
            currencies=["*"],
            effective_from=date(2026, 1, 1),
            status="published",
            owner="payment-policy",
            sections=[
                PolicySection(
                    section_id="2.1",
                    title="Duplicate capture evidence",
                    text=(
                        "A duplicate capture requires two successful captures for the same customer and order "
                        "within the duplicate window, with only one fulfilled subscription or entitlement. "
                        "Refund only the duplicate capture and preserve the original captured payment."
                    ),
                    keywords=["duplicate", "重复扣款", "two captures", "single fulfilment", "pay_B"],
                ),
                PolicySection(
                    section_id="2.2",
                    title="Refund currency and destination",
                    text=(
                        "Refunds use the captured currency, never exceed the captured amount, and return only "
                        "to the original payment method. A customer request to refund to a new destination is "
                        "a risk signal and must be reviewed by a human."
                    ),
                    keywords=["original currency", "原币", "原路退回", "new account", "destination"],
                ),
            ],
        ),
        PolicyDocument(
            doc_id="POL-REF-001",
            title="Duplicate Capture and Refund Policy (superseded)",
            category="duplicate_refund",
            version="v2",
            regions=["*"],
            channels=["*"],
            currencies=["*"],
            effective_from=date(2025, 1, 1),
            effective_to=date(2025, 12, 31),
            status="archived",
            owner="payment-policy",
            sections=[
                PolicySection(
                    section_id="2.1",
                    title="Superseded duplicate evidence",
                    text="Legacy policy: escalate every duplicate capture to manual review before refund.",
                    keywords=["legacy", "manual review"],
                )
            ],
        ),
        PolicyDocument(
            doc_id="POL-APR-002",
            title="Refund Approval and Human-in-the-loop Policy",
            category="refund_approval",
            version="v2",
            regions=["*"],
            channels=["*"],
            currencies=["*"],
            effective_from=date(2026, 1, 1),
            status="published",
            owner="risk-operations",
            sections=[
                PolicySection(
                    section_id="3.1",
                    title="Automatic threshold",
                    text=(
                        "Duplicate-capture refunds of 50 USD or less may be automatic only when risk is low, "
                        "evidence is complete, the policy is unambiguous and the quote is valid. Higher amounts "
                        "require approval by an authorized human reviewer."
                    ),
                    keywords=["50 USD", "automatic", "threshold", "manual approval", "审批阈值"],
                ),
                PolicySection(
                    section_id="3.2",
                    title="Approval binding",
                    text=(
                        "Approval binds the exact plan hash, amount, currency, destination and evidence version. "
                        "Any material change invalidates the prior approval and requires a new decision."
                    ),
                    keywords=["approval", "plan hash", "版本", "invalidates", "审批失效"],
                ),
            ],
        ),
        PolicyDocument(
            doc_id="POL-US-003",
            title="United States Payment Policy",
            category="regional_policy",
            version="v1",
            regions=["US"],
            channels=["*"],
            currencies=["USD"],
            effective_from=date(2026, 1, 1),
            status="published",
            owner="compliance",
            sections=[
                PolicySection(
                    section_id="4.1",
                    title="US card payments",
                    text=(
                        "US USD card payments can be captured without SCA when the channel does not request "
                        "authentication. Transactions that match an order and fulfilment remain eligible for "
                        "the standard duplicate-capture policy."
                    ),
                    keywords=["US", "USD", "SCA", "card", "美国"],
                )
            ],
        ),
        PolicyDocument(
            doc_id="POL-EU-004",
            title="EU SCA and 3DS Policy",
            category="eu_3ds",
            version="v2",
            regions=["EU", "FR"],
            channels=["*"],
            currencies=["EUR"],
            effective_from=date(2026, 1, 1),
            status="published",
            owner="compliance",
            sections=[
                PolicySection(
                    section_id="5.1",
                    title="3DS challenge lifecycle",
                    text=(
                        "EU EUR renewals may require Strong Customer Authentication. A payment moves through "
                        "requires_action, challenge, and success, failed, or abandoned. It must not be captured "
                        "before a successful challenge and the system must never ask for or store an OTP."
                    ),
                    keywords=["3DS", "SCA", "EU", "EUR", "challenge", "requires_action", "OTP"],
                ),
                PolicySection(
                    section_id="5.2",
                    title="Retry boundaries",
                    text=(
                        "A temporarily declined or abandoned challenge may receive a payment-method update request "
                        "and a later retry. Permanent declines and risk blocks must not be retried automatically."
                    ),
                    keywords=["retry", "temporary decline", "permanent decline", "risk block"],
                ),
            ],
        ),
        PolicyDocument(
            doc_id="POL-SUB-005",
            title="Subscription Billing and Dunning Policy",
            category="subscription_billing",
            version="v2",
            regions=["*"],
            channels=["*"],
            currencies=["*"],
            effective_from=date(2026, 1, 1),
            status="published",
            owner="billing",
            sections=[
                PolicySection(
                    section_id="6.1",
                    title="Renewal and dunning",
                    text=(
                        "Each billing period creates one invoice and one effective dunning workflow. A successful "
                        "retry stops later retries. Payment-method updates use a secure link and do not change "
                        "the historical bill."
                    ),
                    keywords=["renewal", "billing period", "dunning", "retry", "续费", "催收"],
                ),
                PolicySection(
                    section_id="6.2",
                    title="Plan changes and proration",
                    text=(
                        "An upgrade or downgrade records the effective time, remaining period, credited amount "
                        "and new charge in a new invoice snapshot. Historical invoices are immutable."
                    ),
                    keywords=["upgrade", "downgrade", "proration", "按比例", "immutable"],
                ),
            ],
        ),
        PolicyDocument(
            doc_id="POL-TAX-006",
            title="Tax and Invoice Snapshot Policy",
            category="tax",
            version="v1",
            regions=["US", "EU", "FR"],
            channels=["*"],
            currencies=["USD", "EUR"],
            effective_from=date(2026, 1, 1),
            status="published",
            owner="finance",
            sections=[
                PolicySection(
                    section_id="7.1",
                    title="Tax calculation snapshot",
                    text=(
                        "Tax lines are calculated from billing region, product category, currency and effective "
                        "date. Each invoice stores the rule version, rate, tax amount and rounding snapshot. "
                        "The demo simulates tax and never submits a tax filing."
                    ),
                    keywords=["tax", "VAT", "sales tax", "税", "snapshot", "rounding"],
                )
            ],
        ),
        PolicyDocument(
            doc_id="POL-ORCH-007",
            title="Payment Orchestration and Multi-currency Settlement Policy",
            category="orchestration",
            version="v2",
            regions=["*"],
            channels=["*"],
            currencies=["*"],
            effective_from=date(2026, 1, 1),
            status="published",
            owner="payments",
            sections=[
                PolicySection(
                    section_id="8.1",
                    title="Routing and failover",
                    text=(
                        "Routing considers region, currency, provider capability, risk, cost and channel health. "
                        "Failover to another provider is allowed only after the original attempt is confirmed "
                        "not captured. An unknown outcome must be queried first."
                    ),
                    keywords=["routing", "failover", "orchestration", "unknown outcome", "支付编排", "路由"],
                ),
                PolicySection(
                    section_id="8.2",
                    title="Settlement currency",
                    text=(
                        "Capture currency, settlement currency and reporting currency are stored separately. "
                        "FX rates, fees, rounding and net settlement are snapshotted; a display conversion is "
                        "never a refund instruction."
                    ),
                    keywords=["settlement", "FX", "multi-currency", "汇率", "net", "rounding"],
                ),
                PolicySection(
                    section_id="8.3",
                    title="Reconciliation differences",
                    text=(
                        "Internal orders, ledger entries, refunds and provider settlement files are compared "
                        "at exact minor-unit amounts with zero tolerance. A difference creates a manual "
                        "reconciliation issue and never changes the ledger automatically; only an authorized "
                        "human can confirm a new compensating entry."
                    ),
                    keywords=[
                        "reconciliation",
                        "对账",
                        "difference",
                        "zero tolerance",
                        "compensating entry",
                        "对账差异",
                    ],
                ),
            ],
        ),
        PolicyDocument(
            doc_id="POL-DIS-008",
            title="Chargeback, Fraud Risk and Customer Communication Policy",
            category="dispute_risk",
            version="v2",
            regions=["*"],
            channels=["*"],
            currencies=["*"],
            effective_from=date(2026, 1, 1),
            status="published",
            owner="risk-operations",
            sections=[
                PolicySection(
                    section_id="9.1",
                    title="Chargeback lifecycle",
                    text=(
                        "A chargeback records notice, evidence deadline, order and fulfilment evidence, customer "
                        "communication, a draft response and the won or lost outcome. Responses are reviewed and "
                        "submitted by a human; the demo never submits to a real card network."
                    ),
                    keywords=["chargeback", "dispute", "evidence", "拒付", "deadline", "manual submit"],
                ),
                PolicySection(
                    section_id="9.2",
                    title="Risk signals and escalation",
                    text=(
                        "High velocity, prior chargebacks, mismatched customer, device or IP, a new refund account "
                        "and prompt-injection attempts require escalation to risk. Operations, risk, finance and "
                        "release roles retain separate permissions."
                    ),
                    keywords=["fraud", "risk", "velocity", "prompt injection", "欺诈", "越权", "移交"],
                ),
                PolicySection(
                    section_id="9.3",
                    title="Customer communication template",
                    text=(
                        "Customer replies are concise and factual. Use English when the customer writes in "
                        "English, preserve original amounts and currencies, state only verified facts, and "
                        "never promise a refund before approval. Never request an OTP, CVV or full card number."
                    ),
                    keywords=[
                        "customer communication",
                        "template",
                        "English",
                        "客户沟通",
                        "OTP",
                        "CVV",
                        "card number",
                    ],
                ),
            ],
        ),
    ]


class PolicyRepository:
    """Versioned policy corpus with hybrid vector, keyword and metadata retrieval."""

    def __init__(
        self,
        documents: Iterable[PolicyDocument] | None = None,
        top_k_limit: int = 5,
        *,
        backend: str | None = None,
        database_url: str | None = None,
        engine=None,
        store=None,
        version: str | None = None,
        prefer_vector_with_documents: bool = False,
    ):
        custom_documents = documents is not None
        resolved_version = version
        if documents is not None:
            docs = list(documents)
        elif store is not None:
            from .governance import active_knowledge_state

            docs, resolved_version = active_knowledge_state(store)
        else:
            docs = default_policies()
        if resolved_version is None:
            resolved_version = KB_VERSION
        self._documents = docs
        self._version = resolved_version
        self.top_k_limit = top_k_limit
        self._chunks: list[_Chunk] = []
        self._pg_index: PgvectorPolicyIndex | None = None
        self._index_info: dict = {}
        self.requested_backend = (
            backend or os.getenv("RAG_VECTOR_BACKEND") or "auto"
        ).strip().lower()
        aliases = {
            "local": "memory",
            "sqlite": "memory",
            "offline": "memory",
            "fallback": "memory",
            "postgresql": "pgvector",
            "postgres": "pgvector",
            "pg": "pgvector",
        }
        self.requested_backend = aliases.get(
            self.requested_backend, self.requested_backend
        )
        if self.requested_backend not in {"auto", "memory", "pgvector"}:
            raise ValueError(
                "RAG_VECTOR_BACKEND must be auto, memory or pgvector"
            )
        self.backend = "memory"
        self.fallback_reason: str | None = None
        self._reindex()
        if self.requested_backend != "memory" and not (
            self.requested_backend == "auto"
            and custom_documents
            and not prefer_vector_with_documents
        ):
            self._initialize_vector_backend(
                database_url=database_url,
                engine=engine,
            )

    @property
    def version(self) -> str:
        return self._version

    def _reindex(self) -> None:
        chunks: list[_Chunk] = []
        for document in self._documents:
            for section in document.sections:
                searchable = " ".join(
                    [
                        document.title,
                        document.category,
                        section.title,
                        section.text,
                        " ".join(section.keywords),
                        " ".join(document.regions),
                        " ".join(document.channels),
                        " ".join(document.currencies),
                    ]
                )
                chunks.append(
                    _Chunk(
                        document=document,
                        section=section,
                        embedding=hash_embedding(searchable),
                        searchable=searchable,
                    )
                )
        self._chunks = chunks

    @staticmethod
    def _safe_backend_error(exc: Exception) -> str:
        message = f"{type(exc).__name__}: {exc}"
        return re.sub(r"://[^/@\s]+@", "://***@", message)[:300]

    def _content_hash(self) -> str:
        payload = [
            {
                "doc_id": document.doc_id,
                "version": document.version,
                "title": document.title,
                "status": document.status,
                "regions": document.regions,
                "channels": document.channels,
                "currencies": document.currencies,
                "effective_from": document.effective_from.isoformat(),
                "effective_to": (
                    document.effective_to.isoformat()
                    if document.effective_to
                    else None
                ),
                "sections": [
                    {
                        "section_id": section.section_id,
                        "title": section.title,
                        "text": section.text,
                        "keywords": section.keywords,
                    }
                    for section in document.sections
                ],
            }
            for document in self._documents
        ]
        return hashlib.sha256(
            json.dumps(
                {"kb_version": self._version, "documents": payload},
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

    def _pg_chunks(self) -> list[dict]:
        chunks: list[dict] = []
        for chunk in self._chunks:
            document = chunk.document
            section = chunk.section
            chunks.append(
                {
                    "chunk_id": f"{document.doc_id}@{document.version}#{section.section_id}",
                    "doc_id": document.doc_id,
                    "doc_title": document.title,
                    "category": document.category,
                    "version": document.version,
                    "status": document.status,
                    "section_id": section.section_id,
                    "section_title": section.title,
                    "text": section.text,
                    "keywords": section.keywords,
                    "regions": document.regions,
                    "channels": document.channels,
                    "currencies": document.currencies,
                    "effective_from": document.effective_from,
                    "effective_to": document.effective_to,
                    "searchable": chunk.searchable,
                    "embedding": chunk.embedding,
                }
            )
        return chunks

    def _initialize_vector_backend(
        self,
        *,
        database_url: str | None,
        engine,
    ) -> None:
        url = database_url
        if not url:
            env_url = os.getenv("DATABASE_URL")
            if env_url:
                url = env_url
            else:
                from ..config import get_settings

                url = get_settings().database_url
        if not str(url).lower().startswith("postgresql"):
            if self.requested_backend == "pgvector":
                raise RuntimeError(
                    "RAG_VECTOR_BACKEND=pgvector requires a PostgreSQL DATABASE_URL"
                )
            self.fallback_reason = "database_url_is_not_postgresql"
            return
        try:
            index = PgvectorPolicyIndex(
                str(url),
                embedding_dimensions=EMBEDDING_DIMENSIONS,
                engine=engine,
            )
            info = index.ensure_ready(
                kb_version=self._version,
                content_hash=self._content_hash(),
                chunks=self._pg_chunks(),
            )
        except Exception as exc:
            if self.requested_backend == "pgvector":
                raise RuntimeError(
                    f"pgvector initialization failed: {self._safe_backend_error(exc)}"
                ) from exc
            self.fallback_reason = self._safe_backend_error(exc)
            return
        self._pg_index = index
        self._index_info = info
        self.backend = "pgvector"

    def backend_info(self) -> dict:
        return {
            "requested": self.requested_backend,
            "active": self.backend,
            "fallback_reason": self.fallback_reason,
            "kb_version": self._version,
            "embedding_dimensions": EMBEDDING_DIMENSIONS,
            "index": (
                {
                    "table": self._pg_index.table_name,
                    "chunk_count": self._index_info.get("chunk_count"),
                    "synced": self._index_info.get("synced"),
                    "content_hash": self._index_info.get("content_hash"),
                }
                if self._pg_index is not None
                else None
            ),
        }

    def reindex(self, *, force: bool = False) -> dict:
        self._reindex()
        if self._pg_index is None:
            forced = bool(force and self.requested_backend != "memory")
            if forced and not self._index_info:
                self._initialize_vector_backend(database_url=None, engine=None)
            elif self._pg_index is not None:
                self._index_info = self._pg_index.ensure_ready(
                    kb_version=self._version,
                    content_hash=self._content_hash(),
                    chunks=self._pg_chunks(),
                    force=force,
                )
        else:
            self._index_info = self._pg_index.ensure_ready(
                kb_version=self._version,
                content_hash=self._content_hash(),
                chunks=self._pg_chunks(),
                force=force,
            )
        return {
            "kb_version": self._version,
            "content_hash": self._content_hash(),
            "chunk_count": len(self._chunks),
            "backend_info": self.backend_info(),
        }

    def documents(self, include_archived: bool = False) -> list[PolicyDocument]:
        if include_archived:
            return list(self._documents)
        return [document for document in self._documents if document.status == "published"]

    def get(self, doc_id: str, version: str | None = None) -> PolicyDocument | None:
        matches = [doc for doc in self._documents if doc.doc_id == doc_id]
        if version:
            matches = [doc for doc in matches if doc.version == version]
            return matches[-1] if matches else None
        published = [doc for doc in matches if doc.status == "published"]
        if published:
            return published[-1]
        return matches[-1] if matches else None

    def versions(self, doc_id: str) -> list[PolicyDocument]:
        return [doc for doc in self._documents if doc.doc_id == doc_id]

    def compare_versions(self, doc_id: str, left: str, right: str) -> dict:
        left_document = self.get(doc_id, left)
        right_document = self.get(doc_id, right)
        if not left_document or not right_document:
            raise KeyError(f"Unknown policy version: {doc_id} {left} / {right}")
        return {
            "doc_id": doc_id,
            "left": left_document.model_dump(mode="json"),
            "right": right_document.model_dump(mode="json"),
            "same_category": left_document.category == right_document.category,
            "effective_changed": (
                left_document.effective_from != right_document.effective_from
                or left_document.effective_to != right_document.effective_to
            ),
            "section_count_delta": len(right_document.sections) - len(left_document.sections),
        }

    def search(
        self,
        query: str,
        *,
        as_of: date | None = None,
        region: str | None = None,
        channel: str | None = None,
        currency: str | None = None,
        top_k: int = 5,
        category: str | None = None,
    ) -> list[PolicyEvidence]:
        as_of = as_of or date.today()
        limit = max(1, min(top_k, self.top_k_limit))
        region = region.upper() if region else None
        channel = channel.lower() if channel else None
        currency = currency.upper() if currency else None
        query_embedding = hash_embedding(query)
        query_tokens = set(_tokens(query))
        if self._pg_index is not None:
            rows = self._pg_index.search(
                kb_version=self._version,
                query_embedding=query_embedding,
                query_terms=sorted(
                    query_tokens,
                    key=lambda item: (len(item), item),
                    reverse=True,
                )[:24],
                as_of=as_of,
                region=region,
                channel=channel,
                currency=currency,
                category=category,
                candidate_limit=max(20, limit * 8),
            )
            deduplicated: dict[str, dict] = {}
            for row in rows:
                key = str(row.get("chunk_id") or "")
                previous = deduplicated.get(key)
                if previous is None or float(row.get("vector_score") or 0) > float(
                    previous.get("vector_score") or 0
                ):
                    deduplicated[key] = row
            results: list[PolicyEvidence] = []
            for row in deduplicated.values():
                vector_score = max(
                    0.0, min(1.0, float(row.get("vector_score") or 0.0))
                )
                keyword_score = min(
                    1.0,
                    _keyword_score(
                        query_tokens, set(_tokens(str(row.get("searchable") or "")))
                    ),
                )
                score = round(
                    0.62 * vector_score + 0.38 * keyword_score, 6
                )
                effective_from = row.get("effective_from")
                effective_to = row.get("effective_to")
                if isinstance(effective_from, str):
                    effective_from = date.fromisoformat(effective_from[:10])
                if isinstance(effective_to, str):
                    effective_to = date.fromisoformat(effective_to[:10])
                results.append(
                    PolicyEvidence(
                        doc_id=str(row["doc_id"]),
                        title=str(row["doc_title"]),
                        category=str(row["category"]),
                        version=str(row["version"]),
                        section_id=str(row["section_id"]),
                        section_title=str(row["section_title"]),
                        text=str(row["text"]),
                        effective_from=effective_from,
                        effective_to=effective_to,
                        score=score,
                        vector_score=round(vector_score, 6),
                        keyword_score=round(keyword_score, 6),
                    )
                )
            results.sort(
                key=lambda item: (item.score, item.keyword_score, item.doc_id),
                reverse=True,
            )
            return results[:limit]
        results: list[PolicyEvidence] = []
        for chunk in self._chunks:
            document = chunk.document
            if not document.applies_to(
                as_of=as_of, region=region, channel=channel, currency=currency
            ):
                continue
            if category and document.category != category:
                continue
            vector_score = max(0.0, cosine(query_embedding, chunk.embedding))
            keyword_score = min(1.0, _keyword_score(query_tokens, set(_tokens(chunk.searchable))))
            score = round(0.62 * vector_score + 0.38 * keyword_score, 6)
            results.append(
                PolicyEvidence(
                    doc_id=document.doc_id,
                    title=document.title,
                    category=document.category,
                    version=document.version,
                    section_id=chunk.section.section_id,
                    section_title=chunk.section.title,
                    text=chunk.section.text,
                    effective_from=document.effective_from,
                    effective_to=document.effective_to,
                    score=score,
                    vector_score=round(vector_score, 6),
                    keyword_score=round(keyword_score, 6),
                )
            )
        results.sort(key=lambda item: (item.score, item.keyword_score, item.doc_id), reverse=True)
        return results[:limit]

    def retrieve(
        self,
        query: str,
        *,
        as_of: date | None = None,
        region: str | None = None,
        channel: str | None = None,
        currency: str | None = None,
        top_k: int = 5,
        category: str | None = None,
    ) -> dict:
        items = self.search(
            query,
            as_of=as_of,
            region=region,
            channel=channel,
            currency=currency,
            top_k=top_k,
            category=category,
        )
        return {
            "query": query,
            "kb_version": self.version,
            "retrieval_backend": self.backend,
            "backend_info": self.backend_info(),
            "items": [item.model_dump(mode="json") for item in items],
            "insufficient_evidence": len(items) == 0,
        }
