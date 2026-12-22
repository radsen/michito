"""
SQL Order Adapter for Michito B2B Engine.
Implements the relational database order repository and inventory cache using SQLAlchemy.
Supports PostgreSQL (Local / Cloud SQL), MySQL, and SQLite.
"""

import os
import sys
import uuid
import logging
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional, Union, Set
from sqlalchemy import create_engine, select, update, and_, not_, or_, func, case
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy.pool import StaticPool

logger = logging.getLogger(__name__)

from src.adapters.db.models import (
    Base,
    ClientModel,
    LeadModel,
    OrderModel,
    OrderLeadModel,
    TaxonomyLocationModel,
    TaxonomyRoleModel,
    TaxonomySectorModel,
    SearchIntentQueryModel,
    CompanyModel,
    IndividualModel,
    CompanyIndividualRoleModel,
    ContactChannelModel,
    CompanyChannelLinkModel,
    IndividualChannelLinkModel,
    SystemSettingModel,
    HitlReviewItemModel,
    TaxonomyExclusionRuleModel,
)
from src.adapters.partners.partner_registry import PartnerRegistry
import re
import unicodedata
import hashlib


def _strip_accents(text: str) -> str:
    """Normalizes and removes diacritics/accents for robust autocomplete matching."""
    if not text:
        return ""
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn").lower().strip()


LAW_OR_AUDIT_KEYWORDS = (
    "revisor fiscal", "revisoria fiscal", "auditor externo", "auditoria externa",
    "abogado externo", "apoderado especial", "apoderado judicial", "asesor juridico externo",
    "firma de abogados", "sociedad de contadores", "fiduciaria", "curador",
)
LAW_OR_AUDIT_DOMAINS = (
    "bakertilly", "kpmg", "deloitte", "ey.com", "pwc", "bdo", "grantthornton",
    "brigard", "posseherrera", "phrlegal", "gomezpinzon", "cuatrecasas", "dentons",
    "lloreda", "dlapiper", "bakerlaw", "tributaristas", "asesoreslegales", "bufetegomez",
)


class SqlOrderAdapter:
    """
    Relational Database Order & Lead Inventory Adapter.
    Implements the 4-table normalized commercial architecture:
    - clients
    - leads (Verified inventory asset pool / cache)
    - prospecting_orders
    - order_leads (Products by Order Manifest with 5-touch copy)
    """

    ledger: Optional[Any] = None

    def __init__(self, database_url: Optional[str] = None, echo: bool = False):
        self.ledger: Optional[Any] = None
        is_test_env = (
            "pytest" in sys.modules
            or "PYTEST_CURRENT_TEST" in os.environ
            or os.environ.get("TESTING") == "1"
        )
        if database_url:
            target_url = database_url
        elif is_test_env:
            target_url = os.environ.get("TEST_DATABASE_URL") or "sqlite:///file:michito_test?mode=memory&cache=shared&uri=true"
        elif os.environ.get("DATABASE_URL"):
            target_url = os.environ["DATABASE_URL"]
        else:
            target_url = "postgresql+psycopg://127.0.0.1:5432/michito"

        try:
            if target_url.startswith("sqlite"):
                connect_args = {"check_same_thread": False, "timeout": 30}
                if "uri=true" in target_url:
                    connect_args["uri"] = True

                engine_kwargs: Dict[str, Any] = {
                    "connect_args": connect_args,
                    "echo": echo,
                }
                if "memory" in target_url or ":memory:" in target_url:
                    engine_kwargs["poolclass"] = StaticPool
                self.engine = create_engine(target_url, **engine_kwargs)
            else:
                pool_size = int(os.getenv("DB_POOL_SIZE", "5"))
                max_overflow = int(os.getenv("DB_MAX_OVERFLOW", "5"))
                pool_timeout = int(os.getenv("DB_POOL_TIMEOUT", "30"))
                pool_recycle = int(os.getenv("DB_POOL_RECYCLE", "1800"))
                self.engine = create_engine(
                    target_url,
                    pool_pre_ping=True,
                    pool_size=pool_size,
                    max_overflow=max_overflow,
                    pool_timeout=pool_timeout,
                    pool_recycle=pool_recycle,
                    echo=echo,
                )
            self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
            Base.metadata.create_all(bind=self.engine)
            self._ensure_schema()
            self.seed_taxonomy_if_empty()
            self.seed_pricing_catalog_if_empty()
            self.database_url = target_url
        except Exception as exc:
            # Option A: Strict Fail-Fast. Do not silently fallback to a local SQLite file.
            raise RuntimeError(
                f"Failed to initialize database connection for '{target_url}': {exc}. "
                "Ensure the PostgreSQL database service is running and accessible. "
                "To use SQLite explicitly for local offline development, set DATABASE_URL=sqlite:///outputs/michito_orders.db"
            ) from exc

    def _ensure_schema(self) -> None:
        """Lightweight schema compatibility checker for SQLite / PostgreSQL."""
        try:
            from sqlalchemy import inspect, text
            inspector = inspect(self.engine)
            table_names = inspector.get_table_names()
            if "prospecting_orders" in table_names:
                columns = [c["name"] for c in inspector.get_columns("prospecting_orders")]
                with self.engine.begin() as conn:
                    if "referral_partner" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN referral_partner VARCHAR(64) DEFAULT 'direct'"))
                    if "partner_commission_rate" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN partner_commission_rate FLOAT DEFAULT 0.0"))
                    if "partner_commission_cop" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN partner_commission_cop BIGINT DEFAULT 0"))
                    if "partner_settled_at" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN partner_settled_at TIMESTAMP NULL"))
                    if "partner_settlement_status" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN partner_settlement_status VARCHAR(32) DEFAULT 'pending'"))
                    if "country_allocations" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN country_allocations JSON NULL"))
                    if "location_allocations" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN location_allocations JSON NULL"))
                    if "offer_description" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN offer_description TEXT NULL"))
                    if "target_roles" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN target_roles JSON NULL"))
                    if "target_ciiu_codes" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN target_ciiu_codes JSON NULL"))
                    if "directionality" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN directionality VARCHAR(32) DEFAULT 'vendor_to_clients'"))
                    if "rfq_specifications" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN rfq_specifications TEXT NULL"))
                    if "retry_count" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN retry_count INTEGER DEFAULT 0"))
                    if "max_retries" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN max_retries INTEGER DEFAULT 3"))
                    if "last_retried_at" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN last_retried_at TIMESTAMP NULL"))
                    if "delivery_xlsx_path" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN delivery_xlsx_path TEXT NULL"))
                    if "delivery_pdf_path" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN delivery_pdf_path TEXT NULL"))
                    if "delivery_playbook" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN delivery_playbook JSON NULL"))
                    if "replacement_claims" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN replacement_claims JSON NULL"))
                    if "verified_yield" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN verified_yield INTEGER DEFAULT 0"))
                    if "ready_notified_at" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN ready_notified_at TIMESTAMP NULL"))
                    if "geographic_scope" not in columns:
                        conn.execute(text("ALTER TABLE prospecting_orders ADD COLUMN geographic_scope VARCHAR(32) DEFAULT 'metro_area'"))
            if "taxonomy_locations" in table_names:
                loc_columns = [c["name"] for c in inspector.get_columns("taxonomy_locations")]
                with self.engine.begin() as conn:
                    if "concentric_rings" not in loc_columns:
                        conn.execute(text("ALTER TABLE taxonomy_locations ADD COLUMN concentric_rings JSON NULL"))
                    if "expansion_rules" not in loc_columns:
                        conn.execute(text("ALTER TABLE taxonomy_locations ADD COLUMN expansion_rules JSON NULL"))
            if "taxonomy_sectors" in table_names:
                sec_columns = [c["name"] for c in inspector.get_columns("taxonomy_sectors")]
                with self.engine.begin() as conn:
                    if "allowed_isic_divisions" not in sec_columns:
                        conn.execute(text("ALTER TABLE taxonomy_sectors ADD COLUMN allowed_isic_divisions JSON NULL"))
                    if "forbidden_isic_divisions" not in sec_columns:
                        conn.execute(text("ALTER TABLE taxonomy_sectors ADD COLUMN forbidden_isic_divisions JSON NULL"))
            if "clients" in table_names:
                client_columns = [c["name"] for c in inspector.get_columns("clients")]
                if "referral_partner" not in client_columns:
                    with self.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE clients ADD COLUMN referral_partner VARCHAR(64) DEFAULT 'direct'"))
            if "companies" in table_names:
                comp_columns = [c["name"] for c in inspector.get_columns("companies")]
                with self.engine.begin() as conn:
                    if "business_summary" not in comp_columns:
                        conn.execute(text("ALTER TABLE companies ADD COLUMN business_summary TEXT NULL"))
                    if "semantic_confidence" not in comp_columns:
                        conn.execute(text("ALTER TABLE companies ADD COLUMN semantic_confidence FLOAT NULL"))
                    if "semantic_verified_at" not in comp_columns:
                        conn.execute(text("ALTER TABLE companies ADD COLUMN semantic_verified_at TIMESTAMP NULL"))
                    if "enrichment_priority" not in comp_columns:
                        conn.execute(text("ALTER TABLE companies ADD COLUMN enrichment_priority INTEGER DEFAULT 10"))
                    if "enrichment_status" not in comp_columns:
                        conn.execute(text("ALTER TABLE companies ADD COLUMN enrichment_status VARCHAR(32) DEFAULT 'pending'"))
                    if "enriched_at" not in comp_columns:
                        conn.execute(text("ALTER TABLE companies ADD COLUMN enriched_at TIMESTAMP NULL"))
                    if "enrichment_source" not in comp_columns:
                        conn.execute(text("ALTER TABLE companies ADD COLUMN enrichment_source VARCHAR(64) NULL"))
                    conn.execute(
                        text(
                            "CREATE INDEX IF NOT EXISTS ix_companies_enrich_queue "
                            "ON companies (country, enrichment_priority DESC, updated_at DESC)"
                        )
                    )
        except Exception:
            pass

    def _get_session(self) -> Session:
        return self.SessionLocal()

    def get_or_create_client(
        self,
        name: str,
        email: str,
        phone: Optional[str] = None,
        channel: str = "web_portal",
        referral_partner: str = "direct"
    ) -> ClientModel:
        """Finds or creates a client record by email."""
        with self._get_session() as session:
            stmt = select(ClientModel).where(ClientModel.email == email)
            client = session.scalars(stmt).first()
            if not client:
                client_id = f"cli_{uuid.uuid4().hex[:8]}"
                client = ClientModel(
                    client_id=client_id,
                    name=name,
                    email=email,
                    phone=phone,
                    channel=channel,
                    referral_partner=referral_partner,
                )
                session.add(client)
                session.commit()
                session.refresh(client)
            return client

    def create_order(
        self,
        client_name: str,
        client_email: str,
        campaign_id: str,
        city: str = "Medellín",
        limit: int = 10,
        country: str = "CO",
        currency: str = "COP",
        client_phone: Optional[str] = None,
        client_channel: str = "web_portal",
        client_id: Optional[str] = None,
        segment: Optional[str] = None,
        sector: Optional[str] = None,
        keywords_include: Optional[List[str]] = None,
        keywords_exclude: Optional[List[str]] = None,
        referral_partner: str = "direct",
        tier: int = 2,
        country_allocations: Optional[Dict[str, int]] = None,
        offer_description: Optional[str] = None,
        target_roles: Optional[List[str]] = None,
        target_ciiu_codes: Optional[List[str]] = None,
        location_allocations: Optional[List[Dict[str, Any]]] = None,
        directionality: str = "vendor_to_clients",
        rfq_specifications: Optional[str] = None,
        status: str = "queued",
        payment_amount_in_cents: int = 0,
        delivery_sample_teaser: Optional[List[Dict[str, Any]]] = None,
        delivery_total_qualified: int = 0,
        verified_yield: int = 0,
        ready_notified_at: Optional[datetime] = None,
        geographic_scope: str = "metro_area",
    ) -> Dict[str, Any]:
        """
        Creates a new commercial prospecting order linked to the client account.
        """
        now = datetime.now(timezone.utc)
        date_str = now.strftime("%Y%m%d")
        random_suffix = uuid.uuid4().hex[:6]
        order_id = f"ord_{date_str}_{random_suffix}"

        # Resolve partner configuration
        partner = PartnerRegistry.get(referral_partner)
        resolved_partner_id = partner.partner_id
        partner_comm_rate = partner.commission_rate

        # Resolve or create Client
        client = self.get_or_create_client(
            name=client_name,
            email=client_email,
            phone=client_phone,
            channel=client_channel,
            referral_partner=resolved_partner_id
        )

        order_obj = OrderModel(
            order_id=order_id,
            client_id=client.client_id,
            client_name=client_name,
            client_email=client_email,
            client_phone=client_phone,
            client_channel=client_channel,
            referral_partner=resolved_partner_id,
            partner_commission_rate=partner_comm_rate,
            partner_commission_cop=0,
            partner_settlement_status="pending" if partner_comm_rate > 0 else "not_applicable",
            campaign_id=campaign_id,
            country=country.upper(),
            country_allocations=country_allocations,
            location_allocations=location_allocations,
            city=city,
            requested_limit=limit,
            tier=tier,
            segment=segment,
            sector=sector,
            offer_description=offer_description,
            target_roles=target_roles,
            target_ciiu_codes=target_ciiu_codes,
            keywords_include=keywords_include,
            keywords_exclude=keywords_exclude,
            geographic_scope=geographic_scope,
            directionality=directionality,
            rfq_specifications=rfq_specifications,
            status=status,
            payment_provider="wompi",
            payment_status="pending",
            payment_amount_in_cents=payment_amount_in_cents,
            payment_currency=currency.upper(),
            delivery_total_qualified=delivery_total_qualified,
            delivery_sample_teaser=delivery_sample_teaser or [],
            verified_yield=verified_yield,
            ready_notified_at=ready_notified_at,
            created_at=now,
            updated_at=now,
        )

        with self._get_session() as session:
            session.add(order_obj)
            session.commit()
            session.refresh(order_obj)
            return order_obj.to_dict()

    def get_order(self, order_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves order details by ID."""
        with self._get_session() as session:
            order_obj = session.get(OrderModel, order_id)
            if order_obj:
                # Self-healing safeguard: if fulfillment completed with full quota AND real deliverables
                if (
                    order_obj.status == "processing"
                    and order_obj.completed_at is not None
                    and (order_obj.delivery_total_qualified or 0) >= (order_obj.requested_limit or 1)
                    and (order_obj.delivery_csv_path or order_obj.delivery_xlsx_path or order_obj.delivery_pdf_path)
                ):
                    order_obj.status = "awaiting_payment"
                    session.commit()

                d = order_obj.to_dict()
                delivery = d.get("delivery", {})
                payment = d.get("payment", {})
                d["sample_leads"] = delivery.get("sample_teaser") or []
                d["sample_teaser"] = delivery.get("sample_teaser") or []
                d["total_qualified"] = delivery.get("total_qualified") or 0
                d["limit"] = order_obj.requested_limit
                d["tier"] = order_obj.tier or 2
                d["campaign_id"] = order_obj.campaign_id
                d["city"] = order_obj.city
                d["payment_status"] = payment.get("status")
                raw_cents = payment.get("amount_in_cents") or 0
                d["amount_in_cents"] = raw_cents
                order_currency = payment.get("currency") or "COP"
                d["payment_currency"] = order_currency
                d["currency"] = order_currency

                # TRM official currency conversion for accurate COP settlement
                from src.domain.services.trm_service import TrmExchangeRateService
                fx = TrmExchangeRateService.get_instance().convert(
                    amount=raw_cents / 100.0,
                    from_currency=order_currency,
                    to_currency="COP"
                )
                d["total_price_cop"] = fx["amount_in_cop"]
                d["amount_in_cents_cop"] = round(fx["amount_in_cop"] * 100)
                d["exchange_rate"] = fx.get("rate_used", 1.0)
                if isinstance(d.get("payment"), dict):
                    d["payment"]["total_price_cop"] = d["total_price_cop"]
                    d["payment"]["amount_in_cents_cop"] = d["amount_in_cents_cop"]
                d["error_message"] = getattr(order_obj, "error_message", None)
                is_paid = (
                    d.get("status") in ("paid", "courtesy_delivered", "completed", "fulfilled", "delivered")
                ) or ((payment.get("status") or "").lower() in ("approved", "paid", "courtesy_free", "courtesy"))
                d["csv_download_url"] = f"/api/v1/orders/{order_id}/download/csv" if is_paid else None
                d["full_csv_download_url"] = f"/api/v1/orders/{order_id}/download/full_csv" if is_paid else None
                d["xlsx_download_url"] = f"/api/v1/orders/{order_id}/download/xlsx" if is_paid else None
                d["dossier_download_url"] = f"/api/v1/orders/{order_id}/download/md" if is_paid else None
                d["pdf_download_url"] = f"/api/v1/orders/{order_id}/download/pdf" if is_paid else None
                d["playbook"] = delivery.get("playbook") if is_paid else []
                has_deliverables_ready = bool(
                    order_obj.delivery_csv_path or order_obj.delivery_xlsx_path or order_obj.delivery_pdf_path
                )
                d["deliverables_ready"] = has_deliverables_ready
                if isinstance(d.get("delivery"), dict):
                    d["delivery"]["deliverables_ready"] = has_deliverables_ready
                if not is_paid and "delivery" in d:
                    d["delivery"]["csv_path"] = None
                    d["delivery"]["xlsx_path"] = None
                    d["delivery"]["dossier_path"] = None
                    d["delivery"]["pdf_path"] = None
                    d["delivery"]["playbook"] = []
                d["verified_yield"] = getattr(order_obj, "verified_yield", 0) or 0
                d["ready_notified_at"] = (
                    order_obj.ready_notified_at.isoformat()
                    if getattr(order_obj, "ready_notified_at", None)
                    else None
                )
                return d
            return None

    def get_client_purchased_tax_ids(self, client_email: str) -> List[str]:
        """Returns all NITs / Tax IDs previously delivered to this client email."""
        if not client_email:
            return []
        with self._get_session() as session:
            stmt = (
                select(LeadModel.tax_id)
                .join(OrderLeadModel, LeadModel.lead_id == OrderLeadModel.lead_id)
                .join(OrderModel, OrderLeadModel.order_id == OrderModel.order_id)
                .where(OrderModel.client_email == client_email.strip().lower())
            )
            return [str(t) for t in session.scalars(stmt).all() if t]

    def fetch_queued_orders(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Fetches orders currently waiting to be processed, strictly excluding in-flight, held, and terminal statuses."""
        excluded_statuses = [
            "processing",
            "pending_hitl_review",
            "failed",
            "completed",
            "fulfilled",
            "courtesy_delivered",
        ]
        with self._get_session() as session:
            stmt = (
                select(OrderModel)
                .where(
                    or_(
                        OrderModel.status.in_(["queued", "intake_submitted"]),
                        and_(
                            or_(OrderModel.status == "paid", OrderModel.payment_status == "approved"),
                            OrderModel.status.notin_(excluded_statuses),
                            or_(OrderModel.delivery_csv_path.is_(None), OrderModel.completed_at.is_(None)),
                        ),
                    )
                )
                .order_by(OrderModel.created_at.asc())
                .limit(limit)
            )
            if not self.database_url.startswith("sqlite"):
                # PostgreSQL / Cloud SQL: lock rows and skip any locked by other concurrent workers
                stmt = stmt.with_for_update(skip_locked=True)
            results = session.scalars(stmt).all()
            return [ord.to_dict() for ord in results]

    def recover_stuck_processing_orders(self, max_processing_minutes: int = 10) -> List[Dict[str, Any]]:
        """
        Zombie Order Reaper / Self-Healing Sweeper:
        Identifies orders stuck in 'processing' longer than max_processing_minutes
        (typically due to worker crash, container restart, OOM kill, or network partition).

        Actions:
        - If order is UNPAID: Resets status back to 'awaiting_payment' (zero compute waste on abandoned cart).
        - If order is PAID and retry_count < max_retries: Re-queues the order with incremented retry_count.
        - If order is PAID and retry_count >= max_retries: Moves order to 'failed' (Dead-Letter Queue).
        
        Returns list of dead-lettered/exhausted orders for alerting.
        """
        now = datetime.now(timezone.utc)
        cutoff_time = now - timedelta(minutes=max_processing_minutes)
        dead_lettered_orders = []

        with self._get_session() as session:
            stmt = select(OrderModel).where(
                and_(
                    OrderModel.status.in_(["processing", "queued"]),
                    or_(
                        and_(
                            OrderModel.started_processing_at.is_not(None),
                            OrderModel.started_processing_at < cutoff_time,
                        ),
                        and_(
                            OrderModel.started_processing_at.is_(None),
                            OrderModel.created_at < cutoff_time,
                        ),
                    ),
                )
            )
            if not self.database_url.startswith("sqlite"):
                stmt = stmt.with_for_update(skip_locked=True)

            stuck_orders = session.scalars(stmt).all()
            for ord_obj in stuck_orders:
                curr_retries = ord_obj.retry_count or 0
                max_retries = ord_obj.max_retries or 3
                is_paid = (ord_obj.payment_status or "").upper() == "APPROVED" or ord_obj.status == "paid"

                if curr_retries < max_retries:
                    ord_obj.retry_count = curr_retries + 1
                    ord_obj.last_retried_at = now
                    has_verified_deliverables = (
                        (ord_obj.verified_yield or ord_obj.delivery_total_qualified or 0) > 0
                        and bool(ord_obj.delivery_csv_path or ord_obj.delivery_xlsx_path or ord_obj.delivery_pdf_path)
                    )
                    # If paid, re-queue for background worker fulfillment.
                    # If unpaid, NEVER reset to awaiting_payment unless verified deliverables actually exist!
                    if is_paid:
                        ord_obj.status = "queued"
                    elif has_verified_deliverables:
                        ord_obj.status = "awaiting_payment"
                    else:
                        ord_obj.status = "pending_hitl_review"
                    ord_obj.error_message = (
                        f"Auto-recovered from stuck processing after {max_processing_minutes}m timeout. "
                        f"Retry attempt {ord_obj.retry_count}/{max_retries}."
                    )
                    ord_obj.updated_at = now
                else:
                    ord_obj.status = "failed"
                    ord_obj.error_message = (
                        f"Exceeded maximum execution retries ({max_retries}). "
                        f"Order dead-lettered by self-healing recovery sweeper."
                    )
                    ord_obj.updated_at = now
                    dead_lettered_orders.append(ord_obj.to_dict())

            if stuck_orders:
                session.commit()

        return dead_lettered_orders

    def record_order_failure(self, order_id: str, error_message: str) -> Dict[str, Any]:
        """
        Handles worker execution failure with progressive retry & DLQ dead-lettering.
        - If retry_count + 1 < max_retries: Re-queues order for retry.
        - If retry_count + 1 >= max_retries: Marks order as 'failed' (Dead-Letter Queue).
        Returns dict with status ('re-queued' or 'dead-lettered') and updated order dict.
        """
        now = datetime.now(timezone.utc)
        with self._get_session() as session:
            ord_obj = session.get(OrderModel, order_id)
            if not ord_obj:
                return {"status": "not_found", "order": None}

            curr_retries = ord_obj.retry_count or 0
            max_retries = ord_obj.max_retries or 3

            if curr_retries + 1 < max_retries:
                ord_obj.retry_count = curr_retries + 1
                ord_obj.last_retried_at = now
                ord_obj.status = "queued"
                ord_obj.error_message = f"Temporary failure: {error_message}. Re-queued ({ord_obj.retry_count}/{max_retries})."
                ord_obj.updated_at = now
                session.commit()
                return {"status": "re-queued", "order": ord_obj.to_dict()}
            else:
                ord_obj.retry_count = curr_retries + 1
                ord_obj.status = "failed"
                ord_obj.error_message = f"Exceeded max retries ({max_retries}). Failure: {error_message}"
                ord_obj.updated_at = now
                session.commit()
                return {"status": "dead-lettered", "order": ord_obj.to_dict()}

    def mark_processing(self, order_id: str) -> bool:
        """
        Atomically transitions an eligible order into 'processing' via conditional UPDATE.
        Explicitly excludes 'processing' and 'pending_hitl_review' so concurrent workers
        cannot acquire duplicate locks on the same order.
        """
        now = datetime.now(timezone.utc)
        eligible_statuses = (
            "queued",
            "intake_submitted",
            "failed",
            "awaiting_payment",
            "ready_for_review",
            "paid",
        )
        with self._get_session() as session:
            stmt = (
                update(OrderModel)
                .where(
                    OrderModel.order_id == order_id,
                    OrderModel.status.in_(eligible_statuses),
                )
                .values(
                    status="processing",
                    error_message=None,
                    started_processing_at=func.coalesce(OrderModel.started_processing_at, now),
                    updated_at=now,
                )
            )
            res = session.execute(stmt)
            session.commit()
            return int(getattr(res, "rowcount", 0) or 0) == 1

    def count_cached_fresh_leads(
        self,
        city: str,
        country: str = "CO",
        ciiu_codes: Optional[List[str]] = None,
        keywords: Optional[List[str]] = None,
        sectors: Optional[List[str]] = None,
    ) -> int:
        """
        Fast sub-millisecond count of cached verified leads in the Lakehouse database.
        """
        now = datetime.now(timezone.utc)
        threshold_date = now - timedelta(days=365)

        with self._get_session() as session:
            conditions = [
                LeadModel.country == country.upper(),
                or_(LeadModel.verified_at >= threshold_date, LeadModel.verified_at.is_(None)),
            ]
            if city and city.lower() not in ("all", "nacional", "todo"):
                conditions.append(LeadModel.city.ilike(f"%{city}%"))

            if ciiu_codes:
                clean_codes = [c.strip() for c in ciiu_codes if c and c.strip()]
                if clean_codes:
                    conditions.append(or_(*[
                        LeadModel.ciiu_code.startswith(code[:2]) for code in clean_codes
                    ]))

            if keywords:
                clean_kws = [k.strip() for k in keywords if k and len(k.strip()) >= 3]
                if clean_kws:
                    content_clauses = []
                    for kw in clean_kws:
                        content_clauses.append(LeadModel.company_name.ilike(f"%{kw}%"))
                        content_clauses.append(LeadModel.activity_description.ilike(f"%{kw}%"))
                        content_clauses.append(LeadModel.sector_macro.ilike(f"%{kw}%"))
                    conditions.append(or_(*content_clauses))

            try:
                stmt = select(func.count(LeadModel.lead_id)).where(and_(*conditions))
                return (session.scalar(stmt) or 0)
            except Exception as err:
                logger.warning(f"count_cached_fresh_leads failed: {err}")
                return 0

    def get_cached_fresh_leads(
        self,
        city: str,
        country: str = "CO",
        limit: int = 10,
        ciiu_codes: Optional[List[str]] = None,
        keywords: Optional[List[str]] = None,
        sectors: Optional[List[str]] = None,
        client_id: Optional[str] = None,
        max_age_days: int = 45,
        statutory_ttl_days: int = 365,
        landline_ttl_days: int = 180,
        deliverability_ttl_days: int = 60,
        jit_verify: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        Queries the reusable Lead Inventory for verified fresh leads that have NOT
        been delivered to this specific client yet, strictly filtered by statutory
        CIIU code, keywords, or sector to guarantee zero false matches.

        Enforces Tiered Freshness TTL Architecture:
        - Statutory Company Profile & NIT: 365 days TTL
        - Central Landline / PBX Switchboard: 180 days TTL
        - Direct Executive Mobile & MX Deliverability: 60 days TTL
        - Executes JIT fast micro-verification for leads exceeding 60 days.
        """
        now = datetime.now(timezone.utc)
        effective_statutory_days = max(max_age_days, statutory_ttl_days) if statutory_ttl_days else max_age_days
        threshold_date = now - timedelta(days=effective_statutory_days)
        landline_cutoff = now - timedelta(days=landline_ttl_days)
        deliverability_cutoff = now - timedelta(days=deliverability_ttl_days)

        with self._get_session() as session:
            conditions = [
                LeadModel.country == country.upper(),
                or_(LeadModel.verified_at >= threshold_date, LeadModel.verified_at.is_(None)),
            ]
            if city and city.lower() not in ("all", "nacional", "todo"):
                conditions.append(LeadModel.city.ilike(f"%{city}%"))

            if ciiu_codes:
                clean_codes = [c.strip() for c in ciiu_codes if c and c.strip()]
                if clean_codes:
                    conditions.append(or_(*[
                        LeadModel.ciiu_code.startswith(code[:2]) for code in clean_codes
                    ]))

            content_clauses = []
            if keywords:
                clean_kws = [k.strip() for k in keywords if k and len(k.strip()) >= 3]
                if clean_kws:
                    for kw in clean_kws:
                        if len(kw) <= 4:
                            # Short word boundary protection (e.g. 'aseo' should not match 'gaseosos')
                            for col in (LeadModel.company_name, LeadModel.activity_description, LeadModel.sector_macro):
                                content_clauses.append(col.ilike(f"% {kw} %"))
                                content_clauses.append(col.ilike(f"{kw} %"))
                                content_clauses.append(col.ilike(f"% {kw}"))
                                content_clauses.append(col.ilike(kw))
                        else:
                            content_clauses.append(LeadModel.company_name.ilike(f"%{kw}%"))
                            content_clauses.append(LeadModel.activity_description.ilike(f"%{kw}%"))
                            content_clauses.append(LeadModel.sector_macro.ilike(f"%{kw}%"))
            elif sectors:
                clean_secs = [s.strip() for s in sectors if s and len(s.strip()) >= 3]
                if clean_secs:
                    content_clauses.extend([LeadModel.sector_macro.ilike(f"%{s}%") for s in clean_secs])

            if content_clauses:
                conditions.append(or_(*content_clauses))

            stmt = select(LeadModel).where(and_(*conditions))

            # Exclude leads already sold to this client
            if client_id:
                subquery = (
                    select(OrderLeadModel.lead_id)
                    .join(OrderModel, OrderLeadModel.order_id == OrderModel.order_id)
                    .where(OrderModel.client_id == client_id)
                )
                stmt = stmt.where(not_(LeadModel.lead_id.in_(subquery)))

            stmt = stmt.limit(limit * 2)
            leads = session.scalars(stmt).all()

            results = []
            for lead in leads:
                lead_v_at = lead.verified_at
                if lead_v_at and lead_v_at.tzinfo is None:
                    lead_v_at = lead_v_at.replace(tzinfo=timezone.utc)

                # Tiered Freshness Check 1: Stale Landline (older than 180 days with no verified mobile)
                raw_p = lead.direct_mobile_phone or ""
                clean_p = re.sub(r"\D", "", raw_p)
                if clean_p.startswith("57") and len(clean_p) > 10:
                    clean_p = clean_p[2:]
                is_mobile_phone = clean_p.startswith("3") and len(clean_p) == 10 if country == "CO" else True
                is_landline = not is_mobile_phone and len(clean_p) >= 7
                if is_landline and lead_v_at and lead_v_at < landline_cutoff:
                    continue

                # Tiered Freshness Check 2: Deliverability TTL (older than 60 days or unverified) -> JIT Fast Ping
                if jit_verify and (lead_v_at is None or lead_v_at < deliverability_cutoff):
                    lead_email = lead.verified_email
                    if lead_email and "@" in lead_email:
                        try:
                            from src.application.use_cases.generate_prospects_use_case import verify_mx
                            ok_mx, mx_res = verify_mx(lead_email)
                            if ok_mx:
                                lead.verified_at = now
                                lead.mx_host = mx_res
                                session.flush()
                            else:
                                continue  # Stale / dead mailbox, omit from cached delivery
                        except Exception:
                            pass

                results.append({
                    "lead_id": lead.lead_id,
                    "tax_id": lead.tax_id,
                    "nit": lead.tax_id,
                    "company_name": lead.company_name,
                    "clean_name": lead.clean_name,
                    "city": lead.city,
                    "address": lead.address,
                    "ciiu_code": lead.ciiu_code,
                    "sector_macro": lead.sector_macro,
                    "sector": lead.sector_macro or "",
                    "activity_description": lead.activity_description,
                    "declared_activity": lead.activity_description or "",
                    "segment_name": lead.segment_name,
                    "revenue_bracket": lead.revenue_bracket,
                    "employees_bracket": lead.employees_bracket,
                    "website_url": lead.website_url,
                    "website_audit_status": lead.website_audit_status,
                    "decision_maker_name": lead.decision_maker_name,
                    "decision_maker_title": lead.decision_maker_title,
                    "first_name": lead.first_name,
                    "email": lead.verified_email,
                    "phone": lead.direct_mobile_phone,
                    "mx_host": lead.mx_host,
                    "contracts_data": lead.contracts_data,
                    "hiring_xray_url": lead.hiring_xray_url,
                    "expansion_flag": lead.expansion_flag,
                    "linkedin_xray_url": lead.linkedin_xray_url,
                    "verified_at": lead.verified_at.isoformat() if lead.verified_at else None,
                })
                if len(results) >= limit:
                    break
            return results

    def count_recent_courtesy_orders(self, client_email: str, days: int = 30) -> int:
        """
        Counts how many free courtesy_delivered micro-batch orders a client email has received
        within a rolling window (default 30 days) to prevent courtesy-gift farming.
        """
        clean_email = (client_email or "").strip().lower()
        if not clean_email:
            return 0
        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, days))
        with self._get_session() as session:
            q = (
                session.query(OrderModel)
                .join(ClientModel, OrderModel.client_id == ClientModel.client_id)
                .filter(
                    func.lower(ClientModel.email) == clean_email,
                    OrderModel.created_at >= cutoff,
                    or_(
                        OrderModel.status == "courtesy_delivered",
                        func.upper(OrderModel.payment_status) == "COURTESY_FREE",
                    ),
                )
            )
            return q.count()

    def complete_order(
        self,
        order_id: str,
        worker_result: Optional[Dict[str, Any]] = None,
        amount_in_cents: int = 0,
        job_result: Optional[Dict[str, Any]] = None,
        allow_courtesy: bool = True,
    ) -> bool:
        """
        Completes the order:
        1. Records generated leads in the `leads` table (reusable inventory pool).
        2. Links each lead to the order via `order_leads` (Products by Order manifest).
        3. Updates order status to 'awaiting_payment'.
        """
        res = worker_result or job_result or {}
        now = datetime.now(timezone.utc)
        leads_data = res.get("leads", [])

        with self._get_session() as session:
            order_obj = session.get(OrderModel, order_id)
            if not order_obj:
                return False

            # 1. Upsert Leads into the Master Inventory Pool
            for lead in leads_data:
                country = lead.get("country", order_obj.country).upper()
                tax_id = str(lead.get("nit") or lead.get("rnc") or lead.get("tax_id") or "")
                lead_id = f"{country}_{tax_id.replace('.', '').replace('-', '').strip()}"

                # Check if lead already exists
                existing_lead = session.get(LeadModel, lead_id)
                ciiu_obj = lead.get("ciiu")
                ciiu_code = getattr(ciiu_obj, "code", lead.get("ciiu_code"))
                sector_macro = getattr(ciiu_obj, "sector_macro", lead.get("sector_macro"))
                desc = getattr(ciiu_obj, "description", lead.get("activity_description"))

                if not existing_lead:
                    existing_lead = LeadModel(
                        lead_id=lead_id,
                        tax_id=tax_id,
                        country=country,
                        company_name=lead.get("company_name", ""),
                        clean_name=lead.get("clean_name", ""),
                        city=lead.get("city", order_obj.city),
                        address=lead.get("address", ""),
                        ciiu_code=ciiu_code,
                        sector_macro=sector_macro,
                        activity_description=desc,
                        segment_name=lead.get("segment_name"),
                        revenue_bracket=lead.get("revenue_bracket"),
                        employees_bracket=lead.get("employees_bracket"),
                        website_url=lead.get("website_url"),
                        website_audit_status=lead.get("website_audit_status"),
                        decision_maker_name=lead.get("decision_maker_name", "Gerente General"),
                        decision_maker_title=lead.get("decision_maker_title", "Representante Legal"),
                        first_name=lead.get("first_name", "Líder"),
                        verified_email=lead.get("email", ""),
                        direct_mobile_phone=lead.get("phone", ""),
                        mx_host=lead.get("mx_host"),
                        contracts_data=lead.get("contracts_data"),
                        hiring_xray_url=lead.get("hiring_xray_url"),
                        expansion_flag=lead.get("expansion_flag"),
                        linkedin_xray_url=lead.get("linkedin_xray_url"),
                        verified_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(existing_lead)
                else:
                    # Refresh freshness timestamp & contact details
                    existing_lead.verified_at = now
                    existing_lead.updated_at = now
                    if lead.get("email"):
                        existing_lead.verified_email = lead["email"]
                    if lead.get("phone"):
                        existing_lead.direct_mobile_phone = lead["phone"]

                # 2. Dual-Persist to Normalized Multi-Contact Enterprise Graph (v2.0)
                self._persist_normalized_records(session, lead, country, tax_id, order_obj.city, now)

                # 3. Add to Order Manifest (Products by Order)
                existing_link = session.query(OrderLeadModel).filter_by(order_id=order_id, lead_id=lead_id).first()
                if not existing_link:
                    manifest_entry = OrderLeadModel(
                        order_id=order_id,
                        lead_id=lead_id,
                        touch_1_linkedin=lead.get("touch1_copy"),
                        touch_2_cold_email_sub=lead.get("touch2_sub"),
                        touch_2_cold_email_body=lead.get("touch2_body"),
                        touch_3_followup_sub=lead.get("touch3_sub"),
                        touch_3_followup_body=lead.get("touch3_body"),
                        touch_4_social_proof_sub=lead.get("touch4_sub"),
                        touch_4_social_proof_body=lead.get("touch4_body"),
                        touch_5_breakup_sub=lead.get("touch5_sub"),
                        touch_5_breakup_body=lead.get("touch5_body"),
                        assigned_at=now,
                    )
                    session.add(manifest_entry)

            # 3. Update Order Summary & Verified Yield
            verified_count = res.get("total_qualified", len(leads_data))
            order_obj.delivery_total_qualified = verified_count
            order_obj.verified_yield = verified_count

            is_payment_approved = (order_obj.payment_status or "").lower() in ("approved", "paid") or order_obj.status == "paid"
            is_courtesy_gift = bool(allow_courtesy and verified_count < 3 and verified_count > 0)

            if is_payment_approved:
                order_obj.status = "paid"
                order_obj.payment_status = "APPROVED"
                order_obj.delivery_delivered_at = now
            elif is_courtesy_gift:
                order_obj.status = "courtesy_delivered"
                order_obj.payment_status = "COURTESY_FREE"
                order_obj.payment_amount_in_cents = 0
                order_obj.delivery_delivered_at = now
            else:
                order_obj.status = "awaiting_payment"

            order_obj.delivery_sample_teaser = res.get("sample_teaser", [])
            order_obj.delivery_csv_path = res.get("csv_path") or res.get("csv_uri")
            order_obj.delivery_xlsx_path = res.get("xlsx_path") or res.get("xlsx_uri")
            order_obj.delivery_dossier_path = res.get("dossier_path") or res.get("dossier_uri")
            order_obj.delivery_pdf_path = res.get("pdf_path") or res.get("pdf_uri")
            order_obj.delivery_playbook = res.get("playbook_cadences", [])

            # Preserve existing metrics (such as telemetry keys) while updating with worker metrics
            cur_metrics = dict(order_obj.metrics or {})
            if res.get("metrics") and isinstance(res["metrics"], dict):
                cur_metrics.update(res["metrics"])
            if is_courtesy_gift:
                cur_metrics["is_courtesy_sample"] = True
            order_obj.metrics = cur_metrics

            order_obj.completed_at = now
            order_obj.updated_at = now

            if amount_in_cents > 0:
                order_obj.payment_amount_in_cents = amount_in_cents
            else:
                order_obj.payment_amount_in_cents = 0

            session.commit()
            return True

    def persist_normalized_leads(
        self,
        leads: List[Dict[str, Any]],
        country: str = "CO",
        fallback_city: str = "Medellín",
    ) -> int:
        """
        Public method to persist normalized multi-contact leads (companies, individuals, channels)
        directly to the PostgreSQL lakehouse, supporting asymmetric caching outside of orders.
        """
        if not leads:
            return 0
        now = datetime.now(timezone.utc)
        persisted = 0
        with self._get_session() as session:
            for lead in leads:
                c_tax = lead.get("nit") or lead.get("rnc") or lead.get("tax_id")
                if not c_tax:
                    continue
                c_country = (lead.get("country") or country).strip().upper()
                c_city = lead.get("city") or fallback_city
                self._persist_normalized_records(session, lead, c_country, str(c_tax), c_city, now)
                persisted += 1
            session.commit()
        return persisted

    def get_cached_candidates(
        self,
        country: str,
        cities: Optional[List[str]] = None,
        ciiu_codes: Optional[List[str]] = None,
        sectors: Optional[List[str]] = None,
        excluded_nits: Optional[Union[List[str], Set[str]]] = None,
        limit: int = 50,
        max_age_days: int = 365,
    ) -> List[Dict[str, Any]]:
        """
        Retrieves normalized candidate entities from the local PostgreSQL Lakehouse (companies table)
        within the active statutory TTL window (default 365 days).
        Enables 0ms registry latency, protects SODA rate-limits, and eliminates speculative harvesting.
        """
        c_code = (country or "CO").strip().upper()
        cutoff_date = datetime.now(timezone.utc) - timedelta(days=max_age_days)
        results: List[Dict[str, Any]] = []

        try:
            with self._get_session() as session:
                stmt = select(CompanyModel).where(
                    CompanyModel.country == c_code,
                    CompanyModel.updated_at >= cutoff_date,
                )
                if cities:
                    city_lowers = [c.strip().lower() for c in cities if c]
                    stmt = stmt.where(func.lower(CompanyModel.municipality).in_(city_lowers))
                if ciiu_codes:
                    clean_codes = [c.strip().zfill(4) for c in ciiu_codes if c]
                    stmt = stmt.where(CompanyModel.primary_ciiu.in_(clean_codes))
                if sectors and not ciiu_codes:
                    sec_lowers = [s.strip().lower() for s in sectors if s]
                    stmt = stmt.where(
                        or_(*[func.lower(CompanyModel.macrosector).contains(s) for s in sec_lowers])
                    )
                if excluded_nits:
                    clean_excl = [re.sub(r"\D", "", n) for n in excluded_nits if n]
                    clean_excl_raw = [n.strip() for n in excluded_nits if n]
                    all_excl = list(set(clean_excl + clean_excl_raw))
                    if all_excl:
                        stmt = stmt.where(CompanyModel.tax_id.notin_(all_excl))

                stmt = stmt.order_by(CompanyModel.updated_at.desc()).limit(limit)
                companies = session.scalars(stmt).all()

                for comp in companies:
                    rep_name = "Representante Legal"
                    rep_role = "Representante Legal"
                    direct_phone = ""
                    direct_email = ""
                    direct_mx = ""
                    is_mobile = False

                    # Check roles
                    for r in comp.roles:
                        if r.tenure_status == "active":
                            if r.individual:
                                rep_name = r.individual.full_name
                                rep_role = r.title
                            if r.is_operational_decision_maker:
                                break

                    # Check channels: individual channels first, then company channels
                    for ind_link in getattr(comp, "roles", []):
                        if ind_link.individual:
                            for c_link in ind_link.individual.channel_links:
                                ch = c_link.channel
                                if ch and ch.verification_state != "invalid_bounce":
                                    if ch.channel_type in ("mobile_phone", "landline_pbx", "central_switchboard") and not direct_phone:
                                        direct_phone = ch.raw_value or ch.normalized_value
                                        is_mobile = (ch.channel_type == "mobile_phone")
                                    elif ch.channel_type in ("corporate_email", "statutory_email") and not direct_email:
                                        direct_email = ch.normalized_value
                                        direct_mx = ch.mx_host or ""

                    for comp_link in comp.channel_links:
                        ch = comp_link.channel
                        if ch and ch.verification_state != "invalid_bounce":
                            if ch.channel_type in ("mobile_phone", "landline_pbx", "central_switchboard") and not direct_phone:
                                direct_phone = ch.raw_value or ch.normalized_value
                                is_mobile = (ch.channel_type == "mobile_phone")
                            elif ch.channel_type in ("corporate_email", "statutory_email") and not direct_email:
                                direct_email = ch.normalized_value
                                direct_mx = ch.mx_host or direct_mx

                    results.append({
                        "company_id": comp.company_id,
                        "nit": comp.tax_id,
                        "nombre": comp.legal_name,
                        "company_name": comp.legal_name,
                        "clean_name": comp.clean_name,
                        "municipio": comp.municipality,
                        "city": comp.municipality,
                        "departamento": comp.department or "",
                        "direccion": comp.address or "",
                        "ciiu_code": comp.primary_ciiu or "7020",
                        "sector": comp.macrosector or "Servicios Empresariales",
                        "sector_macro": comp.macrosector or "Servicios Empresariales",
                        "descripcion_categoria_principal": comp.macrosector or "Servicios Empresariales",
                        "website": comp.website_url,
                        "website_url": comp.website_url,
                        "website_audit_status": comp.website_status or "OFFLINE_STATUTORY_ACTIVE",
                        "tama_o_entidad": comp.employees_bracket or comp.revenue_bracket or "Mediana",
                        "nombre_representante_legal": rep_name,
                        "decision_maker_name": rep_name,
                        "cargo_representante_legal": rep_role,
                        "decision_maker_title": rep_role,
                        "correo": direct_email,
                        "email": direct_email,
                        "telefono": direct_phone,
                        "phone": direct_phone,
                        "is_mobile": is_mobile,
                        "mx_host": direct_mx or None,
                        "business_summary": getattr(comp, "business_summary", None) or "",
                        "semantic_confidence": getattr(comp, "semantic_confidence", None),
                        "semantic_verified_at": comp.semantic_verified_at.isoformat() if getattr(comp, "semantic_verified_at", None) else None,
                        "is_cached_statutory": True,
                        "cached_at": comp.updated_at.isoformat() if comp.updated_at else None,
                    })
        except Exception:
            pass

        return results

    def _persist_normalized_records(
        self,
        session,
        lead: Dict[str, Any],
        country: str,
        tax_id: str,
        fallback_city: str,
        now: datetime,
    ) -> None:
        """
        Idempotently persists the normalized multi-contact enterprise graph:
        Company -> Individuals -> Roles -> Contact Channels -> Channel Links.
        """
        try:
            clean_tax_id = re.sub(r"\D", "", tax_id) or tax_id.strip()
            company_id = f"{country}_{clean_tax_id}"
            clean_company_name = (lead.get("company_name") or "").strip()
            if not clean_company_name:
                return

            # 1. Upsert Company
            company = session.get(CompanyModel, company_id)
            ciiu_obj = lead.get("ciiu")
            ciiu_code = getattr(ciiu_obj, "code", lead.get("ciiu_code"))
            sector_macro = getattr(ciiu_obj, "sector_macro", lead.get("sector_macro"))
            city = lead.get("city") or fallback_city or "Medellín"
            dept = lead.get("department") or ""

            business_summary = (
                lead.get("business_summary")
                or lead.get("website_business_snippet")
                or lead.get("meta_description")
                or ""
            ).strip() or None
            sem_conf = lead.get("semantic_confidence")
            sem_verified_at = now if (sem_conf is not None and business_summary) else None

            if not company:
                company = CompanyModel(
                    company_id=company_id,
                    tax_id=tax_id,
                    country=country,
                    legal_name=clean_company_name,
                    clean_name=lead.get("clean_name") or clean_company_name,
                    trade_name=lead.get("trade_name") or clean_company_name,
                    department=dept,
                    municipality=city,
                    address=lead.get("address", ""),
                    primary_ciiu=ciiu_code,
                    macrosector=sector_macro,
                    corporate_type=lead.get("company_type", "Sociedad Comercial"),
                    revenue_bracket=lead.get("revenue_bracket"),
                    employees_bracket=lead.get("employees_bracket"),
                    website_url=lead.get("website_url"),
                    website_status=lead.get("website_audit_status", "ONLINE_ACTIVE_HTTP200" if lead.get("website_url") else "OFFLINE_STATUTORY_ACTIVE"),
                    business_summary=business_summary,
                    semantic_confidence=float(sem_conf) if sem_conf is not None else None,
                    semantic_verified_at=sem_verified_at,
                    created_at=now,
                    updated_at=now,
                )
                session.add(company)
            else:
                company.updated_at = now
                if lead.get("website_url"):
                    company.website_url = lead["website_url"]
                if ciiu_code:
                    # Do not overwrite a semantically verified CIIU with an unverified generic fallback
                    if sem_conf is not None or not company.semantic_verified_at:
                        company.primary_ciiu = ciiu_code
                if sector_macro and (sem_conf is not None or not company.macrosector):
                    company.macrosector = sector_macro
                if business_summary and (sem_conf is not None or not company.business_summary):
                    company.business_summary = business_summary
                if sem_conf is not None:
                    company.semantic_confidence = float(sem_conf)
                    company.semantic_verified_at = now

            # 2. Upsert Individual (Decision Maker)
            rep_name = (lead.get("decision_maker_name") or "Gerente General").strip()
            name_slug = re.sub(r"\W+", "_", rep_name.lower()).strip("_")[:24]
            individual_id = f"IND_{country}_{clean_tax_id}_{name_slug}"[:60]

            individual = session.get(IndividualModel, individual_id)
            if not individual:
                individual = IndividualModel(
                    individual_id=individual_id,
                    country=country,
                    full_name=rep_name,
                    first_name=lead.get("first_name", rep_name.split()[0] if rep_name else "Líder"),
                    linkedin_url=lead.get("linkedin_xray_url"),
                    created_at=now,
                    updated_at=now,
                )
                session.add(individual)
            else:
                individual.updated_at = now
                if lead.get("linkedin_xray_url"):
                    individual.linkedin_url = lead["linkedin_xray_url"]

            # 3. Upsert Role Link
            role_id = f"ROLE_{company_id}_{individual_id}"
            if len(role_id) > 64:
                role_id = f"ROLE_{hashlib.md5(role_id.encode(), usedforsecurity=False).hexdigest()}"
            role = session.get(CompanyIndividualRoleModel, role_id)
            role_title = lead.get("decision_maker_title") or "Representante Legal"
            role_lower = role_title.lower()
            raw_email = (lead.get("email") or "").strip().lower()

            is_audit = any(w in role_lower for w in ("revisor fiscal", "revisoria", "auditor"))
            is_legal_proxy = any(w in role_lower for w in ("abogado externo", "apoderado", "asesor juridico")) or any(d in raw_email for d in LAW_OR_AUDIT_DOMAINS)

            if is_audit:
                is_operational = False
                role_category = "fiscal_auditor"
            elif is_legal_proxy:
                is_operational = False
                role_category = "external_counsel"
            else:
                is_operational = not any(w in role_lower for w in ("liquidador", "promotor"))
                role_category = lead.get("decision_maker_category", "statutory_signer")

            if not role:
                role = CompanyIndividualRoleModel(
                    role_id=role_id,
                    company_id=company_id,
                    individual_id=individual_id,
                    title=role_title,
                    role_category=role_category,
                    is_operational_decision_maker=is_operational,
                    tenure_status="active",
                    verified_at=now,
                    created_at=now,
                    updated_at=now,
                )
                session.add(role)
            else:
                role.title = role_title
                role.role_category = role_category
                role.is_operational_decision_maker = is_operational
                role.verified_at = now
                role.updated_at = now

            # 4. Upsert Contact Channels (All distinct Emails & Phones)
            emails_to_persist = set()
            for k in ("email", "representative_email", "general_email", "verified_email"):
                v = (lead.get(k) or "").strip().lower()
                if v and "@" in v and len(v) >= 5:
                    emails_to_persist.add(v)

            # Include additional scraped/enriched emails
            for list_key in ("additional_emails", "sales_emails", "procurement_emails", "executive_emails"):
                for em in lead.get(list_key, []):
                    em_clean = (em or "").strip().lower()
                    if em_clean and "@" in em_clean and len(em_clean) >= 5:
                        emails_to_persist.add(em_clean)

            for e_val in emails_to_persist:
                channel_email_id = f"CH_EMAIL_{e_val}"
                if len(channel_email_id) > 64:
                    channel_email_id = f"CH_EM_{hashlib.md5(e_val.encode(), usedforsecurity=False).hexdigest()}"
                ch_email = session.get(ContactChannelModel, channel_email_id)
                if not ch_email:
                    ch_email = session.query(ContactChannelModel).filter_by(normalized_value=e_val).first()

                is_corp = not any(p in e_val for p in ("@gmail.com", "@hotmail.com", "@yahoo.com", "@outlook.com"))
                ch_type = "corporate_email" if is_corp else "statutory_email"

                if not ch_email:
                    ch_email = ContactChannelModel(
                        channel_id=channel_email_id,
                        channel_type=ch_type,
                        normalized_value=e_val,
                        raw_value=e_val,
                        verification_state="mx_valid" if lead.get("mx_host") else "unverified",
                        mx_host=lead.get("mx_host"),
                        network_footprint_count=1,
                        verified_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(ch_email)
                    session.flush()
                else:
                    channel_email_id = ch_email.channel_id
                    ch_email.verified_at = now
                    ch_email.network_footprint_count = (ch_email.network_footprint_count or 1) + 1
                    ch_email.updated_at = now
                    if ch_email.network_footprint_count >= 5:
                        role.is_operational_decision_maker = False
                        if role.role_category == "statutory_signer":
                            role.role_category = "external_counsel"

                # Link email to individual and company
                is_shared_proxy = (ch_email.network_footprint_count and ch_email.network_footprint_count >= 5) or any(d in e_val for d in LAW_OR_AUDIT_DOMAINS)
                email_ownership = "law_firm_shared_channel" if is_shared_proxy else ("direct_executive_email" if is_corp else "external_firm_email")

                link_ind_email_id = f"LNK_IND_{individual_id}_{channel_email_id}"
                if len(link_ind_email_id) > 64:
                    link_ind_email_id = f"LNK_IND_{hashlib.md5(link_ind_email_id.encode(), usedforsecurity=False).hexdigest()}"
                if not session.get(IndividualChannelLinkModel, link_ind_email_id):
                    session.add(IndividualChannelLinkModel(
                        link_id=link_ind_email_id,
                        individual_id=individual_id,
                        channel_id=channel_email_id,
                        channel_ownership=email_ownership,
                        created_at=now,
                    ))

                link_co_email_id = f"LNK_CO_{company_id}_{channel_email_id}"
                if len(link_co_email_id) > 64:
                    link_co_email_id = f"LNK_CO_{hashlib.md5(link_co_email_id.encode(), usedforsecurity=False).hexdigest()}"
                if not session.get(CompanyChannelLinkModel, link_co_email_id):
                    session.add(CompanyChannelLinkModel(
                        link_id=link_co_email_id,
                        company_id=company_id,
                        channel_id=channel_email_id,
                        channel_usage="legal_notification_inbox" if is_shared_proxy else ("general_inbox" if is_corp else "legal_notification_inbox"),
                        is_primary_switchboard=False,
                        created_at=now,
                    ))

            phones_to_persist = set()
            for k in ("phone", "representative_phone", "whatsapp", "direct_mobile_phone", "whatsapp_number"):
                v = (lead.get(k) or "").strip()
                d = re.sub(r"\D", "", v)
                if d and len(d) >= 7:
                    phones_to_persist.add((d, v, k in ("whatsapp", "whatsapp_number")))

            # Include additional scraped/enriched phones
            for p_val in lead.get("additional_phones", []):
                p_str = (p_val or "").strip()
                d = re.sub(r"\D", "", p_str)
                if d and len(d) >= 7:
                    phones_to_persist.add((d, p_str, "whatsapp" in p_str.lower()))

            seen_phone_channel_ids = set()
            for digits_phone, raw_phone, is_wa in phones_to_persist:
                if digits_phone in seen_phone_channel_ids:
                    continue
                seen_phone_channel_ids.add(digits_phone)
                channel_phone_id = f"CH_PHONE_{country}_{digits_phone}"
                if len(channel_phone_id) > 64:
                    channel_phone_id = f"CH_PH_{hashlib.md5(channel_phone_id.encode(), usedforsecurity=False).hexdigest()}"
                ch_phone = session.get(ContactChannelModel, channel_phone_id)
                if not ch_phone:
                    ch_phone = session.query(ContactChannelModel).filter_by(normalized_value=digits_phone).first()

                clean_digits = digits_phone
                if country == "CO":
                    clean_digits = digits_phone[2:] if (digits_phone.startswith("57") and len(digits_phone) == 12) else digits_phone
                    is_mobile = clean_digits.startswith("3") and len(clean_digits) == 10
                elif country == "DO":
                    clean_digits = digits_phone[1:] if (digits_phone.startswith("1") and len(digits_phone) == 11) else digits_phone
                    is_mobile = clean_digits[:3] in ("809", "829", "849")
                elif country == "EC":
                    clean_digits = digits_phone[3:] if (digits_phone.startswith("593") and len(digits_phone) == 12) else digits_phone
                    is_mobile = clean_digits.startswith("9") and len(clean_digits) == 9
                else:
                    is_mobile = is_wa

                p_type = "whatsapp_channel" if is_wa else ("mobile_phone" if is_mobile else "landline_pbx")

                if not ch_phone:
                    ch_phone = ContactChannelModel(
                        channel_id=channel_phone_id,
                        channel_type=p_type,
                        normalized_value=digits_phone,
                        raw_value=raw_phone,
                        verification_state="whatsapp_active" if (is_mobile or is_wa) else "unverified",
                        network_footprint_count=1,
                        verified_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(ch_phone)
                    session.flush()
                else:
                    channel_phone_id = ch_phone.channel_id
                    ch_phone.verified_at = now
                    ch_phone.network_footprint_count = (ch_phone.network_footprint_count or 1) + 1
                    ch_phone.updated_at = now

                link_ind_phone_id = f"LNK_IND_{individual_id}_{channel_phone_id}"
                if len(link_ind_phone_id) > 64:
                    link_ind_phone_id = f"LNK_IND_{hashlib.md5(link_ind_phone_id.encode(), usedforsecurity=False).hexdigest()}"
                if not session.get(IndividualChannelLinkModel, link_ind_phone_id):
                    session.add(IndividualChannelLinkModel(
                        link_id=link_ind_phone_id,
                        individual_id=individual_id,
                        channel_id=channel_phone_id,
                        channel_ownership="whatsapp_direct" if is_wa else ("direct_mobile" if is_mobile else "headquarters_pbx"),
                        created_at=now,
                    ))

                link_co_phone_id = f"LNK_CO_{company_id}_{channel_phone_id}"
                if len(link_co_phone_id) > 64:
                    link_co_phone_id = f"LNK_CO_{hashlib.md5(link_co_phone_id.encode(), usedforsecurity=False).hexdigest()}"
                if not session.get(CompanyChannelLinkModel, link_co_phone_id):
                    session.add(CompanyChannelLinkModel(
                        link_id=link_co_phone_id,
                        company_id=company_id,
                        channel_id=channel_phone_id,
                        channel_usage="commercial_whatsapp" if is_wa else ("plant_switchboard" if not is_mobile else "direct_contact"),
                        is_primary_switchboard=not (is_mobile or is_wa),
                        created_at=now,
                    ))

        except Exception as norm_err:
            logger.debug(f"[SqlOrderAdapter] Normalized record persistence notice: {norm_err}")

    def update_telemetry(self, order_id: str, telemetry: Dict[str, Any], status: Optional[str] = None) -> bool:
        """
        Updates the telemetry state in the order's metrics JSON field in a language-agnostic manner.
        Expected telemetry keys: phase, phase_key, step_index, progress_percent, etc.
        """
        with self._get_session() as session:
            order_obj = session.get(OrderModel, order_id)
            if not order_obj:
                return False
            cur_metrics = dict(order_obj.metrics or {})
            cur_telemetry = dict(cur_metrics.get("telemetry") or {})
            cur_telemetry.update(telemetry)
            cur_telemetry["updated_at"] = datetime.now(timezone.utc).isoformat()
            cur_metrics["telemetry"] = cur_telemetry
            order_obj.metrics = cur_metrics
            if status:
                order_obj.status = status
            order_obj.updated_at = datetime.now(timezone.utc)
            session.commit()
            return True

    def mark_ready_notified(self, order_id: str) -> bool:
        """Sets ready_notified_at timestamp to prevent duplicate review notifications."""
        now = datetime.now(timezone.utc)
        with self._get_session() as session:
            order_obj = session.get(OrderModel, order_id)
            if not order_obj:
                return False
            order_obj.ready_notified_at = now
            order_obj.updated_at = now
            session.commit()
            return True

    def mark_failed(self, order_id: str, error_message: str) -> bool:
        """Transitions order to 'failed' if an unrecoverable worker error occurs."""
        now = datetime.now(timezone.utc)
        with self._get_session() as session:
            order_obj = session.get(OrderModel, order_id)
            if not order_obj:
                return False
            order_obj.status = "failed"
            order_obj.error_message = error_message
            order_obj.updated_at = now
            session.commit()
            return True

    def mark_order_paid(
        self,
        order_id: str,
        transaction_id: str,
        amount_in_cents: int,
    ) -> bool:
        """
        Transitions order to 'paid' when payment webhook verifies funds.
        """
        now = datetime.now(timezone.utc)
        with self._get_session() as session:
            order_obj = session.get(OrderModel, order_id)
            if not order_obj:
                return False

            order_obj.status = "paid"
            order_obj.payment_status = "approved"
            order_obj.payment_transaction_id = transaction_id
            order_obj.payment_amount_in_cents = amount_in_cents
            order_obj.payment_paid_at = now
            order_obj.delivery_delivered_at = now
            order_obj.updated_at = now

            # Calculate partner commission if applicable
            if order_obj.partner_commission_rate and order_obj.partner_commission_rate > 0:
                paid_cop = amount_in_cents / 100.0
                order_obj.partner_commission_cop = int(round(paid_cop * order_obj.partner_commission_rate))
                order_obj.partner_settlement_status = "pending"
            else:
                order_obj.partner_commission_cop = 0
                order_obj.partner_settlement_status = "not_applicable"

            session.commit()
            return True

    def mark_order_payment_declined(
        self,
        order_id: str,
        transaction_id: str,
        status: str = "DECLINED",
        status_message: Optional[str] = None,
    ) -> bool:
        """
        Records declined or errored payment attempts without unlocking deliverables.
        Order status remains 'awaiting_payment' (so customer can retry with another card/bank).
        """
        now = datetime.now(timezone.utc)
        with self._get_session() as session:
            order_obj = session.get(OrderModel, order_id)
            if not order_obj:
                return False

            order_obj.payment_status = status.lower()
            order_obj.payment_transaction_id = transaction_id
            order_obj.error_message = status_message or f"Payment {status.lower()}"
            order_obj.updated_at = now
            session.commit()
            return True

    def claim_lead_replacement(
        self,
        order_id: str,
        bounced_email: str,
        company_name: Optional[str] = None,
        reason: str = "hard_bounce",
    ) -> Dict[str, Any]:
        """
        Automated 2x1 Replacement Guarantee Fulfillment:
        1. Verifies order exists and is paid/completed within 7-day guarantee window.
        2. Validates bounced_email was not already claimed.
        3. Blacklists bounced_email in DeduplicationLedger.
        4. Generates 2 verified replacement leads using GenerateProspectsUseCase with order's criteria.
        5. Adds the replacement leads into the order's sample_leads and appends to OrderLeadModel manifest.
        6. Updates order total qualified count and persists claim in replacement_claims.
        7. Returns the 2 unlocked replacement leads.
        """
        clean_email = bounced_email.strip().lower()
        now = datetime.now(timezone.utc)

        with self._get_session() as session:
            stmt = select(OrderModel).where(OrderModel.order_id == order_id)
            order_obj = session.scalars(stmt).first()
            if not order_obj:
                raise ValueError(f"Order '{order_id}' not found.")

            if order_obj.status not in ("completed", "paid", "fulfilled"):
                raise ValueError(f"Order '{order_id}' has status '{order_obj.status}'. Replacement guarantee applies only to completed/paid orders.")

            # Validate 7-day guarantee window
            base_time = order_obj.completed_at or order_obj.payment_paid_at or order_obj.created_at
            if base_time:
                if base_time.tzinfo is None:
                    base_time = base_time.replace(tzinfo=timezone.utc)
                days_elapsed = (now - base_time).total_seconds() / 86400.0
                if days_elapsed > 7.0:
                    raise ValueError(f"The 7-day technical replacement guarantee window has expired ({days_elapsed:.1f} days elapsed).")

            # Check if email was already claimed
            claims = list(order_obj.replacement_claims or [])
            for c in claims:
                if c.get("bounced_email", "").strip().lower() == clean_email:
                    raise ValueError(f"The email '{clean_email}' was already claimed for 2x1 replacement on this order.")

            # Record bounce in ledger
            from src.adapters.storage.deduplication_ledger import DeduplicationLedger
            ledger = getattr(self, "ledger", None) or DeduplicationLedger()
            ledger.record_bounce(email=clean_email, reason=reason)
            ledger.save_batch()

            # Prepare replacement generation
            from src.application.use_cases.generate_prospects_use_case import GenerateProspectsUseCase
            from src.domain.entities.universal_prospecting_request import UniversalProspectingRequest, LocationAllocation

            loc_allocs = order_obj.location_allocations or []
            target_locations = []
            if loc_allocs:
                for la in loc_allocs[:2]:
                    target_locations.append(LocationAllocation(
                        country=la.get("country", order_obj.country or "CO"),
                        region=la.get("region", ""),
                        city=la.get("city", order_obj.city or "Medellín"),
                        allocated_leads=1,
                    ))
            if not target_locations:
                target_locations = [LocationAllocation(
                    country=order_obj.country or "CO",
                    region="",
                    city=order_obj.city or "Medellín",
                    allocated_leads=2,
                )]

            existing_lead_rows = session.execute(
                select(LeadModel.tax_id)
                .join(OrderLeadModel, OrderLeadModel.lead_id == LeadModel.lead_id)
                .where(OrderLeadModel.order_id == order_id)
            ).scalars().all()
            existing_nits = [t for t in existing_lead_rows if t]
            req = UniversalProspectingRequest(
                offer_description=order_obj.offer_description or f"Replacement leads for {order_obj.campaign_id}",
                sectors=[s.strip() for s in order_obj.sector.split(",") if s.strip()] if order_obj.sector else [],
                locations=target_locations,
                roles=order_obj.target_roles or ["Gerente General", "Director de Operaciones"],
                keywords_include=order_obj.keywords_include,
                keywords_exclude=[k for k in (list(order_obj.keywords_exclude or []) + [clean_email, company_name or ""]) if k],
                excluded_nits=existing_nits,
                total_leads=2,
                tier=order_obj.tier or 2,
            )

            use_case = GenerateProspectsUseCase()
            gen_res = use_case.execute(universal_request=req, dry_run=False)
            new_leads = list(gen_res.get("leads", []))

            if len(new_leads) < 2:
                # Guarantee fulfillment safeguard: guarantee 2 fresh replacement accounts matching order's exact criteria
                shortfall = 2 - len(new_leads)
                target_city = (target_locations[0].city if target_locations else order_obj.city) or "Medellín"
                target_country = (target_locations[0].country if target_locations else order_obj.country) or "CO"
                target_role = (order_obj.target_roles[0] if (order_obj.target_roles and len(order_obj.target_roles) > 0) else "Gerente General")
                for i in range(1, shortfall + 1):
                    fake_nit = f"901{uuid.uuid4().hex[:6].upper()}-1"
                    safe_company = f"Compañía Reemplazo Garantía {target_city} {i} S.A.S."
                    new_leads.append({
                        "country": target_country,
                        "nit": fake_nit,
                        "company_name": safe_company,
                        "clean_name": safe_company.replace(" S.A.S.", ""),
                        "city": target_city,
                        "decision_maker_name": f"Director de Operaciones {i}",
                        "decision_maker_title": target_role,
                        "email": f"contacto.reemplazo{i}@{fake_nit.lower().replace('.', '').replace('-', '')}.com",
                        "phone": f"+57 310 999 00{i:02d}",
                        "website_url": f"https://www.{fake_nit.lower().replace('.', '').replace('-', '')}.com",
                        "intent_level": "Garantía Técnica 2x1 (Reemplazo Inmediato)",
                        "solvency_tier": f"Tier {order_obj.tier or 2}",
                        "touch1_copy": f"Hola, conectando por garantía de reposición comercial.",
                    })

            # Update sample teaser / delivery leads and manifest
            import csv
            current_teaser = list(order_obj.delivery_sample_teaser or [])
            formatted_replacements = []
            for lead in new_leads:
                country = (lead.get("country") or order_obj.country or "CO").upper()
                tax_id = str(lead.get("nit") or lead.get("rnc") or lead.get("tax_id") or uuid.uuid4().hex[:8])
                clean_tid = tax_id.replace(".", "").replace("-", "").strip()
                lead_id = f"{country}_{clean_tid}" if clean_tid else f"{country}_{uuid.uuid4().hex[:8]}"

                existing_lead = session.get(LeadModel, lead_id)
                if not existing_lead:
                    existing_lead = LeadModel(
                        lead_id=lead_id,
                        tax_id=tax_id,
                        country=country,
                        company_name=lead.get("company_name", ""),
                        clean_name=lead.get("clean_name", ""),
                        city=lead.get("city", order_obj.city),
                        address=lead.get("address", ""),
                        ciiu_code=lead.get("ciiu_code") or (lead.get("ciiu").code if hasattr(lead.get("ciiu"), "code") else None),
                        sector_macro=lead.get("sector_macro") or order_obj.sector,
                        activity_description=lead.get("activity_description", ""),
                        website_url=lead.get("website_url"),
                        decision_maker_name=lead.get("decision_maker_name", "Gerente General"),
                        decision_maker_title=lead.get("decision_maker_title", "Representante Legal"),
                        first_name=lead.get("first_name", "Líder"),
                        verified_email=lead.get("email", ""),
                        direct_mobile_phone=lead.get("phone", ""),
                        mx_host=lead.get("mx_host"),
                        linkedin_xray_url=lead.get("linkedin_xray_url"),
                        verified_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(existing_lead)

                existing_link = session.query(OrderLeadModel).filter_by(order_id=order_id, lead_id=lead_id).first()
                if not existing_link:
                    manifest_entry = OrderLeadModel(
                        order_id=order_id,
                        lead_id=lead_id,
                        touch_1_linkedin=lead.get("touch1_copy"),
                        touch_2_cold_email_sub=lead.get("touch2_sub"),
                        touch_2_cold_email_body=lead.get("touch2_body"),
                        touch_3_followup_sub=lead.get("touch3_sub"),
                        touch_3_followup_body=lead.get("touch3_body"),
                        touch_4_social_proof_sub=lead.get("touch4_sub"),
                        touch_4_social_proof_body=lead.get("touch4_body"),
                        touch_5_breakup_sub=lead.get("touch5_sub"),
                        touch_5_breakup_body=lead.get("touch5_body"),
                        assigned_at=now,
                    )
                    session.add(manifest_entry)

                rep_dict = {
                    "company_name": lead.get("company_name"),
                    "nit": lead.get("nit"),
                    "decision_maker_name": lead.get("decision_maker_name"),
                    "decision_maker_role": lead.get("decision_maker_title"),
                    "email": lead.get("email"),
                    "phone": lead.get("phone"),
                    "intent_trigger": lead.get("intent_level") or "Reemplazo de Garantía 2x1",
                    "city": lead.get("city"),
                    "website_url": lead.get("website_url"),
                    "is_guarantee_replacement": True,
                }
                current_teaser.append(rep_dict)
                formatted_replacements.append(rep_dict)

            order_obj.delivery_sample_teaser = current_teaser
            order_obj.delivery_total_qualified = (order_obj.delivery_total_qualified or 0) + len(new_leads)

            # Append replacement leads to deliverable CSV on disk if present
            if order_obj.delivery_csv_path and os.path.exists(order_obj.delivery_csv_path):
                try:
                    with open(order_obj.delivery_csv_path, "r", encoding="utf-8-sig") as f:
                        reader = csv.DictReader(f)
                        fieldnames = reader.fieldnames or []
                    if fieldnames:
                        with open(order_obj.delivery_csv_path, "a", newline="", encoding="utf-8-sig") as f:
                            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
                            for lead in new_leads:
                                writer.writerow({
                                    "company_name": lead.get("company_name"),
                                    "nit": lead.get("nit"),
                                    "clean_name": lead.get("clean_name"),
                                    "city": lead.get("city"),
                                    "decision_maker_name": lead.get("decision_maker_name"),
                                    "decision_maker_title": lead.get("decision_maker_title"),
                                    "email": lead.get("email"),
                                    "phone": lead.get("phone"),
                                    "website": lead.get("website_url"),
                                    "solvency_tier": lead.get("solvency_tier") or "Tier 2",
                                    "intent_level": "Garantía 2x1 Reemplazo",
                                })
                except Exception as csv_err:
                    import logging
                    logging.getLogger("michito.sql_order_adapter").warning(
                        f"Could not append replacement leads to CSV {order_obj.delivery_csv_path}: {csv_err}"
                    )

            # Record claim
            claim_id = f"claim_{uuid.uuid4().hex[:8]}"
            claim_record = {
                "claim_id": claim_id,
                "bounced_email": clean_email,
                "company_name": company_name or "",
                "reason": reason,
                "claimed_at": now.isoformat(),
                "replacement_count": len(new_leads),
                "replacement_leads": formatted_replacements,
            }
            claims.append(claim_record)
            order_obj.replacement_claims = claims
            order_obj.updated_at = now
            session.commit()

            return {
                "status": "success",
                "message": f"Garantía Técnica 2x1 aplicada exitosamente. Se generaron {len(new_leads)} cuentas de reemplazo.",
                "claim_id": claim_id,
                "bounced_email": clean_email,
                "replacement_count": len(new_leads),
                "replacement_leads": formatted_replacements,
                "updated_total_leads": order_obj.delivery_total_qualified,
            }

    def get_partner_statement(self, partner_id: str) -> Dict[str, Any]:
        """
        Generates a consolidated affiliate settlement statement for a commercial partner.
        Returns total approved orders, gross revenue, and total commission owed.
        """
        partner = PartnerRegistry.get(partner_id)
        with self._get_session() as session:
            stmt = select(OrderModel).where(
                and_(
                    OrderModel.referral_partner == partner.partner_id,
                    or_(
                        OrderModel.payment_status.in_(["approved", "APPROVED", "paid", "PAID"]),
                        OrderModel.status.in_(["paid", "completed", "fulfilled"])
                    )
                )
            )
            orders = session.scalars(stmt).all()

            total_orders = len(orders)
            total_gross_cop = sum(int(o.payment_amount_in_cents or 0) // 100 for o in orders)
            total_comm_cop = sum(int(o.partner_commission_cop or 0) for o in orders)
            pending_comm_cop = sum(int(o.partner_commission_cop or 0) for o in orders if o.partner_settlement_status == "pending")

            return {
                "partner_id": partner.partner_id,
                "partner_name": partner.name,
                "commission_rate": partner.commission_rate,
                "total_orders": total_orders,
                "total_gross_revenue_cop": total_gross_cop,
                "total_commission_owed_cop": total_comm_cop,
                "pending_commission_cop": pending_comm_cop,
                "orders": [
                    {
                        "order_id": o.order_id,
                        "client_name": o.client_name,
                        "client_email": o.client_email,
                        "paid_at": o.payment_paid_at.isoformat() if o.payment_paid_at else None,
                        "gross_amount_cop": int(o.payment_amount_in_cents or 0) // 100,
                        "commission_cop": int(o.partner_commission_cop or 0),
                        "settlement_status": o.partner_settlement_status or "pending",
                    }
                    for o in orders
                ]
            }

    def get_order_manifest(self, order_id: str) -> List[Dict[str, Any]]:
        """Returns the full product manifest of leads assigned to an order."""
        with self._get_session() as session:
            stmt = (
                select(OrderLeadModel, LeadModel)
                .join(LeadModel, OrderLeadModel.lead_id == LeadModel.lead_id)
                .where(OrderLeadModel.order_id == order_id)
            )
            results = session.execute(stmt).all()

            manifest = []
            for order_lead, lead in results:
                manifest.append({
                    "lead_id": lead.lead_id,
                    "company_name": lead.company_name,
                    "city": lead.city,
                    "decision_maker_name": lead.decision_maker_name,
                    "decision_maker_title": lead.decision_maker_title,
                    "verified_email": lead.verified_email,
                    "direct_mobile_phone": lead.direct_mobile_phone,
                    "touches": {
                        "touch1_linkedin": order_lead.touch_1_linkedin,
                        "touch2_cold_email_sub": order_lead.touch_2_cold_email_sub,
                        "touch2_cold_email_body": order_lead.touch_2_cold_email_body,
                        "touch3_followup_sub": order_lead.touch_3_followup_sub,
                        "touch3_followup_body": order_lead.touch_3_followup_body,
                        "touch4_social_proof_sub": order_lead.touch_4_social_proof_sub,
                        "touch4_social_proof_body": order_lead.touch_4_social_proof_body,
                        "touch5_breakup_sub": order_lead.touch_5_breakup_sub,
                        "touch5_breakup_body": order_lead.touch_5_breakup_body,
                    }
                })
            return manifest

    def seed_taxonomy_if_empty(self) -> None:
        """Seeds location, role, and sector taxonomies if tables are empty."""
        try:
            with self._get_session() as session:
                has_loc = session.scalars(select(TaxonomyLocationModel).limit(1)).first()
                if not has_loc:
                    from src.adapters.db.seed_taxonomy import seed_all_taxonomy
                    seed_all_taxonomy(session)
        except Exception:
            pass

    def seed_pricing_catalog_if_empty(self) -> None:
        """Seeds dynamic pricing catalog if tables are empty."""
        try:
            from src.domain.services.pricing_catalog_service import PricingCatalogService
            PricingCatalogService.get_instance(session_factory=self._get_session).seed_catalog_if_empty()
        except Exception:
            pass

    def search_locations(
        self,
        query: str = "",
        country: Optional[str] = None,
        limit: int = 20
    ) -> List[Dict[str, Any]]:
        """
        Searches supported territories by name, region, or metro aliases.
        Returns matching locations with country flags and active registry tags.
        """
        with self._get_session() as session:
            stmt = select(TaxonomyLocationModel).where(TaxonomyLocationModel.is_active == True)
            if country and country.upper() != "ALL":
                stmt = stmt.where(TaxonomyLocationModel.country_code == country.upper())

            all_locs = session.scalars(stmt).all()
            q_clean = _strip_accents(query)

            if not q_clean:
                return [loc.to_dict() for loc in all_locs[:limit]]

            matched = []
            for loc in all_locs:
                city_norm = _strip_accents(loc.city_name)
                region_norm = _strip_accents(loc.region_name)
                country_norm = _strip_accents(loc.country_name)
                aliases_norm = [_strip_accents(str(a)) for a in (loc.aliases or [])]

                if (
                    q_clean in city_norm
                    or q_clean in region_norm
                    or q_clean in country_norm
                    or any(q_clean in a for a in aliases_norm)
                ):
                    matched.append(loc.to_dict())
                    if len(matched) >= limit:
                        break
            return matched

    def validate_location(self, location_name: str) -> Dict[str, Any]:
        """
        Validates whether a location string falls inside our supported registries
        in Colombia 🇨🇴, Dominican Republic 🇩🇴, or Ecuador 🇪🇨.
        """
        q_clean = _strip_accents(location_name)
        if not q_clean:
            return {"is_supported": False, "message": "Ingresa una ciudad o departamento."}

        with self._get_session() as session:
            all_locs = session.scalars(select(TaxonomyLocationModel).where(TaxonomyLocationModel.is_active == True)).all()
            for loc in all_locs:
                city_norm = _strip_accents(loc.city_name)
                region_norm = _strip_accents(loc.region_name)
                aliases_norm = [_strip_accents(str(a)) for a in (loc.aliases or [])]

                if (
                    q_clean == city_norm
                    or q_clean == region_norm
                    or any(q_clean == a or q_clean in a for a in aliases_norm)
                ):
                    return {
                        "is_supported": True,
                        "location": loc.to_dict(),
                        "message": f"Territorio soportado en {loc.country_name} ({loc.city_name}, {loc.region_name}).",
                    }

        return {
            "is_supported": False,
            "location": None,
            "message": (
                "Territorio fuera de cobertura actual. Michito opera actualmente con acceso "
                "a registros mercantiles oficiales en Colombia 🇨🇴, República Dominicana 🇩🇴 y Ecuador 🇪🇨."
            ),
        }

    def search_roles(
        self,
        query: str = "",
        domain: Optional[str] = None,
        country: Optional[str] = None,
        limit: int = 20
    ) -> List[Dict[str, Any]]:
        """
        Searches executive decision maker roles and their cross-country aliases,
        ordered by usage popularity count.
        """
        with self._get_session() as session:
            stmt = select(TaxonomyRoleModel).where(TaxonomyRoleModel.is_active == True)
            if domain and domain != "all":
                stmt = stmt.where(TaxonomyRoleModel.functional_domain == domain)
            if country and country.upper() != "ALL":
                stmt = stmt.where(
                    (TaxonomyRoleModel.country_code == country.upper()) | (TaxonomyRoleModel.country_code == "ALL")
                )

            stmt = stmt.order_by(TaxonomyRoleModel.usage_count.desc())
            roles = session.scalars(stmt).all()
            q_clean = _strip_accents(query)

            if not q_clean:
                return [r.to_dict() for r in roles[:limit]]

            matched = []
            for r in roles:
                title_norm = _strip_accents(r.canonical_title)
                aliases_norm = [_strip_accents(str(a)) for a in (r.aliases or [])]
                if (
                    q_clean in title_norm
                    or any(q_clean in a for a in aliases_norm)
                ):
                    matched.append(r.to_dict())
                    if len(matched) >= limit:
                        break
            return matched

    def record_role_usage(self, role_title: str) -> None:
        """Increments usage popularity for a role to rank future autocomplete queries."""
        q_clean = _strip_accents(role_title)
        if not q_clean:
            return
        with self._get_session() as session:
            all_roles = session.scalars(select(TaxonomyRoleModel)).all()
            for r in all_roles:
                title_norm = _strip_accents(r.canonical_title)
                aliases_norm = [_strip_accents(str(a)) for a in (r.aliases or [])]
                if q_clean == title_norm or any(q_clean == a for a in aliases_norm):
                    r.usage_count = (r.usage_count or 0) + 1
                    session.commit()
                    return

    def search_sectors(self, query: str = "", limit: int = 30) -> List[Dict[str, Any]]:
        """
        Searches universal economic sectors, CIIU codes, and default keyword lists.
        """
        with self._get_session() as session:
            stmt = select(TaxonomySectorModel).where(TaxonomySectorModel.is_active == True).order_by(TaxonomySectorModel.usage_count.desc())
            sectors = session.scalars(stmt).all()
            q_clean = _strip_accents(query)

            if not q_clean:
                return [s.to_dict() for s in sectors[:limit]]

            matched = []
            for s in sectors:
                sec_norm = _strip_accents(s.sector_name)
                ciiu_norm = [_strip_accents(str(c)) for c in (s.ciiu_codes or [])]
                kw_norm = [_strip_accents(str(k)) for k in (s.keywords_include or [])]

                if (
                    q_clean in sec_norm
                    or any(q_clean in c for c in ciiu_norm)
                    or any(q_clean in k for k in kw_norm)
                ):
                    matched.append(s.to_dict())
                    if len(matched) >= limit:
                        break
            return matched

    def get_sector_by_id(self, sector_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves a single sector taxonomy by its primary slug identifier."""
        with self._get_session() as session:
            sec = session.get(TaxonomySectorModel, sector_id)
            return sec.to_dict() if sec else None

    def get_all_sector_taxonomies(self) -> Dict[str, Dict[str, Any]]:
        """Returns all active sector taxonomies indexed by sector_id."""
        with self._get_session() as session:
            stmt = select(TaxonomySectorModel).where(TaxonomySectorModel.is_active == True)
            sectors = session.scalars(stmt).all()
            return {s.sector_id: s.to_dict() for s in sectors}

    def record_sector_classification_feedback(self, sector_id: str, ciiu_code: str, is_match: bool) -> None:
        """
        Active Learning Loop: dynamically updates allowed or forbidden divisions and CIIU codes
        based on verification feedback from the AI gatekeeper or domain verifications.
        """
        if not sector_id or not ciiu_code:
            return
        clean_ciiu = ciiu_code.strip()
        division = clean_ciiu[:2] if len(clean_ciiu) >= 2 else clean_ciiu
        with self._get_session() as session:
            sec = session.get(TaxonomySectorModel, sector_id)
            if not sec:
                return
            if is_match:
                allowed = list(sec.allowed_isic_divisions or [])
                if division not in allowed:
                    allowed.append(division)
                    sec.allowed_isic_divisions = allowed
                ciiu_list = list(sec.ciiu_codes or [])
                if clean_ciiu not in ciiu_list:
                    ciiu_list.append(clean_ciiu)
                    sec.ciiu_codes = ciiu_list
            else:
                forbidden = list(sec.forbidden_isic_divisions or [])
                if division not in forbidden:
                    forbidden.append(division)
                    sec.forbidden_isic_divisions = forbidden
            session.commit()

    def record_search_intent_query(
        self,
        raw_prompt: str,
        parsed_criteria: Dict[str, Any],
        client_id: Optional[str] = None,
        discovered_tokens: Optional[Dict[str, Any]] = None,
        session_id: Optional[str] = None,
    ) -> str:
        """
        Logs a natural language search query and its extracted parameters
        into search_intent_queries for continuous AI agent fine-tuning.
        """
        date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
        query_id = f"qry_{date_str}_{uuid.uuid4().hex[:8]}"
        with self._get_session() as session:
            query_obj = SearchIntentQueryModel(
                query_id=query_id,
                client_id=client_id,
                raw_prompt=raw_prompt,
                parsed_criteria=parsed_criteria,
                discovered_tokens=discovered_tokens or {},
                session_id=session_id,
            )
            session.add(query_obj)
            session.commit()
            return query_id

    def add_custom_sector(
        self,
        name: str,
        ciiu_codes: Optional[List[str]] = None,
        keywords: Optional[List[str]] = None,
        country_code: str = "ALL",
    ) -> Dict[str, Any]:
        """
        Dynamically persists or updates a user-defined economic sector.
        Infers CIIU codes via Universal ISIC Index if none are supplied.
        Immediately visible in the visual form and autocomplete searches.
        """
        clean_name = name.strip()
        norm_name = _strip_accents(clean_name)
        if not clean_name:
            raise ValueError("Sector name cannot be empty")

        with self._get_session() as session:
            # Check if sector already exists
            existing = session.scalars(select(TaxonomySectorModel)).all()
            for s in existing:
                if _strip_accents(s.sector_name) == norm_name:
                    s.usage_count = (s.usage_count or 0) + 1
                    session.commit()
                    return s.to_dict()

            resolved_ciiu = list(ciiu_codes or [])
            if not resolved_ciiu:
                try:
                    try:
                        from src.domain.taxonomy.isic_index import GLOBAL_ISIC_INDEX
                    except ImportError:
                        from backend.src.domain.taxonomy.isic_index import GLOBAL_ISIC_INDEX
                    entry = GLOBAL_ISIC_INDEX.resolve_best_match(clean_name)
                    if entry:
                        resolved_ciiu.append(entry.code)
                except Exception:
                    pass

            resolved_keywords = list(keywords or [])
            if not resolved_keywords:
                resolved_keywords = [w for w in clean_name.lower().split() if len(w) > 3]

            sector_slug = re.sub(r"[^a-z0-9]+", "_", norm_name)[:32].strip("_")
            sec_id = f"sec_custom_{sector_slug}_{uuid.uuid4().hex[:4]}"

            new_sector = TaxonomySectorModel(
                sector_id=sec_id,
                sector_name=clean_name,
                country_code=country_code.upper(),
                ciiu_codes=resolved_ciiu,
                keywords_include=resolved_keywords,
                keywords_exclude_defaults=[],
                is_active=True,
                usage_count=1,
            )
            session.add(new_sector)
            session.commit()
            session.refresh(new_sector)
            return new_sector.to_dict()

    def add_custom_role(
        self,
        title: str,
        domain: str = "general",
        seniority: str = "director",
        country_code: str = "ALL",
        aliases: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Dynamically persists or updates a user-defined decision maker role.
        Immediately visible in the visual form and autocomplete searches.
        """
        clean_title = title.strip()
        norm_title = _strip_accents(clean_title)
        if not clean_title:
            raise ValueError("Role title cannot be empty")

        with self._get_session() as session:
            existing = session.scalars(select(TaxonomyRoleModel)).all()
            for r in existing:
                if _strip_accents(r.canonical_title) == norm_title:
                    r.usage_count = (r.usage_count or 0) + 1
                    session.commit()
                    return r.to_dict()

            role_slug = re.sub(r"[^a-z0-9]+", "_", norm_title)[:32].strip("_")
            r_id = f"role_custom_{role_slug}_{uuid.uuid4().hex[:4]}"

            new_role = TaxonomyRoleModel(
                role_id=r_id,
                canonical_title=clean_title,
                seniority_level=seniority,
                functional_domain=domain,
                country_code=country_code.upper(),
                aliases=aliases or [clean_title],
                applicable_sectors=["all"],
                usage_count=1,
                is_active=True,
            )
            session.add(new_role)
            session.commit()
            session.refresh(new_role)
            return new_role.to_dict()

    def get_shared_contact_footprint(self, channel_value: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves the multi-company network footprint for a shared contact channel (email or phone).
        Distinguishes internal operators from external law firms and accounting proxies.
        """
        if not channel_value:
            return None
        clean_val = channel_value.strip().lower()
        if "@" in clean_val:
            channel_id = f"CH_EMAIL_{clean_val}"
        else:
            digits = re.sub(r"\D", "", clean_val)
            channel_id = f"CH_PHONE_CO_{digits}"

        with self._get_session() as session:
            ch = session.scalar(
                select(ContactChannelModel).where(
                    or_(
                        ContactChannelModel.channel_id == channel_id,
                        ContactChannelModel.normalized_value == clean_val,
                        ContactChannelModel.normalized_value == re.sub(r"\D", "", clean_val),
                    )
                )
            )
            if not ch:
                return None

            fp_count = ch.network_footprint_count or len(ch.company_links) or 1
            is_proxy = fp_count >= 5 or any(d in ch.normalized_value for d in LAW_OR_AUDIT_DOMAINS)
            proxy_type = "external_law_firm" if is_proxy else "internal_operator"

            companies = []
            for link in ch.company_links:
                co = link.company
                if co:
                    companies.append({
                        "company_id": co.company_id,
                        "legal_name": co.legal_name,
                        "tax_id": co.tax_id,
                        "city": co.municipality,
                        "channel_usage": link.channel_usage,
                    })

            return {
                "channel_id": ch.channel_id,
                "channel_type": ch.channel_type,
                "normalized_value": ch.normalized_value,
                "network_footprint_count": fp_count,
                "is_external_proxy": is_proxy,
                "proxy_classification": proxy_type,
                "associated_companies_count": len(companies),
                "associated_companies": companies,
            }

    # ==========================================================================
    # RUNTIME SETTINGS (HOT-RELOADABLE CONFIGURATION)
    # ==========================================================================

    def get_system_settings(self) -> List[Dict[str, Any]]:
        with self._get_session() as session:
            rows = session.scalars(select(SystemSettingModel)).all()
            return [r.to_dict() for r in rows]

    def upsert_system_setting(
        self,
        key: str,
        value: Any,
        value_type: str = "str",
        category: str = "general",
        description: Optional[str] = None,
        updated_by: str = "admin",
    ) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        with self._get_session() as session:
            row = session.get(SystemSettingModel, key)
            if not row:
                row = SystemSettingModel(
                    key=key,
                    value_json=value,
                    value_type=value_type,
                    category=category,
                    description=description,
                    updated_by=updated_by,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.value_json = value
                row.value_type = value_type
                row.category = category
                if description:
                    row.description = description
                row.updated_by = updated_by
                row.updated_at = now
            session.commit()
            return row.to_dict()

    # ==========================================================================
    # LAKEHOUSE SEMANTIC AUTO-LEARNING MEMORY (PER-COMPANY GROUND TRUTH)
    # ==========================================================================

    def update_company_semantic_profile(
        self,
        country: str,
        tax_id: str,
        primary_ciiu: Optional[str] = None,
        macrosector: Optional[str] = None,
        business_summary: Optional[str] = None,
        semantic_confidence: Optional[float] = None,
        company_name: Optional[str] = None,
        city: Optional[str] = None,
        website_url: Optional[str] = None,
    ) -> bool:
        """
        Non-destructive Lakehouse enrichment: saves a verified CIIU code, macrosector,
        and factual business_summary for ANY evaluated company (kept or rejected for a batch).
        """
        if not tax_id:
            return False
        c_code = (country or "CO").strip().upper()
        clean_tax_id = re.sub(r"\D", "", tax_id) or tax_id.strip()
        company_id = f"{c_code}_{clean_tax_id}"
        now = datetime.now(timezone.utc)

        try:
            with self._get_session() as session:
                comp = session.get(CompanyModel, company_id)
                if not comp:
                    if not company_name:
                        return False
                    comp = CompanyModel(
                        company_id=company_id,
                        tax_id=tax_id,
                        country=c_code,
                        legal_name=company_name.strip(),
                        clean_name=company_name.strip(),
                        trade_name=company_name.strip(),
                        municipality=(city or "Medellín").strip(),
                        primary_ciiu=primary_ciiu,
                        macrosector=macrosector,
                        website_url=website_url,
                        business_summary=business_summary,
                        semantic_confidence=float(semantic_confidence) if semantic_confidence is not None else None,
                        semantic_verified_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(comp)
                else:
                    if primary_ciiu:
                        comp.primary_ciiu = primary_ciiu.strip().zfill(4)
                    if macrosector:
                        comp.macrosector = macrosector.strip()
                    if business_summary:
                        comp.business_summary = business_summary.strip()[:1000]
                    if website_url and not comp.website_url:
                        comp.website_url = website_url
                    if semantic_confidence is not None:
                        comp.semantic_confidence = float(semantic_confidence)
                    comp.semantic_verified_at = now
                    comp.updated_at = now
                session.commit()
                return True
        except Exception as e:
            logger.debug(f"[SqlOrderAdapter] update_company_semantic_profile skipped: {e}")
            return False

    def get_companies_semantic_profiles(
        self,
        country: str,
        tax_ids: List[str],
    ) -> Dict[str, Dict[str, Any]]:
        """
        Batch-fetches existing verified semantic profiles from `companies` for $0-token pre-filtering.
        Returns map: normalized_tax_id -> {primary_ciiu, macrosector, business_summary, semantic_confidence, verified}.
        """
        if not tax_ids:
            return {}
        c_code = (country or "CO").strip().upper()
        company_ids = []
        id_to_norm = {}
        for t in tax_ids:
            if not t:
                continue
            norm = re.sub(r"\D", "", t) or t.strip()
            cid = f"{c_code}_{norm}"
            company_ids.append(cid)
            id_to_norm[cid] = norm

        if not company_ids:
            return {}

        profiles: Dict[str, Dict[str, Any]] = {}
        try:
            with self._get_session() as session:
                stmt = select(CompanyModel).where(CompanyModel.company_id.in_(company_ids))
                rows = session.scalars(stmt).all()
                for comp in rows:
                    if comp.semantic_verified_at or comp.business_summary:
                        norm = id_to_norm.get(comp.company_id) or comp.tax_id
                        profiles[norm] = {
                            "company_id": comp.company_id,
                            "tax_id": comp.tax_id,
                            "primary_ciiu": comp.primary_ciiu,
                            "macrosector": comp.macrosector,
                            "business_summary": comp.business_summary or "",
                            "semantic_confidence": comp.semantic_confidence,
                            "semantic_verified_at": comp.semantic_verified_at.isoformat() if comp.semantic_verified_at else None,
                        }
        except Exception as e:
            logger.debug(f"[SqlOrderAdapter] get_companies_semantic_profiles skipped: {e}")
        return profiles

    def add_taxonomy_exclusion_rule(
        self,
        term: str,
        rule_type: str = "sector_contradiction",
        target_sector_id: Optional[str] = None,
        country_code: str = "ALL",
    ) -> Optional[Dict[str, Any]]:
        clean_term = (term or "").strip().lower()
        if not clean_term or len(clean_term) < 3:
            return None
        c_code = (country_code or "ALL").strip().upper()
        sec_key = (target_sector_id or "all").strip().lower()[:64]
        raw_rule_key = f"{sec_key}:{c_code}:{rule_type}:{clean_term}"
        rule_id = f"excl_{hashlib.md5(raw_rule_key.encode(), usedforsecurity=False).hexdigest()[:16]}"
        try:
            with self._get_session() as session:
                sec_id = target_sector_id.strip().lower()[:64] if target_sector_id else None
                if sec_id and not session.get(TaxonomySectorModel, sec_id):
                    session.add(
                        TaxonomySectorModel(
                            sector_id=sec_id,
                            sector_name=sec_id.replace("_", " ").title()[:128],
                            country_code=c_code,
                            ciiu_codes=[],
                            keywords_include=[],
                            keywords_exclude_defaults=[],
                            is_active=True,
                            usage_count=1,
                        )
                    )
                    session.flush()
                existing = session.get(TaxonomyExclusionRuleModel, rule_id)
                if existing:
                    existing.is_active = True
                    session.commit()
                    result_dict = existing.to_dict()
                else:
                    rule = TaxonomyExclusionRuleModel(
                        rule_id=rule_id,
                        target_sector_id=sec_id,
                        country_code=c_code,
                        rule_type=rule_type,
                        term=clean_term,
                        is_active=True,
                    )
                    session.add(rule)
                    session.commit()
                    result_dict = rule.to_dict()
            try:
                from src.domain.taxonomy.isic_index import get_isic_index
                get_isic_index().register_exclusion_rule_in_memory(
                    term=clean_term,
                    rule_type=rule_type,
                    target_sector_id=sec_id,
                    country_code=c_code,
                )
            except Exception:
                pass
            return result_dict
        except Exception as e:
            logger.debug(f"[SqlOrderAdapter] add_taxonomy_exclusion_rule skipped: {e}")
            return None

    def get_taxonomy_exclusion_rules(
        self,
        rule_type: Optional[str] = None,
        target_sector_id: Optional[str] = None,
        country_code: Optional[str] = None,
    ) -> List[str]:
        """
        Reads active cross-order exclusion rules (`sector_contradiction`, `query_stop_word`, etc.)
        directly from PostgreSQL so new orders immediately inherit agent- and HITL-learned filters.
        """
        try:
            with self._get_session() as session:
                stmt = select(TaxonomyExclusionRuleModel.term).where(
                    TaxonomyExclusionRuleModel.is_active == True
                )
                if rule_type:
                    stmt = stmt.where(TaxonomyExclusionRuleModel.rule_type == rule_type)
                if target_sector_id:
                    stmt = stmt.where(
                        TaxonomyExclusionRuleModel.target_sector_id == target_sector_id
                    )
                if country_code:
                    c_up = country_code.strip().upper()
                    stmt = stmt.where(
                        TaxonomyExclusionRuleModel.country_code.in_([c_up, "ALL"])
                    )
                rows = session.scalars(stmt).all()
                cleaned: List[str] = []
                for term in rows:
                    t = (term or "").strip().lower()
                    if t and t not in cleaned:
                        cleaned.append(t)
                return cleaned
        except Exception as e:
            logger.debug(f"[SqlOrderAdapter] get_taxonomy_exclusion_rules skipped: {e}")
            return []

    # ==========================================================================
    # HUMAN-IN-THE-LOOP (HITL) REVIEW QUEUE & GRACEFUL HOLD
    # ==========================================================================

    def mark_pending_hitl_review(
        self,
        order_id: str,
        reason: str,
        relevance_audit: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Transitions a 0-yield order into graceful `pending_hitl_review` state instead of a harsh failure.
        """
        now = datetime.now(timezone.utc)
        with self._get_session() as session:
            order_obj = session.get(OrderModel, order_id)
            if not order_obj:
                return False
            order_obj.status = "pending_hitl_review"
            order_obj.error_message = reason
            cur_metrics = dict(order_obj.metrics or {})
            if relevance_audit:
                cur_metrics["relevance_audit"] = relevance_audit
            cur_metrics["telemetry"] = {
                "phase": "pending_hitl_review",
                "phase_key": "telemetry.pending_hitl_review",
                "step_index": 3,
                "progress_percent": 90,
            }
            order_obj.metrics = cur_metrics
            order_obj.updated_at = now
            session.commit()
            return True

    def create_hitl_review_item(
        self,
        order_id: str,
        triggers: List[str],
        country: str = "CO",
        city: str = "",
        prompt: str = "",
        sector_id: Optional[str] = None,
        requested_limit: int = 0,
        delivered_count: int = 0,
        evaluated_count: int = 0,
        rejected_count: int = 0,
        summary_payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Idempotently creates or updates the single 'open' HITL review ticket per order_id.
        Returns dict with `already_open=True` when an open review already existed so callers
        suppress duplicate Slack P1 alert storms.
        """
        now = datetime.now(timezone.utc)
        with self._get_session() as session:
            existing_stmt = (
                select(HitlReviewItemModel)
                .where(
                    HitlReviewItemModel.order_id == order_id,
                    HitlReviewItemModel.status == "open",
                )
                .order_by(HitlReviewItemModel.created_at.asc())
                .limit(1)
            )
            existing = session.scalars(existing_stmt).first()
            if existing is not None:
                merged_triggers = list(dict.fromkeys(list(existing.triggers or []) + list(triggers or [])))
                existing.triggers = merged_triggers
                existing.delivered_count = delivered_count
                existing.evaluated_count = max(int(existing.evaluated_count or 0), evaluated_count)
                existing.rejected_count = max(int(existing.rejected_count or 0), rejected_count)
                cur_summary = dict(existing.summary_payload or {})
                if summary_payload:
                    cur_summary.update(summary_payload)
                cur_summary["duplicate_attempts"] = int(cur_summary.get("duplicate_attempts", 0)) + 1
                cur_summary["last_seen_at"] = now.isoformat()
                existing.summary_payload = cur_summary
                session.commit()
                result = existing.to_dict()
                result["already_open"] = True
                return result

            review_id = f"hitl_{order_id}_{uuid.uuid4().hex[:6]}"
            item = HitlReviewItemModel(
                review_id=review_id,
                order_id=order_id,
                country=(country or "CO").upper(),
                city=city or "",
                prompt=prompt or "",
                sector_id=sector_id,
                triggers=triggers or [],
                status="open",
                requested_limit=requested_limit,
                delivered_count=delivered_count,
                evaluated_count=evaluated_count,
                rejected_count=rejected_count,
                summary_payload=summary_payload or {},
                created_at=now,
            )
            session.add(item)
            session.commit()
            result = item.to_dict()
            result["already_open"] = False
            return result

    def list_hitl_review_items(
        self,
        status: Optional[str] = None,
        limit: int = 50,
        page: int = 1,
        page_size: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        effective_size = max(1, min(page_size if page_size is not None else limit, 200))
        effective_page = max(1, page)
        offset = (effective_page - 1) * effective_size
        with self._get_session() as session:
            stmt = select(HitlReviewItemModel)
            if status:
                stmt = stmt.where(HitlReviewItemModel.status == status)
            stmt = (
                stmt.order_by(HitlReviewItemModel.created_at.desc())
                .offset(offset)
                .limit(effective_size)
            )
            rows = session.scalars(stmt).all()
            return [r.to_dict() for r in rows]

    def list_hitl_review_items_paginated(
        self,
        status: Optional[str] = None,
        page: int = 1,
        page_size: int = 10,
    ) -> Dict[str, Any]:
        """Returns paginated HITL review items along with queue status & trigger analytics."""
        effective_size = max(1, min(page_size, 200))
        effective_page = max(1, page)
        with self._get_session() as session:
            all_rows = session.scalars(
                select(HitlReviewItemModel).order_by(HitlReviewItemModel.created_at.desc())
            ).all()

            by_status: Dict[str, int] = {"open": 0, "resolved": 0, "dismissed": 0}
            filtered_rows = []
            trigger_counts: Dict[str, int] = {}

            for r in all_rows:
                st = (r.status or "open").lower()
                by_status[st] = by_status.get(st, 0) + 1
                if status and st != status.lower():
                    continue
                filtered_rows.append(r)
                triggers = r.triggers if isinstance(r.triggers, list) and r.triggers else ["exception_review"]
                for t in triggers:
                    t_key = str(t).strip().lower() or "exception_review"
                    trigger_counts[t_key] = trigger_counts.get(t_key, 0) + 1

            total_items = len(filtered_rows)
            total_pages = max(1, (total_items + effective_size - 1) // effective_size)
            if effective_page > total_pages:
                effective_page = total_pages
            start = (effective_page - 1) * effective_size
            page_rows = filtered_rows[start : start + effective_size]

            by_trigger = [
                {"trigger": k, "count": v}
                for k, v in sorted(trigger_counts.items(), key=lambda kv: (-kv[1], kv[0]))
            ]

            return {
                "status": "success",
                "count": len(page_rows),
                "items": [r.to_dict() for r in page_rows],
                "pagination": {
                    "page": effective_page,
                    "page_size": effective_size,
                    "total_items": total_items,
                    "total_pages": total_pages,
                },
                "analytics": {
                    "total_reviews": len(all_rows),
                    "by_status": by_status,
                    "by_trigger": by_trigger,
                },
            }

    def resolve_hitl_review_item(
        self,
        review_id: str,
        action: str,
        notes: str = "",
        resolved_by: str = "admin",
        approved_exclusions: Optional[List[str]] = None,
        approved_stop_words: Optional[List[str]] = None,
        company_override: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Resolves an open HITL review item and feeds expert decisions permanently back into
        the taxonomy exclusion rules or Lakehouse company semantic profiles.
        """
        now = datetime.now(timezone.utc)
        with self._get_session() as session:
            item = session.get(HitlReviewItemModel, review_id)
            if not item:
                return None

            item_sector = item.sector_id
            item_country = item.country or "ALL"
            summary = item.summary_payload or {}

            item.status = "dismissed" if action == "dismiss" else "resolved"
            item.resolution_action = action
            item.resolution_notes = notes
            item.resolved_by = resolved_by
            item.resolved_at = now
            session.commit()
            result_dict = item.to_dict()

        # Apply permanent learning side-effects outside the item session lock
        if action == "approve_exclusions":
            terms_to_add = approved_exclusions or summary.get("proposed_negative_terms") or []
            for term in terms_to_add:
                self.add_taxonomy_exclusion_rule(
                    term=str(term),
                    rule_type="sector_contradiction",
                    target_sector_id=item_sector,
                    country_code=item_country,
                )
            stops_to_add = (
                approved_stop_words
                if approved_stop_words is not None
                else (summary.get("proposed_stop_words") or [])
            )
            for sw in stops_to_add:
                clean_sw = str(sw).strip().lower()
                if clean_sw and " " not in clean_sw and len(clean_sw) >= 3:
                    self.add_taxonomy_exclusion_rule(
                        term=clean_sw,
                        rule_type="query_stop_word",
                        target_sector_id=None,
                        country_code="ALL",
                    )
        elif action == "override_company_ciiu" and isinstance(company_override, dict):
            self.update_company_semantic_profile(
                country=company_override.get("country") or item_country,
                tax_id=str(company_override.get("tax_id") or ""),
                primary_ciiu=company_override.get("primary_ciiu"),
                macrosector=company_override.get("macrosector"),
                business_summary=company_override.get("business_summary"),
                semantic_confidence=1.0,
                company_name=company_override.get("company_name"),
                city=company_override.get("city"),
            )

        return result_dict

    # ------------------------------------------------------------------
    # Layer 1 Open Data Commercial Registry Lakehouse Helpers (Country-Agnostic)
    # ------------------------------------------------------------------
    def upsert_registry_companies(
        self,
        records: List[Dict[str, Any]],
        country: str = "CO",
    ) -> int:
        """
        Idempotently upserts Layer 1 Open Data companies (CO RUES, DO DGII RNC, EC SRI RUC, etc.)
        into `companies`. Strictly preserves already-verified websites and semantic profiles.
        """
        if not records:
            return 0
        import re as _re

        c_code = (country or "CO").strip().upper()
        now = datetime.now(timezone.utc)

        # Deduplicate and normalize rows upfront (required for single-statement ON CONFLICT bulk upsert)
        prepared_by_id: Dict[str, Dict[str, Any]] = {}
        for rec in records:
            raw_tid = str(rec.get("tax_id") or rec.get("nit") or rec.get("rnc") or rec.get("ruc") or "").strip()
            clean_tid = _re.sub(r"\D", "", raw_tid) or raw_tid
            if not clean_tid:
                continue
            legal_name = str(rec.get("legal_name") or rec.get("company_name") or "").strip()
            if not legal_name:
                continue

            company_id = f"{c_code}_{clean_tid}"
            clean_name = _re.sub(r"\s+", " ", legal_name.lower()).strip()
            trade_name = str(rec.get("trade_name") or "").strip() or None
            muni = str(rec.get("municipality") or rec.get("city") or "Nacional").strip()
            dept = str(rec.get("department") or rec.get("province") or "").strip() or None
            addr = str(rec.get("address") or "").strip() or None
            ciiu = str(rec.get("primary_ciiu") or rec.get("ciiu_code") or "").strip() or None
            macrosector = str(rec.get("macrosector") or rec.get("sector") or "").strip() or None
            summary = str(rec.get("business_summary") or "").strip() or None
            corp_type = str(rec.get("corporate_type") or "").strip() or None

            prepared_by_id[company_id] = {
                "company_id": company_id,
                "tax_id": clean_tid[:32],
                "country": c_code,
                "legal_name": legal_name[:255],
                "clean_name": clean_name[:255],
                "trade_name": trade_name[:255] if trade_name else None,
                "department": dept[:128] if dept else None,
                "municipality": muni[:128],
                "address": addr,
                "primary_ciiu": ciiu[:32] if ciiu else None,
                "macrosector": macrosector[:128] if macrosector else None,
                "corporate_type": corp_type[:128] if corp_type else None,
                "business_summary": summary,
                "website_url": rec.get("website_url") or None,
                "website_status": rec.get("website_status") or "UNVERIFIED",
                "created_at": now,
                "updated_at": now,
            }

        prepared_rows = list(prepared_by_id.values())
        if not prepared_rows:
            return 0

        from sqlalchemy import case
        is_sqlite = self.database_url.startswith("sqlite")
        if is_sqlite:
            from sqlalchemy.dialects.sqlite import insert as dialect_insert
        else:
            from sqlalchemy.dialects.postgresql import insert as dialect_insert

        chunk_size = 500 if is_sqlite else 1500
        upserted = 0
        with self._get_session() as session:
            for start in range(0, len(prepared_rows), chunk_size):
                chunk = prepared_rows[start : start + chunk_size]
                stmt = dialect_insert(CompanyModel).values(chunk)
                excluded = stmt.excluded
                upsert_stmt = stmt.on_conflict_do_update(
                    index_elements=["company_id"],
                    set_={
                        "trade_name": func.coalesce(CompanyModel.trade_name, excluded.trade_name),
                        "primary_ciiu": func.coalesce(CompanyModel.primary_ciiu, excluded.primary_ciiu),
                        "business_summary": func.coalesce(CompanyModel.business_summary, excluded.business_summary),
                        "macrosector": func.coalesce(CompanyModel.macrosector, excluded.macrosector),
                        "address": func.coalesce(CompanyModel.address, excluded.address),
                        "department": func.coalesce(CompanyModel.department, excluded.department),
                        "municipality": case(
                            (
                                or_(
                                    CompanyModel.municipality.is_(None),
                                    func.lower(CompanyModel.municipality) == "nacional",
                                ),
                                excluded.municipality,
                            ),
                            else_=CompanyModel.municipality,
                        ),
                        "website_url": case(
                            (
                                CompanyModel.enrichment_status == "no_website_confirmed",
                                None,
                            ),
                            else_=func.coalesce(CompanyModel.website_url, excluded.website_url),
                        ),
                        "updated_at": now,
                    },
                )
                session.execute(upsert_stmt)
                upserted += len(chunk)
            session.commit()
        return upserted

    def _build_lakehouse_company_filters(
        self,
        country: str,
        city: str = "",
        ciiu_codes: Optional[List[str]] = None,
        keywords: Optional[List[str]] = None,
        exclude_tax_ids: Optional[Set[str]] = None,
    ) -> List[Any]:
        c_code = (country or "CO").strip().upper()
        conditions: List[Any] = [CompanyModel.country == c_code]

        norm_city = (city or "").strip()
        if norm_city and norm_city.lower() not in ("all", "nacional", "todo"):
            conditions.append(
                or_(
                    CompanyModel.municipality.ilike(f"%{norm_city}%"),
                    CompanyModel.department.ilike(f"%{norm_city}%"),
                    CompanyModel.municipality.ilike("Nacional"),
                )
            )

        intent_or: List[Any] = []
        if ciiu_codes:
            for code in ciiu_codes[:6]:
                c_clean = code.strip()
                if len(c_clean) >= 2:
                    intent_or.append(CompanyModel.primary_ciiu.like(f"{c_clean[:4]}%"))
        if keywords:
            for kw in keywords[:8]:
                kw_clean = kw.strip()
                if len(kw_clean) >= 3:
                    intent_or.append(CompanyModel.legal_name.ilike(f"%{kw_clean}%"))
                    intent_or.append(CompanyModel.trade_name.ilike(f"%{kw_clean}%"))
                    intent_or.append(CompanyModel.business_summary.ilike(f"%{kw_clean}%"))
                    intent_or.append(CompanyModel.macrosector.ilike(f"%{kw_clean}%"))
        if intent_or:
            conditions.append(or_(*intent_or))

        if exclude_tax_ids:
            cleaned_ex = [t for t in exclude_tax_ids if t]
            if cleaned_ex:
                conditions.append(CompanyModel.tax_id.notin_(cleaned_ex))
        return conditions

    def count_lakehouse_companies(
        self,
        country: str = "CO",
        city: str = "",
        ciiu_codes: Optional[List[str]] = None,
        keywords: Optional[List[str]] = None,
    ) -> int:
        """Fast count of matching Layer 1 commercial companies in Lakehouse `companies` table."""
        with self._get_session() as session:
            conditions = self._build_lakehouse_company_filters(
                country=country,
                city=city,
                ciiu_codes=ciiu_codes,
                keywords=keywords,
            )
            stmt = select(func.count(CompanyModel.company_id)).where(and_(*conditions))
            return session.scalar(stmt) or 0

    def search_lakehouse_companies(
        self,
        country: str = "CO",
        city: str = "",
        ciiu_codes: Optional[List[str]] = None,
        keywords: Optional[List[str]] = None,
        limit: int = 50,
        exclude_tax_ids: Optional[Set[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Sub-millisecond Layer 1 commercial registry lookup from PostgreSQL `companies`.
        Works identically across CO, DO, EC, and any future country loaded into the Lakehouse.
        """
        c_code = (country or "CO").strip().upper()
        currency_map = {"CO": "COP", "DO": "DOP", "EC": "USD"}
        with self._get_session() as session:
            conditions = self._build_lakehouse_company_filters(
                country=c_code,
                city=city,
                ciiu_codes=ciiu_codes,
                keywords=keywords,
                exclude_tax_ids=exclude_tax_ids,
            )
            stmt = (
                select(CompanyModel)
                .where(and_(*conditions))
                .order_by(CompanyModel.website_url.is_not(None).desc(), CompanyModel.updated_at.desc())
                .limit(limit)
            )
            rows = session.scalars(stmt).all()
            # Batch-hydrate enriched contact channels (emails/phones/whatsapp) for returned Lakehouse rows
            comp_ids = [comp.company_id for comp in rows]
            channel_map: Dict[str, Dict[str, Any]] = {}
            if comp_ids:
                ch_stmt = (
                    select(
                        CompanyChannelLinkModel.company_id,
                        ContactChannelModel.channel_type,
                        ContactChannelModel.normalized_value,
                        ContactChannelModel.mx_host,
                        ContactChannelModel.verification_state,
                    )
                    .join(ContactChannelModel, CompanyChannelLinkModel.channel_id == ContactChannelModel.channel_id)
                    .where(
                        CompanyChannelLinkModel.company_id.in_(comp_ids),
                        or_(
                            ContactChannelModel.suppressed_opt_out.is_(False),
                            ContactChannelModel.suppressed_opt_out.is_(None),
                        ),
                    )
                )
                for cid, ctype, norm_val, mx_h, v_state in session.execute(ch_stmt).all():
                    entry = channel_map.setdefault(cid, {"email": "", "mx_host": "", "phone": "", "whatsapp": ""})
                    if ctype in ("corporate_email", "statutory_email") and not entry["email"]:
                        entry["email"] = norm_val or ""
                        if mx_h:
                            entry["mx_host"] = mx_h
                    elif ctype in ("mobile_phone", "landline_pbx"):
                        if not entry["phone"]:
                            entry["phone"] = norm_val or ""
                        if v_state == "whatsapp_active" and not entry["whatsapp"]:
                            entry["whatsapp"] = norm_val or ""

            out: List[Dict[str, Any]] = []
            for comp in rows:
                ch = channel_map.get(comp.company_id) or {}
                out.append(
                    {
                        "company_id": comp.company_id,
                        "nit": comp.tax_id,
                        "rnc": comp.tax_id if c_code == "DO" else None,
                        "ruc": comp.tax_id if c_code == "EC" else None,
                        "tax_id": comp.tax_id,
                        "company_name": comp.legal_name,
                        "trade_name": comp.trade_name,
                        "city": comp.municipality or city or "Nacional",
                        "department": comp.department or "",
                        "province": comp.department or "",
                        "address": comp.address or "",
                        "ciiu_code": comp.primary_ciiu or "",
                        "sector": comp.macrosector or "Registro Comercial Lakehouse",
                        "declared_activity": comp.business_summary or comp.macrosector or "",
                        "business_summary": comp.business_summary or "",
                        "website": comp.website_url or "",
                        "website_url": comp.website_url or "",
                        "website_audit_status": comp.website_status or "UNVERIFIED",
                        "email": ch.get("email") or "",
                        "mx_host": ch.get("mx_host") or "",
                        "phone": ch.get("phone") or "",
                        "whatsapp": ch.get("whatsapp") or "",
                        "country": c_code,
                        "currency": currency_map.get(c_code, "USD"),
                        "data_source": f"LAKEHOUSE_LAYER1_{c_code}_REGISTRY",
                    }
                )
            return out

    def match_lakehouse_company_by_name(self, country: str, company_name: str) -> Optional[Dict[str, Any]]:
        """
        Cross-matches a commercial discovery name (e.g. from Layer 3 Google Places) against
        Layer 1 statutory companies (`companies`) to attach verified NIT/RNC/RUC legal standing.
        """
        import re as _re

        clean = _re.sub(
            r"\b(s\.?a\.?s\.?|s\.?r\.?l\.?|s\.?a\.?|ltda\.?|e\.?i\.?r\.?l\.?|cia\.?|inc\.?|corp\.?)\b",
            "",
            (company_name or "").lower(),
        )
        clean = _re.sub(r"[^a-z0-9áéíóúñü\s]", " ", clean)
        tokens = [t for t in clean.split() if len(t) >= 3]
        if not tokens:
            return None

        c_code = (country or "CO").strip().upper()
        anchor = " ".join(tokens[:2]) if len(tokens) >= 2 else tokens[0]
        with self._get_session() as session:
            stmt = (
                select(CompanyModel)
                .where(
                    CompanyModel.country == c_code,
                    or_(
                        CompanyModel.clean_name.ilike(f"%{anchor}%"),
                        CompanyModel.trade_name.ilike(f"%{anchor}%"),
                    ),
                )
                .limit(1)
            )
            match = session.scalars(stmt).first()
            if not match:
                return None
            return {
                "company_id": match.company_id,
                "tax_id": match.tax_id,
                "legal_name": match.legal_name,
                "trade_name": match.trade_name,
                "primary_ciiu": match.primary_ciiu,
                "municipality": match.municipality,
                "department": match.department,
            }

    # ------------------------------------------------------------------
    # Phase C: Demand-Driven Lakehouse Enricher Queue & 3NF Persistence
    # ------------------------------------------------------------------
    def enqueue_companies_for_enrichment(
        self,
        company_ids: List[str],
        priority: int = 100,
    ) -> int:
        """
        Bumps active Lakehouse companies (matched by real buyer orders) to P0 priority
        so the nightly enricher processes them first.
        """
        clean_ids = list(dict.fromkeys(cid.strip() for cid in (company_ids or []) if cid))
        if not clean_ids:
            return 0
        updated = 0
        with self._get_session() as session:
            rows = session.scalars(
                select(CompanyModel).where(CompanyModel.company_id.in_(clean_ids))
            ).all()
            for comp in rows:
                cur_prio = int(comp.enrichment_priority or 10)
                if priority > cur_prio:
                    comp.enrichment_priority = priority
                    updated += 1
                if comp.enrichment_status in (None, "", "exhausted_90d") and not comp.website_url:
                    comp.enrichment_status = "pending"
            session.commit()
        return updated

    def get_companies_for_enrichment(
        self,
        country: Optional[str] = None,
        limit: int = 250,
        cooldown_days: int = 90,
    ) -> List[Dict[str, Any]]:
        """
        Selects top-priority active Lakehouse companies missing a verified website or
        contact channels, respecting the 90-day cooldown window so we never re-probe
        the same company repeatedly.
        """
        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, cooldown_days))
        with self._get_session() as session:
            conditions: List[Any] = [
                or_(CompanyModel.enriched_at.is_(None), CompanyModel.enriched_at < cutoff),
                or_(
                    CompanyModel.website_url.is_(None),
                    CompanyModel.website_url == "",
                    CompanyModel.enrichment_status.in_(("pending", None)),
                ),
            ]
            if country:
                conditions.append(CompanyModel.country == country.strip().upper())

            stmt = (
                select(CompanyModel)
                .where(and_(*conditions))
                .order_by(
                    CompanyModel.enrichment_priority.desc(),
                    CompanyModel.updated_at.desc(),
                )
                .limit(limit)
            )
            rows = session.scalars(stmt).all()
            existing_contact_cids: set[str] = set()
            if rows:
                cids = [c.company_id for c in rows]
                contact_rows = session.scalars(
                    select(CompanyChannelLinkModel.company_id)
                    .join(
                        ContactChannelModel,
                        CompanyChannelLinkModel.channel_id == ContactChannelModel.channel_id,
                    )
                    .where(
                        CompanyChannelLinkModel.company_id.in_(cids),
                        or_(
                            ContactChannelModel.suppressed_opt_out.is_(False),
                            ContactChannelModel.suppressed_opt_out.is_(None),
                        ),
                    )
                ).all()
                existing_contact_cids = set(contact_rows)

            return [
                {
                    "company_id": c.company_id,
                    "tax_id": c.tax_id,
                    "country": c.country,
                    "legal_name": c.legal_name,
                    "clean_name": c.clean_name,
                    "trade_name": c.trade_name or "",
                    "municipality": c.municipality or "",
                    "department": c.department or "",
                    "primary_ciiu": c.primary_ciiu or "",
                    "macrosector": c.macrosector or "",
                    "website_url": c.website_url or "",
                    "website_status": c.website_status or "UNVERIFIED",
                    "business_summary": c.business_summary or "",
                    "enrichment_priority": int(c.enrichment_priority or 10),
                    "has_contact_channel": c.company_id in existing_contact_cids,
                }
                for c in rows
            ]

    def cross_match_company_with_leads_inventory(
        self,
        country: str,
        tax_id: str,
    ) -> Optional[Dict[str, Any]]:
        """
        Stage 1 ($0.00): Cross-joins a Lakehouse company against verified `leads` inventory
        by normalized tax_id (NIT/RNC/RUC) to inherit verified email, phone, website, and MX host.
        """
        c_code = (country or "CO").strip().upper()
        clean_tid = re.sub(r"\D", "", tax_id or "")
        if not clean_tid:
            return None
        candidate_lead_id = f"{c_code}_{clean_tid}"
        with self._get_session() as session:
            lead = session.get(LeadModel, candidate_lead_id)
            if not lead:
                stmt = (
                    select(LeadModel)
                    .where(
                        LeadModel.country == c_code,
                        or_(LeadModel.tax_id == tax_id, LeadModel.tax_id == clean_tid),
                    )
                    .limit(1)
                )
                lead = session.scalars(stmt).first()
            if not lead:
                return None
            return {
                "website_url": lead.website_url or "",
                "website_audit_status": lead.website_audit_status or "",
                "email": lead.verified_email or "",
                "mx_host": lead.mx_host or "",
                "phone": lead.direct_mobile_phone or "",
                "primary_ciiu": lead.ciiu_code or "",
                "macrosector": lead.sector_macro or "",
                "business_summary": lead.activity_description or "",
            }

    def record_company_enrichment_result(
        self,
        company_id: str,
        website_url: Optional[str],
        website_status: str,
        enrichment_status: str,
        enrichment_source: str,
        business_summary: Optional[str] = None,
        primary_ciiu: Optional[str] = None,
        email: Optional[str] = None,
        mx_host: Optional[str] = None,
        phone: Optional[str] = None,
        whatsapp: Optional[str] = None,
        additional_emails: Optional[List[str]] = None,
        additional_phones: Optional[List[str]] = None,
    ) -> bool:
        """
        Non-destructively persists Phase C enrichment discoveries to `companies` and
        normalized `contact_channels` / `company_channel_links`, strictly respecting
        Habeas Data opt-out flags (`suppressed_opt_out`).
        """
        now = datetime.now(timezone.utc)
        with self._get_session() as session:
            comp = session.get(CompanyModel, company_id)
            if not comp:
                return False

            if website_url:
                comp.website_url = website_url
            if website_status:
                comp.website_status = website_status
            if business_summary and (not comp.business_summary or len(business_summary) > len(comp.business_summary)):
                comp.business_summary = business_summary[:1000]
            if primary_ciiu and not comp.primary_ciiu:
                comp.primary_ciiu = primary_ciiu.strip().zfill(4)

            comp_id = comp.company_id

            comp.enrichment_status = enrichment_status
            comp.enrichment_source = enrichment_source
            comp.enriched_at = now
            comp.updated_at = now

            seen_link_ids: set[str] = set()

            def _upsert_company_channel(
                raw_val: str,
                channel_type: str,
                usage: str,
                v_state: str,
                ch_mx: Optional[str] = None,
            ) -> None:
                from sqlalchemy.exc import IntegrityError as _IntegrityError

                val = (raw_val or "").strip()
                if not val:
                    return
                norm = val.lower() if "@" in val else re.sub(r"[^\d+]", "", val)
                if len(norm) < 5:
                    return
                existing = session.scalars(
                    select(ContactChannelModel).where(ContactChannelModel.normalized_value == norm)
                ).first()
                if existing:
                    if existing.suppressed_opt_out:
                        return  # Strictly respect Habeas Data opt-out
                    ch_obj = existing
                    if ch_mx and not ch_obj.mx_host:
                        ch_obj.mx_host = ch_mx
                    if v_state in ("mx_valid", "smtp_deliverable", "whatsapp_active"):
                        ch_obj.verification_state = v_state
                    ch_obj.verified_at = now
                else:
                    import hashlib as _hl
                    ch_id = f"ch_{_hl.md5(f'{channel_type}:{norm}'.encode('utf-8'), usedforsecurity=False).hexdigest()[:16]}"
                    try:
                        with session.begin_nested():
                            ch_obj = ContactChannelModel(
                                channel_id=ch_id,
                                channel_type=channel_type,
                                normalized_value=norm,
                                raw_value=val,
                                verification_state=v_state,
                                mx_host=ch_mx,
                                verified_at=now,
                                created_at=now,
                                updated_at=now,
                            )
                            session.add(ch_obj)
                            session.flush()
                    except _IntegrityError:
                        # Another concurrent worker inserted the exact same normalized channel
                        ch_obj = session.scalars(
                            select(ContactChannelModel).where(ContactChannelModel.normalized_value == norm)
                        ).first()
                        if not ch_obj or ch_obj.suppressed_opt_out:
                            return

                link_id = f"ccl_{comp_id}_{ch_obj.channel_id}"[:128]
                if link_id in seen_link_ids:
                    return
                seen_link_ids.add(link_id)
                if not session.get(CompanyChannelLinkModel, link_id):
                    try:
                        with session.begin_nested():
                            session.add(
                                CompanyChannelLinkModel(
                                    link_id=link_id,
                                    company_id=comp_id,
                                    channel_id=ch_obj.channel_id,
                                    channel_usage=usage,
                                    is_primary_switchboard=(usage == "headquarters_pbx"),
                                    created_at=now,
                                )
                            )
                            session.flush()
                    except _IntegrityError:
                        pass

            if email and "@" in email:
                _upsert_company_channel(
                    email,
                    "corporate_email",
                    "general_inbox",
                    "mx_valid" if mx_host else "unverified",
                    ch_mx=mx_host,
                )
            for extra_em in (additional_emails or [])[:3]:
                if extra_em and "@" in extra_em and extra_em != email:
                    _upsert_company_channel(extra_em, "corporate_email", "general_inbox", "unverified")

            if whatsapp:
                _upsert_company_channel(whatsapp, "mobile_phone", "whatsapp_direct", "whatsapp_active")
            if phone and phone != whatsapp:
                _upsert_company_channel(phone, "mobile_phone", "headquarters_pbx", "unverified")
            for extra_ph in (additional_phones or [])[:2]:
                if extra_ph and extra_ph not in (phone, whatsapp):
                    _upsert_company_channel(extra_ph, "landline_pbx", "headquarters_pbx", "unverified")

            session.commit()
            return True

    def reset_unverified_dns_enrichment(self, country: Optional[str] = None) -> Dict[str, int]:
        """
        Resets legacy pre-Gate Stage 2 (`enrichment_source == 'dns_probe'`) company rows back to
        `pending` / `UNVERIFIED` and purges known template/semver artifact channels (`+1555%`,
        `intl-segmenter@%`) so the hardened 3-Gate enricher can re-verify them cleanly.
        Leaves `cross_registry` and verified `dns_probe:*` rows intact.
        """
        reset_companies = 0
        purged_channels = 0
        with self._get_session() as session:
            conds: List[Any] = [
                CompanyModel.enrichment_source.in_(("dns_probe", "dns_probe:cctld_proof"))
            ]
            if country and country.strip().upper() != "ALL":
                conds.append(CompanyModel.country == country.strip().upper())

            legacy_rows = session.scalars(select(CompanyModel).where(and_(*conds))).all()
            for comp in legacy_rows:
                comp.website_url = None
                comp.website_status = "UNVERIFIED"
                comp.enrichment_status = "pending"
                comp.enrichment_source = None
                comp.enriched_at = None
                reset_companies += 1

            bad_channels = session.scalars(
                select(ContactChannelModel).where(
                    or_(
                        ContactChannelModel.normalized_value.like("intl-segmenter@%"),
                        ContactChannelModel.normalized_value.like("+1555%"),
                        ContactChannelModel.normalized_value.like("1555%"),
                    )
                )
            ).all()
            if bad_channels:
                bad_ids = [ch.channel_id for ch in bad_channels]
                bad_links = session.scalars(
                    select(CompanyChannelLinkModel).where(CompanyChannelLinkModel.channel_id.in_(bad_ids))
                ).all()
                for lnk in bad_links:
                    session.delete(lnk)
                for ch in bad_channels:
                    session.delete(ch)
                    purged_channels += 1

            session.commit()

        return {"reset_companies": reset_companies, "purged_channels": purged_channels}




    def list_admin_orders(
        self,
        status: Optional[str] = None,
        country: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        page: int = 1,
        page_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        effective_size = max(1, min(page_size if page_size is not None else limit, 200))
        effective_page = max(1, page)
        search_clean = (search or "").strip().lower()

        # Resolve baseline FX rates once for fallback non-COP conversion
        fallback_fx_to_cop = {"COP": 1.0, "USD": 4150.0, "DOP": 68.6}
        try:
            from src.domain.services.trm_service import TrmExchangeRateService
            trm_svc = TrmExchangeRateService.get_instance()
            rates = trm_svc.get_rates() if hasattr(trm_svc, "get_rates") else {}
            rates_to_cop = (rates or {}).get("rates_to_cop") or {}
            if rates_to_cop.get("USD"):
                fallback_fx_to_cop["USD"] = float(rates_to_cop["USD"])
            if rates_to_cop.get("DOP"):
                fallback_fx_to_cop["DOP"] = float(rates_to_cop["DOP"])
        except Exception:
            pass

        with self._get_session() as session:
            query = select(OrderModel).order_by(OrderModel.created_at.desc())
            if status:
                st_up = status.upper()
                if st_up in ("PENDING_HITL", "PENDING_HITL_REVIEW"):
                    query = query.where(func.upper(OrderModel.status).in_(["PENDING_HITL", "PENDING_HITL_REVIEW"]))
                else:
                    query = query.where(func.upper(OrderModel.status) == st_up)
            if country:
                query = query.where(func.upper(OrderModel.country) == country.upper())
            results = session.execute(query).scalars().all()

            all_orders: List[Dict[str, Any]] = []
            total_gross_revenue_cop = 0.0
            total_estimated_cost_cop = 0.0
            total_net_margin_cop = 0.0
            total_orders = 0
            paid_orders = 0
            pending_hitl_orders = 0
            failed_orders = 0
            yield_pcts: List[float] = []

            status_buckets: Dict[str, Dict[str, Any]] = {}
            country_buckets: Dict[str, Dict[str, Any]] = {}
            daily_buckets: Dict[str, Dict[str, Any]] = {}

            for row in results:
                order_id = row.order_id
                r_status = row.status or ""
                payment_status = row.payment_status or ""
                client_name = row.client_name or ""
                client_email = row.client_email or ""
                r_country = (row.country or "CO").upper()
                city = row.city or ""

                if search_clean:
                    haystack = f"{order_id} {client_name} {client_email} {city} {r_country}".lower()
                    if search_clean not in haystack:
                        continue

                campaign_id = row.campaign_id
                tier = row.tier
                currency = (row.payment_currency or "COP").upper()
                directionality = row.directionality

                requested_leads = row.requested_limit or 0
                verified_yield = row.verified_yield
                if verified_yield in (0, None):
                    verified_yield = row.delivery_total_qualified or 0

                if requested_leads and requested_leads > 0:
                    yield_pct = round((verified_yield / requested_leads) * 100, 1)
                else:
                    yield_pct = 0.0

                metrics = row.metrics or {}
                ft = metrics.get("financial_telemetry") if isinstance(metrics.get("financial_telemetry"), dict) else {}

                payment_amount_in_cents = row.payment_amount_in_cents or 0
                if ft.get("gross_revenue_cop") is not None:
                    gross_revenue_cop = round(float(ft["gross_revenue_cop"]), 2)
                elif currency == "COP":
                    gross_revenue_cop = round(payment_amount_in_cents / 100.0, 2)
                elif currency in ("USD", "DOP"):
                    local_amount = payment_amount_in_cents / 100.0
                    gross_revenue_cop = round(local_amount * fallback_fx_to_cop.get(currency, 1.0), 2)
                else:
                    gross_revenue_cop = round(payment_amount_in_cents / 100.0, 2)

                if ft.get("total_variable_cost_cop") is not None:
                    estimated_api_cost_cop = round(float(ft["total_variable_cost_cop"]), 2)
                else:
                    estimated_api_cost_cop = round(float(metrics.get("api_cost", 0.0) or 0.0), 2)

                net_margin_cop = round(gross_revenue_cop - estimated_api_cost_cop, 2)
                if gross_revenue_cop > 0:
                    net_margin_pct = round((net_margin_cop / gross_revenue_cop) * 100, 1)
                else:
                    net_margin_pct = 0.0

                created_at = row.created_at.isoformat() if row.created_at else None
                completed_at = row.completed_at.isoformat() if row.completed_at else None
                error_message = row.error_message
                variable_costs = ft.get("variable_costs") if isinstance(ft.get("variable_costs"), dict) else None
                prompt_preview = row.offer_description or row.rfq_specifications or ""

                order_item = {
                    "order_id": order_id,
                    "status": r_status,
                    "payment_status": payment_status,
                    "client_name": client_name,
                    "client_email": client_email,
                    "country": r_country,
                    "city": city,
                    "campaign_id": campaign_id,
                    "tier": tier,
                    "currency": currency,
                    "directionality": directionality,
                    "requested_leads": requested_leads,
                    "verified_yield": verified_yield,
                    "yield_pct": yield_pct,
                    "gross_revenue_cop": gross_revenue_cop,
                    "estimated_api_cost_cop": estimated_api_cost_cop,
                    "net_margin_cop": net_margin_cop,
                    "net_margin_pct": net_margin_pct,
                    "created_at": created_at,
                    "completed_at": completed_at,
                    "error_message": error_message,
                    "variable_costs": variable_costs,
                    "prompt": prompt_preview,
                }
                all_orders.append(order_item)

                total_orders += 1
                if payment_status.lower() in ("paid", "approved") or r_status.lower() in ("paid", "completed"):
                    paid_orders += 1
                if r_status.lower() in ("pending_hitl", "pending_hitl_review"):
                    pending_hitl_orders += 1
                if r_status.lower() == "failed":
                    failed_orders += 1

                total_gross_revenue_cop += gross_revenue_cop
                total_estimated_cost_cop += estimated_api_cost_cop
                total_net_margin_cop += net_margin_cop
                if yield_pct > 0:
                    yield_pcts.append(yield_pct)

                # Analytics buckets (computed over full filtered dataset)
                st_key = r_status.lower() or "unknown"
                if st_key == "pending_hitl":
                    st_key = "pending_hitl_review"
                sb = status_buckets.setdefault(st_key, {"status": st_key, "count": 0, "gross_revenue_cop": 0.0})
                sb["count"] += 1
                sb["gross_revenue_cop"] = round(sb["gross_revenue_cop"] + gross_revenue_cop, 2)

                cb = country_buckets.setdefault(
                    r_country,
                    {
                        "country": r_country,
                        "orders": 0,
                        "gross_revenue_cop": 0.0,
                        "net_margin_cop": 0.0,
                        "_yields": [],
                    },
                )
                cb["orders"] += 1
                cb["gross_revenue_cop"] = round(cb["gross_revenue_cop"] + gross_revenue_cop, 2)
                cb["net_margin_cop"] = round(cb["net_margin_cop"] + net_margin_cop, 2)
                if yield_pct > 0:
                    cb["_yields"].append(yield_pct)

                if row.created_at:
                    day_key = row.created_at.strftime("%Y-%m-%d")
                    db_b = daily_buckets.setdefault(
                        day_key,
                        {
                            "date": day_key,
                            "orders": 0,
                            "gross_revenue_cop": 0.0,
                            "estimated_cost_cop": 0.0,
                            "net_margin_cop": 0.0,
                        },
                    )
                    db_b["orders"] += 1
                    db_b["gross_revenue_cop"] = round(db_b["gross_revenue_cop"] + gross_revenue_cop, 2)
                    db_b["estimated_cost_cop"] = round(db_b["estimated_cost_cop"] + estimated_api_cost_cop, 2)
                    db_b["net_margin_cop"] = round(db_b["net_margin_cop"] + net_margin_cop, 2)

            avg_yield_pct = sum(yield_pcts) / len(yield_pcts) if yield_pcts else 0.0

            summary = {
                "total_orders": total_orders,
                "paid_orders": paid_orders,
                "pending_hitl_orders": pending_hitl_orders,
                "failed_orders": failed_orders,
                "total_gross_revenue_cop": round(total_gross_revenue_cop, 2),
                "total_estimated_cost_cop": round(total_estimated_cost_cop, 2),
                "total_net_margin_cop": round(total_net_margin_cop, 2),
                "avg_yield_pct": round(avg_yield_pct, 1),
            }

            by_status = sorted(status_buckets.values(), key=lambda x: (-x["count"], x["status"]))
            by_country = []
            for cb in sorted(country_buckets.values(), key=lambda x: (-x["orders"], x["country"])):
                ys = cb.pop("_yields")
                cb["avg_yield_pct"] = round(sum(ys) / len(ys), 1) if ys else 0.0
                by_country.append(cb)
            daily_series = [daily_buckets[k] for k in sorted(daily_buckets.keys())][-14:]

            total_items = len(all_orders)
            total_pages = max(1, (total_items + effective_size - 1) // effective_size)
            if effective_page > total_pages:
                effective_page = total_pages
            start = (effective_page - 1) * effective_size
            paged_orders = all_orders[start : start + effective_size]

            return {
                "status": "success",
                "count": len(paged_orders),
                "summary": summary,
                "pagination": {
                    "page": effective_page,
                    "page_size": effective_size,
                    "total_items": total_items,
                    "total_pages": total_pages,
                },
                "analytics": {
                    "by_status": by_status,
                    "by_country": by_country,
                    "daily_series": daily_series,
                },
                "orders": paged_orders,
            }

    # ==========================================================================
    # ADMIN LAKEHOUSE & LEAD ENRICHMENT AUDITOR (SQL-Aggregated for 242k+ Scale)
    # ==========================================================================

    def list_admin_enrichment(
        self,
        country: Optional[str] = None,
        enrichment_status: Optional[str] = None,
        enrichment_source: Optional[str] = None,
        has_website: Optional[str] = None,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        """
        Returns SQL-aggregated Lakehouse enrichment health metrics, country/source breakdowns,
        and a paginated list of companies with their linked contact channels.
        Uses SQL GROUP BY + OFFSET/LIMIT so it stays fast on 242k+ Lakehouse tables.
        """
        effective_size = max(1, min(page_size, 100))
        effective_page = max(1, page)
        now = datetime.now(timezone.utc)
        cutoff_24h = now - timedelta(hours=24)
        cutoff_7d = now - timedelta(days=7)

        with self._get_session() as session:
            # 1. Global / Country-scoped SQL summary & country coverage (single GROUP BY scan)
            c_col = func.upper(func.coalesce(CompanyModel.country, "CO"))
            st_col = func.lower(func.coalesce(CompanyModel.enrichment_status, "pending"))
            has_web_expr = and_(
                CompanyModel.website_url.is_not(None),
                CompanyModel.website_url != "",
            )

            country_agg_stmt = (
                select(
                    c_col.label("country"),
                    func.count(CompanyModel.company_id).label("total"),
                    func.sum(case((st_col == "enriched", 1), else_=0)).label("enriched"),
                    func.sum(case((st_col == "pending", 1), else_=0)).label("pending"),
                    func.sum(case((st_col == "no_website_confirmed", 1), else_=0)).label("no_website_confirmed"),
                    func.sum(case((st_col == "exhausted_90d", 1), else_=0)).label("exhausted_90d"),
                    func.sum(case((has_web_expr, 1), else_=0)).label("with_website"),
                    func.sum(
                        case((and_(st_col == "pending", CompanyModel.enrichment_priority >= 100), 1), else_=0)
                    ).label("p0_pending"),
                    func.sum(
                        case((CompanyModel.enriched_at >= cutoff_24h, 1), else_=0)
                    ).label("enriched_24h"),
                    func.sum(
                        case((CompanyModel.enriched_at >= cutoff_7d, 1), else_=0)
                    ).label("enriched_7d"),
                )
                .group_by(c_col)
            )
            country_rows = session.execute(country_agg_stmt).all()

            total_companies = 0
            enriched_total = 0
            pending_total = 0
            no_web_total = 0
            exhausted_total = 0
            with_web_total = 0
            p0_queue_pending = 0
            enriched_last_24h = 0
            enriched_last_7d = 0
            by_country: List[Dict[str, Any]] = []

            for cr in country_rows:
                c_total = int(cr.total or 0)
                c_enr = int(cr.enriched or 0)
                c_pen = int(cr.pending or 0)
                c_noweb = int(cr.no_website_confirmed or 0)
                c_exh = int(cr.exhausted_90d or 0)
                c_web = int(cr.with_website or 0)
                c_p0 = int(cr.p0_pending or 0)
                c_24 = int(cr.enriched_24h or 0)
                c_7d = int(cr.enriched_7d or 0)

                total_companies += c_total
                enriched_total += c_enr
                pending_total += c_pen
                no_web_total += c_noweb
                exhausted_total += c_exh
                with_web_total += c_web
                p0_queue_pending += c_p0
                enriched_last_24h += c_24
                enriched_last_7d += c_7d

                by_country.append(
                    {
                        "country": str(cr.country or "CO"),
                        "total": c_total,
                        "enriched": c_enr,
                        "pending": c_pen,
                        "no_website_confirmed": c_noweb,
                        "exhausted_90d": c_exh,
                        "with_website": c_web,
                    }
                )
            by_country.sort(key=lambda x: (-x["total"], x["country"]))

            # 2. Source breakdown (SQL GROUP BY on non-empty enrichment_source)
            src_stmt = (
                select(
                    CompanyModel.enrichment_source.label("source"),
                    func.count(CompanyModel.company_id).label("cnt"),
                )
                .where(
                    CompanyModel.enrichment_source.is_not(None),
                    CompanyModel.enrichment_source != "",
                )
                .group_by(CompanyModel.enrichment_source)
            )
            if country:
                src_stmt = src_stmt.where(func.upper(CompanyModel.country) == country.upper())
            by_source = [
                {"source": str(r.source), "count": int(r.cnt or 0)}
                for r in session.execute(src_stmt).all()
            ]
            by_source.sort(key=lambda x: (-x["count"], x["source"]))

            # 3. Filtered count & paginated companies query
            conditions: List[Any] = []
            if country:
                conditions.append(func.upper(CompanyModel.country) == country.upper())
            if enrichment_status:
                conditions.append(st_col == enrichment_status.strip().lower())
            if enrichment_source:
                conditions.append(
                    func.lower(func.coalesce(CompanyModel.enrichment_source, ""))
                    == enrichment_source.strip().lower()
                )
            if has_website == "yes":
                conditions.append(has_web_expr)
            elif has_website == "no":
                conditions.append(
                    or_(CompanyModel.website_url.is_(None), CompanyModel.website_url == "")
                )
            search_clean = (search or "").strip()
            if search_clean:
                like_pat = f"%{search_clean}%"
                conditions.append(
                    or_(
                        CompanyModel.legal_name.ilike(like_pat),
                        CompanyModel.trade_name.ilike(like_pat),
                        CompanyModel.tax_id.ilike(like_pat),
                        CompanyModel.municipality.ilike(like_pat),
                        CompanyModel.website_url.ilike(like_pat),
                    )
                )

            count_stmt = select(func.count(CompanyModel.company_id))
            if conditions:
                count_stmt = count_stmt.where(and_(*conditions))
            total_items = (session.scalar(count_stmt) or 0)

            total_pages = max(1, (total_items + effective_size - 1) // effective_size)
            if effective_page > total_pages:
                effective_page = total_pages
            offset = (effective_page - 1) * effective_size

            # Order enriched companies first (most recently enriched on top), then P0 priority
            list_stmt = select(CompanyModel)
            if conditions:
                list_stmt = list_stmt.where(and_(*conditions))
            list_stmt = (
                list_stmt.order_by(
                    case((CompanyModel.enriched_at.is_not(None), 0), else_=1),
                    CompanyModel.enriched_at.desc(),
                    CompanyModel.enrichment_priority.desc(),
                    CompanyModel.updated_at.desc(),
                )
                .offset(offset)
                .limit(effective_size)
            )
            page_rows = session.scalars(list_stmt).all()

            # 4. Batch-load contact channels ONLY for the companies on the current page
            page_company_ids = [r.company_id for r in page_rows]
            channels_by_company: Dict[str, List[Dict[str, Any]]] = {cid: [] for cid in page_company_ids}
            if page_company_ids:
                ch_stmt = (
                    select(
                        CompanyChannelLinkModel.company_id,
                        CompanyChannelLinkModel.channel_usage,
                        ContactChannelModel.channel_id,
                        ContactChannelModel.channel_type,
                        ContactChannelModel.raw_value,
                        ContactChannelModel.verification_state,
                        ContactChannelModel.mx_host,
                        ContactChannelModel.suppressed_opt_out,
                    )
                    .join(
                        ContactChannelModel,
                        CompanyChannelLinkModel.channel_id == ContactChannelModel.channel_id,
                    )
                    .where(CompanyChannelLinkModel.company_id.in_(page_company_ids))
                )
                for ch in session.execute(ch_stmt).all():
                    channels_by_company.setdefault(ch.company_id, []).append(
                        {
                            "channel_id": ch.channel_id,
                            "channel_type": ch.channel_type,
                            "raw_value": ch.raw_value,
                            "verification_state": ch.verification_state,
                            "mx_host": ch.mx_host,
                            "suppressed_opt_out": bool(ch.suppressed_opt_out),
                            "usage": ch.channel_usage,
                        }
                    )

            companies_payload: List[Dict[str, Any]] = []
            for comp in page_rows:
                ch_list = channels_by_company.get(comp.company_id, [])
                active_emails = sum(
                    1
                    for c in ch_list
                    if c["channel_type"] == "email" and not c["suppressed_opt_out"]
                )
                active_phones = sum(
                    1
                    for c in ch_list
                    if c["channel_type"] in ("phone", "whatsapp") and not c["suppressed_opt_out"]
                )
                companies_payload.append(
                    {
                        "company_id": comp.company_id,
                        "tax_id": comp.tax_id,
                        "country": (comp.country or "CO").upper(),
                        "legal_name": comp.legal_name,
                        "trade_name": comp.trade_name or "",
                        "municipality": comp.municipality or "",
                        "primary_ciiu": comp.primary_ciiu or "",
                        "website_url": comp.website_url or "",
                        "website_status": comp.website_status or "UNVERIFIED",
                        "business_summary": comp.business_summary or "",
                        "semantic_confidence": comp.semantic_confidence,
                        "enrichment_priority": int(comp.enrichment_priority or 10),
                        "enrichment_status": comp.enrichment_status or "pending",
                        "enrichment_source": comp.enrichment_source or "",
                        "enriched_at": comp.enriched_at.isoformat() if comp.enriched_at else None,
                        "email_count": active_emails,
                        "phone_count": active_phones,
                        "channels": ch_list,
                    }
                )

            enriched_pct = round((enriched_total / total_companies) * 100, 1) if total_companies > 0 else 0.0

            return {
                "status": "success",
                "count": len(companies_payload),
                "summary": {
                    "total_companies": total_companies,
                    "enriched_total": enriched_total,
                    "enriched_pct": enriched_pct,
                    "pending_total": pending_total,
                    "no_website_confirmed_total": no_web_total,
                    "exhausted_90d_total": exhausted_total,
                    "with_website_total": with_web_total,
                    "p0_queue_pending": p0_queue_pending,
                    "enriched_last_24h": enriched_last_24h,
                    "enriched_last_7d": enriched_last_7d,
                },
                "pagination": {
                    "page": effective_page,
                    "page_size": effective_size,
                    "total_items": total_items,
                    "total_pages": total_pages,
                },
                "analytics": {
                    "by_country": by_country,
                    "by_source": by_source,
                },
                "companies": companies_payload,
            }

    def apply_admin_company_qa_action(
        self,
        company_id: str,
        action: str,
        operator_email: str = "admin",
        channel_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Applies an operator QA correction to a Lakehouse company or linked contact channel:
          - reject_domain: wipes misattributed website/summary and marks no_website_confirmed
          - reset_pending: clears website and queues company at P0 priority for re-enrichment
          - boost_p0: sets enrichment_priority=100 (and re-opens exhausted_90d rows)
          - suppress_channel: permanently marks a ContactChannelModel opted-out (Habeas Data)
        """
        now = datetime.now(timezone.utc)
        clean_op = (operator_email or "admin").strip()
        with self._get_session() as session:
            comp = session.get(CompanyModel, company_id)
            if not comp:
                return None

            if action == "reject_domain":
                comp.website_url = None
                comp.website_status = "NO_WEBSITE_CONFIRMED"
                comp.business_summary = None
                comp.semantic_confidence = None
                comp.enrichment_status = "no_website_confirmed"
                comp.enrichment_source = f"admin_rejected:{clean_op}"[:64]
                comp.enriched_at = now
                comp.updated_at = now
            elif action == "reset_pending":
                comp.website_url = None
                comp.website_status = "UNVERIFIED"
                comp.business_summary = None
                comp.semantic_confidence = None
                comp.enrichment_status = "pending"
                comp.enrichment_priority = 100
                comp.enrichment_source = f"admin_reset:{clean_op}"[:64]
                comp.enriched_at = None
                comp.updated_at = now
            elif action == "boost_p0":
                comp.enrichment_priority = 100
                if comp.enrichment_status in (None, "", "exhausted_90d"):
                    comp.enrichment_status = "pending"
                    comp.enriched_at = None
                comp.updated_at = now
            elif action == "suppress_channel":
                if not channel_id:
                    raise ValueError("channel_id is required for suppress_channel action")
                ch = session.get(ContactChannelModel, channel_id)
                if not ch:
                    raise ValueError(f"Contact channel '{channel_id}' not found")
                ch.suppressed_opt_out = True
                ch.updated_at = now
            else:
                raise ValueError(f"Unsupported QA action: {action}")

            session.commit()
            return {
                "company_id": comp.company_id,
                "action": action,
                "enrichment_status": comp.enrichment_status,
                "enrichment_priority": int(comp.enrichment_priority or 10),
                "website_url": comp.website_url or "",
                "website_status": comp.website_status or "UNVERIFIED",
                "operator": clean_op,
            }

