# Michito Engine — Developer Handoff Specification
**Asynchronous B2B Lead Intelligence & Order Monetization System**  
*Document Version:* 2.0 (Clean Architecture & Multi-Client Edition)  
*Audience:* Frontend Developers, WhatsApp Bot Engineers, Backend Integration Team  
*Status:* Ready for Implementation

---

## 1. Executive Architecture & Division of Labor

Michito is **not** a CRM. It is an **On-Demand B2B Lead Intelligence Engine** operating across Colombia and the Dominican Republic. It harvests public corporate registries (SECOP II, DGCP, RNC, RUES), filters through strict quality/deliverability gates (corporate domains, active websites, zero-bounce DNS MX, verified mobile phones), detects 3 high-intent expansion signals, and compiles personalized 5-touch omnichannel cadences.

To achieve maximum scale, lowest per-operation costs, and prevent database bottlenecking during high-volume spikes, the work is strictly partitioned:

```
┌────────────────────────────────────────────────────────┐
│                   DEV TEAM SCOPE                       │
│  [Client Web Portal]        [WhatsApp Conversational]  │
│          │                              │              │
│          ▼                              ▼              │
│  [Intake API / Webhook] ──► [Redis / Cloud PubSub]     │
│                                    │                   │
└────────────────────────────────────┼───────────────────┘
                                     │ (Job Event)
┌────────────────────────────────────┼───────────────────┐
│          US (ENGINE SCOPE)         ▼                   │
│                       [Order Worker Daemon]            │
│                                │                       │
│                ┌───────────────┴───────────────┐       │
│                ▼                               ▼       │
│     [Registry Harvester]             [Website Auditor] │
│     (SECOP II / DGCP)                (MX & Headless)   │
│                │                               │       │
│                └───────────────┬───────────────┘       │
│                                ▼                       │
│                   [Lead Scoring & Intent Engine]       │
│                   [Ledger Deduplication]               │
│                                │                       │
│                                ▼                       │
│              [Teaser & Deliverables Generated]         │
│          (Stored in Cloud Storage / Secure Volume)     │
└────────────────────────────────────┬───────────────────┘
                                     │ (Quote & Teaser)
┌────────────────────────────────────▼───────────────────┐
│                   DEV TEAM SCOPE                       │
│  [Wompi Payment Gateway] ◄── [Checkout URL Sent]       │
│          │                                             │
│          ▼ (Payment Approved Webhook)                  │
│  [Webhook Delivery Router] ──► [Sends CSV/MD to User]  │
└────────────────────────────────────────────────────────┘
```

### Responsibility Matrix

| Area | Owner | Detailed Deliverables |
| :--- | :--- | :--- |
| **Data & Intent Brain** | **Us** | • Public registry harvesting (SECOP II Colombia, DGCP Dominican Republic)<br>• DNS MX mailbox verification & website live auditing<br>• Intent triggers (Contracts won, hiring footprint, regional expansion)<br>• Deduplication ledger across campaigns<br>• 5-Touch copywriting & Executive dossier compilation<br>• Asynchronous `OrderWorkerDaemon` |
| **Intake Channels** | **Dev Team** | • Web order form (React / Next.js / Vue)<br>• WhatsApp Business Bot (Twilio / Meta Cloud API / Gupshup)<br>• Instant user acknowledgement ("Processing your lead batch...") |
| **Message Broker** | **Dev Team** | • Redis Queue (Celery / BullMQ) or Google Cloud Pub/Sub topic `michito-orders`<br>• Enqueues incoming order payloads without blocking user HTTP threads |
| **Payment & Checkout** | **Dev Team** | • Wompi Colombia widget or checkout redirection<br>• Webhook receiver for `transaction.updated`<br>• Wompi SHA-256 integrity signature validation |
| **Delivery & Notification**| **Dev Team** | • Delivers 3-account sample teaser + price quote<br>• Delivers final signed download links (CSV + Markdown) upon payment confirmation |

---

## 2. Multi-Client Supported Campaigns

The engine natively supports all 7 production campaign profiles. The intake API / WhatsApp bot must provide a selector or detect user intent corresponding to these `campaign_id` values:

| Campaign ID | Target Client / Offering | Target Country | Default Cities | Target B2B Sectors |
| :--- | :--- | :---: | :--- | :--- |
| `tinkko_enterprise_offices` | Tinkko Coworking & Private Enterprise Suites | 🇨🇴 CO | Medellín, Bogotá | Technology, Legal, Finance, Consulting, Shared Services |
| `tinkko_dr_offices` | Tinkko DR Corporate Office Hubs | 🇩🇴 DO | Santo Domingo, Santiago | Tech Providers, Corporate Services, Exporters |
| `hebi` | Hebisend Logistics & E-Commerce Fulfillment | 🇨🇴 CO | Medellín, Bogotá, Cali | E-Commerce, Retail, Cosmetics, Apparel, Consumer Goods |
| `chiketto` | Bespoke Software, Web/Mobile Apps & Agentic AI | 🇨🇴 CO | Medellín, Bogotá | Logistics, Fintech, Healthtech, High-growth Startups |
| `blueoil` | Fuel, Lubricants & Heavy Machinery Fleet Fueling | 🇨🇴 CO | Medellín, Valle de Aburrá | Construction, Transport Fleets, Mining, Heavy Industry |
| `facility_services_b2b` | Facility Management, Corporate Cleaning & Security | 🇨🇴 CO | Medellín, Bogotá | Corporate Buildings, Educational Institutions, Hospitals |
| `warehouse_aburra_norte` | Industrial Parks, Logistics Lots & Warehouses | 🇨🇴 CO | Bello, Girardota, Copacabana | Distribution Hubs, Manufacturing, Import/Export |

---

## 3. Order Lifecycle State Machine

Orders progress through an immutable, event-driven state machine:

```
[queued] ──► [processing] ──► [awaiting_payment] ──► [paid] ──► [completed]
    │                               ▲
    │                               │
    └────── (if processing fails) ──┴──► [failed]
```

### State Definitions

1. **`queued`**:
   - Order created by Web or WhatsApp.
   - Enqueued into Redis / Pub/Sub. No heavy database locks.
2. **`processing`**:
   - Picked up by `OrderWorkerDaemon`.
   - Engine executes registry harvesting, MX verification, and website audit.
3. **`awaiting_payment`**:
   - Lead batch assembled, CSV and Markdown dossier written to disk/GCS.
   - Sample teaser (3 redacted accounts) generated.
   - Quote calculated (e.g., $20.000 COP per verified account).
   - Checkout URL presented to buyer via Web or WhatsApp.
4. **`paid`**:
   - Wompi webhook receives `status: "APPROVED"`.
   - Security integrity checksum verified.
   - System unlocks full download links.
5. **`completed`**:
   - Buyer receives delivery package (email dispatch, WhatsApp file attachment, or direct web download).
6. **`failed`**:
   - If a registry is unreachable or zero leads pass quality gates, error message logged, user alerted.

---

## 4. API & Message Queue Payload Contracts

### 4.1 Order Creation Request (Dev Team -> Engine)

**HTTP POST** `/api/v1/orders`  
*(Or Pub/Sub message pushed to topic `projects/<PROJECT>/topics/michito-orders`)*

```json
{
  "client": {
    "client_id": "cli_98124",
    "name": "Alejandro Restrepo",
    "email": "alejandro@grupoinversion.co",
    "phone": "+573001234567",
    "channel": "whatsapp"
  },
  "request": {
    "campaign_id": "tinkko_enterprise_offices",
    "country": "CO",
    "cities": ["Medellín", "Bogotá"],
    "limit": 50,
    "segment": "enterprise",
    "sector": "Tecnología y Servicios Compartidos",
    "keywords_include": ["software", "cloud", "consultoria"],
    "keywords_exclude": ["alimentos", "construccion"]
  }
}
```

### 4.2 Immediate Response (Synchronous, < 50ms)

```json
{
  "status": "success",
  "order_id": "ord_20261106_a89f3e",
  "order_status": "queued",
  "estimated_processing_seconds": 25,
  "message": "Order successfully queued for asynchronous intelligence extraction."
}
```

### 4.3 Order Document in Storage / Database (After Engine Processing)

```json
{
  "order_id": "ord_20261106_a89f3e",
  "status": "awaiting_payment",
  "client": {
    "name": "Alejandro Restrepo",
    "email": "alejandro@grupoinversion.co",
    "phone": "+573001234567",
    "channel": "whatsapp"
  },
  "request": {
    "campaign_id": "tinkko_enterprise_offices",
    "country": "CO",
    "city": "Medellín",
    "limit": 50
  },
  "payment": {
    "provider": "wompi",
    "status": "pending",
    "currency": "COP",
    "amount_in_cents": 100000000,
    "amount_display": "$1.000.000 COP",
    "checkout_url": "https://checkout.wompi.co/l/michito_ord_20261106_a89f3e",
    "transaction_id": null
  },
  "delivery": {
    "total_qualified": 50,
    "sample_teaser": [
      {
        "company_name": "Soluciones Digitales Avanzadas",
        "city": "Medellín",
        "sector": "Desarrollo de Software y Cloud",
        "decision_maker_title": "Gerente General",
        "has_contracts": true,
        "intent_level": "Alto (Adjudicación SECOP II Reciente)"
      },
      {
        "company_name": "Consultoría Estratégica Andina",
        "city": "Bogotá",
        "sector": "Consultoría de Negocios y Finanzas",
        "decision_maker_title": "Presidente Ejecutivo",
        "has_contracts": false,
        "intent_level": "Estándar"
      }
    ],
    "csv_path": "gs://michito-deliverables/tinkko_enterprise_offices/ord_20261106_a89f3e/prospects.csv",
    "dossier_path": "gs://michito-deliverables/tinkko_enterprise_offices/ord_20261106_a89f3e/executive_dossier.md"
  },
  "metrics": {
    "total_elapsed_seconds": 18.4,
    "candidates_evaluated": 184,
    "qualification_rate_percent": 27.2
  },
  "created_at": "2026-11-06T20:50:00Z",
  "updated_at": "2026-11-06T20:50:18Z"
}
```

---

## 5. Wompi Payment Webhook Contract

When the buyer pays the quote, Wompi sends an HTTP POST event to the Dev Team's webhook URL.

### 5.1 Webhook Payload Example

```json
{
  "event": "transaction.updated",
  "data": {
    "transaction": {
      "id": "129845-169820-29384",
      "amount_in_cents": 100000000,
      "reference": "ord_20261106_a89f3e",
      "currency": "COP",
      "status": "APPROVED",
      "payment_method_type": "PSE"
    }
  },
  "signature": {
    "checksum": "3b29c1d09e8471b6e4...",
    "properties": ["transaction.id", "transaction.status", "transaction.amount_in_cents"]
  },
  "timestamp": 1730926250
}
```

### 5.2 Dev Team Webhook Action Checklist

1. **Verify Integrity Checksum**:
   Compute `SHA-256(transaction.id + transaction.status + transaction.amount_in_cents + WOMPI_EVENTS_SECRET)` and compare with `signature.checksum`.
2. **Confirm Status**: Check `transaction.status == "APPROVED"`.
3. **Transition Order State**:
   Update order status in Firestore / Redis:
   ```python
   adapter.mark_order_paid(
       order_id=data["transaction"]["reference"],
       transaction_id=data["transaction"]["id"],
       amount_in_cents=data["transaction"]["amount_in_cents"]
   )
   ```
4. **Trigger Fulfillment**:
   Generate a pre-signed Cloud Storage URL (valid for 48 hours) or attach the files, and dispatch them to the buyer's WhatsApp or Email.

---

## 6. WhatsApp Conversational Interaction Blueprint

Below is the verbatim script and UX sequence the Dev Team must implement in the WhatsApp Bot:

### Touch 1: Intake & Parameter Confirmation
> **Bot**:  
> "¡Hola! Bienvenido al motor de Inteligencia B2B de **Michito**.  
> ¿Qué tipo de empresas necesitas prospectar hoy?  
>  
> [1] Oficinas Corporativas / Coworking (Tinkko)  
> [2] Logística & Envíos E-Commerce (Hebisend)  
> [3] Desarrollo de Software & Apps (Chiketto)  
> [4] Combustible & Lubricantes para Flotas (Blue Oil)  
> [5] Aseo & Mantenimiento Corporativo (Facility Services)  
> [6] Bodegas & Parques Industriales (Aburrá Norte)"

### Touch 2: Offloading Notification (Instant Asynchronous Handoff)
> *(User selects 1, City: Medellín, Quantity: 25)*  
>  
> **Bot**:  
> "**Recibido.** Hemos puesto a trabajar nuestros bots de búsqueda en SECOP II y registros mercantiles de Medellín.  
>  
> *Validando sitios web activos, teléfonos de representantes y servidores de correo corporativo...*  
> Te avisaremos en **~30 segundos** con una muestra de tus cuentas listas."

### Touch 3: Teaser Presentation & Price Quote (Awaiting Payment)
> **Bot**:  
> "**¡Tus 25 cuentas B2B han sido identificadas y verificadas!**  
>  
> Aquí tienes una vista previa confidencial:  
> • **Soluciones Digitales Avanzadas** (Medellín) — *Contrato público reciente de $450M adjudicado*  
> • **Consultoría Financiera Andina** (Medellín) — *Gerente General verificado, MX activo*  
> • **Ingeniería & Proyectos del Café** (Medellín) — *Búsqueda activa de vacantes en LinkedIn*  
>  
> **Paquete Completo:**  
> • 25 Contactos C-Level (Nombre, Celular directo, Email corporativo validado)  
> • Reporte de Contratos Públicos ganados  
> • Cadencia de 5 mensajes listos para copiar y enviar  
>  
> **Inversión:** $500.000 COP  
> **Paga seguro por PSE / Tarjeta aquí:** [https://checkout.wompi.co/l/ord_20261106_a89f3e](https://checkout.wompi.co/l/ord_20261106_a89f3e)"

### Touch 4: Deliverable Dispatch (Upon Wompi Webhook)
> **Bot**:  
> "**¡Pago confirmado! Gracias por tu compra.**  
>  
> Aquí tienes tus archivos listos para importar a tu CRM o outreach masivo:  
> [Descargar CSV para CRM (25 Leads)](https://storage.googleapis.com/michito-deliverables/prospects.csv)  
> [Descargar Dossier Ejecutivo y Cadencia de 5 Pasos (Markdown/PDF)](https://storage.googleapis.com/michito-deliverables/dossier.md)  
>  
> ¿Deseas solicitar otro lote para otra ciudad o industria?"

---

## 7. Local Testing & Verification Commands

To verify the pipeline locally before deployment:

```bash
# 1. Run Complete Automated Test Suite (373 tests across unit, integration, and e2e)
PYTHONPATH=backend ALLOW_STATUTORY_FALLBACK=true TESTING=1 venv/bin/pytest backend/tests/unit backend/tests/integration backend/tests/e2e -q

# 2. Build Web Client
npm run build --workspace=clients/web

# 3. Run a Dry-Run Prospecting Batch CLI
venv/bin/python backend/generate_prospects.py --campaign universal --limit 3 --dry-run

# 4. Start the Background Worker Daemon in Run-Once Mode
venv/bin/python backend/order_worker.py --once
```

---

## 8. Relational Data Model & Multi-Contact Intelligence

### 8.1 3NF Normalized Multi-Contact Architecture
Michito decouples statutory company registrations from individuals and contact channels using a normalized 3NF schema:
- **`companies` (`CompanyModel`)**: Statutory company identity, tax ID (NIT/RNC/RUC), legal business name, trade name, verified website, declared CIIU/ISIC activity, employee size, annual revenue bracket, active legal status, and registration date.
- **`individuals` (`IndividualModel`)**: Person identity, statutory full name, professional title, calibrated role category (`legal_representative`, `operations_director`, `general_manager`, `procurement_manager`, `commercial_director`), and operational decision-maker boolean flag.
- **`contact_channels` (`ContactChannelModel`)**: Specific communication channel linked to an individual and company:
  - `channel_type`: `email`, `mobile`, `landline_pbx`, `whatsapp`, `linkedin`
  - `channel_value`: Cleaned E.164 phone or lowercase email address
  - `channel_ownership`: `direct_personal`, `statutory_official`, `corporate_shared`, `law_firm_shared_channel`
  - `verification_source`: `soda_statutory_registry`, `dns_mx_socket`, `smtp_handshake`, `manual_operator`
  - `deliverability_status`: `verified_active`, `deliverable`, `undeliverable`, `unverified`

### 8.2 Shared Contact & Law Firm Footprint Intelligence
Many Latin American companies share legal representatives or statutory auditors who are external law firms or accounting agencies (e.g., Baker Tilly, KPMG, Deloitte, PwC, Brigard, Lloreda). Michito calculates `network_footprint_count` across all harvested companies:
- If a phone or email is associated with $\ge 5$ distinct companies, or belongs to a known legal/audit domain, Michito automatically sets:
  - `is_operational_decision_maker = False`
  - `role_category = "fiscal_auditor"` or `"external_counsel"`
  - `channel_ownership = "law_firm_shared_channel"`
- This guarantees clients reach true internal operational leaders rather than external statutory signatories.

### 8.3 Tiered Freshness TTL & Fast JIT Verification
Cached lead data decays according to differentiated lifespans:
1. **Statutory Company Profile**: 365 days TTL (NIT, corporate registration).
2. **Central Headquarters PBX / Landline**: 180 days TTL.
3. **Direct Mobile & MX Deliverability**: 60 days TTL.
4. **Just-In-Time (JIT) Verification**: At order fulfillment time, for any cached record older than 60 days, Michito executes a 50ms async non-blocking DNS MX verification check. If deliverable, `verified_at` is updated to current timestamp; if undeliverable, the stale record is discarded and freshly harvested.

---

## 9. Strategic Enhancements & Zero-Drop Reliability Architecture

Michito incorporates five major architectural pillars designed to eliminate silent geographic defaulting, maximize deliverable lead volume in niche queries, and protect fulfillment performance:

### 9.1 Explicit Spatial Disambiguation & Geographic Integrity
- **Homonym Disambiguation**: Resolves ambiguous locations (e.g. solitary "Santiago") by requiring explicit confirmation: Santiago de Cali 🇨🇴 vs. Santiago de los Caballeros 🇩🇴.
- **Unsupported Jurisdiction Boundaries**: Detects requests for out-of-scope countries (Chile 🇨🇱, Mexico, Argentina, Peru, Spain), immediately notifying the buyer with supported coverage options (Colombia 🇨🇴, Dominican Republic 🇩🇴, Ecuador 🇪🇨) instead of silently defaulting.
- **Client Blank State**: Step 1 in the wizard starts completely unselected, forcing explicit intent confirmation via 1-click geographic chips.

### 9.2 Autonomous Website Contact Extractor
- When a company entity is discovered in statutory registries, the engine asynchronously crawls common corporate contact endpoints:
  `{domain}/contacto`, `{domain}/contactenos`, `{domain}/nosotros`, `{domain}/contact-us`.
- Identifies direct procurement/commercial emails (`ventas@`, `comercial@`, `contacto@`, `compras@`) and mobile numbers (+57 3xx, +1 809/829/849, +593 9xx).
- Automatically converts landline PBX records into direct WhatsApp outreach channels when mobile numbers are validated.

### 9.3 Dynamic Concentric Geolocation Engine
- For ultra-niche queries (e.g. specialized medical equipment or industrial rigging) where a single city's universe is small, Michito automatically cascades across concentric rings:
  - **Ring 0 (Exact City Match)**: Sourced within the requested municipality.
  - **Ring 1 (Metropolitan Area Match)**: Extends up to 25 km into contiguous valley municipalities (e.g., Medellín -> Envigado, Itagüí, Sabaneta, Bello).
  - **Ring 2 (Regional Expansion Match)**: Broadens across department/provincial hubs.
  - **National Match**: Sourced from nationwide verified distributors if local inventory is exhausted.
- Every lead in CSV, Excel (.xlsx), and Web Teasers is tagged with its fulfillment match type and concentric ring badge.

### 9.4 Token-Bucket Rate Limiter & Circuit Breaker
- **DGCP 🇩🇴 Limiter**: Strictly capped at 0.9 requests/second (54 req/min) to respect the DGCP 60 req/min firewall threshold.
- **SECOP SODA 🇨🇴 Limiter**: Managed at 5.0 requests/second with burst handling.
- **Self-Healing Circuit Breaker**: State-machine (`CLOSED`, `OPEN`, `HALF_OPEN`) that immediately trips upon HTTP 429 and enters a 20–30s cooldown before safely probing for recovery, preventing catastrophic batch failures.

### 9.5 Buyer Geographic Scope Selector & Fair Billing Visualizer
- **Scope Selector in Wizard (Step 2)**: Buyers choose their expansion preference:
  - *Strict Municipality (`strict_city`)*: Strict city boundaries; halts if local verified inventory is smaller than batch.
  - *Metropolitan Valley (`metro_area` — Recommended)*: Expands up to 25 km radius.
  - *National Expansion (`national`)*: Maximum volume across nationwide verified suppliers.
- **Dispute-Protected Fair Billing**: Zero percentage or "100% guarantee" marketing claims. When a niche order yields fewer leads than requested, an interactive invoice adjustment visually credits unfilled volume automatically so buyers only pay for verified accounts delivered.

### 9.6 Off-Peak Nightly Pre-Warming Engine
- Containerized Cloud Run Job (`michito-cache-prewarmer`) triggered by Google Cloud Scheduler daily at **2:00 AM America/Bogota COT (`0 2 * * *`)**.
- Pre-populates the Cloud SQL PostgreSQL Lakehouse mirror across top commercial hubs in 🇨🇴, 🇩🇴, and 🇪🇨 with live registry standing, website audit data, and verified MX hostnames, dropping daytime order execution times from 90s to under 5s.

### 9.7 Admin Observability, Runtime Tuning & HITL Endpoints (Active)
- **Hot-Reloadable Runtime Settings (`GET/PATCH /api/v1/admin/settings`)**: PostgreSQL-backed `system_settings` table (60s TTL cache, `DB -> .env -> default`) allowing live tuning of `relevance_min_confidence`, `relevance_max_rounds`, `hitl_hold_zero_yield_orders`, and `hitl_high_rejection_rate_pct` without container redeployment.
- **HITL Review Queue (`GET /api/v1/admin/hitl`, `POST /api/v1/admin/hitl/{review_id}/resolve`)**: Structured `hitl_review_items` persistence capturing `relevance_audit` stats, rejected/borderline samples, and operator resolutions.
- **Web-Based Log Inspector (`/admin/logs`) & Yield Funnels (`/admin/dashboards`)**: Authenticated admin telemetry comparing statutory candidate yield, website crawling discovery, MX mailbox validity, and Lakehouse cache hit ratio (< 5s) vs. live scraping (30–55s).

### 9.8 Tiered Slack Alerting & Actionable HITL Architecture (Active)
- Partitions outbound webhooks across dedicated Slack channels to prevent alarm fatigue:
  1. `#michito-alerts` (`ALERT_WEBHOOK_URL` — P0 / Urgent): Circuit breaker trips, payment reconciliation failures, Cloud Run task crashes.
  2. `#michito-hitl-reviews` (`HITL_REVIEW_WEBHOOK_URL` — P1 / Exception-Only Actionable): Single aggregated card per order on `zero_yield`/`low_yield`, `high_contamination`, `borderline_leads`, or `reviewer_fallback`; falls back to `ALERT_WEBHOOK_URL` if unset. Zero-lead orders hold in `pending_hitl_review` with a reassuring executive buyer status card instead of an immediate failure notice.
  3. `#michito-orders-feed` (`ORDERS_FEED_WEBHOOK_URL` — P2 / Commercial): Non-urgent stream of incoming orders, qualified previews, and successful deliveries.
  4. `#michito-prewarm-digest` (P3 / Maintenance): 2:00 AM off-peak cache pre-warming summary.




