from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient

from src.entrypoints.api.main import app, sql_adapter
from src.adapters.db.models import (
    AdminOtpChallengeModel,
    AdminAuthRateLimitModel,
    CompanyModel,
    ContactChannelModel,
    CompanyChannelLinkModel,
    HitlReviewItemModel,
)


@pytest.fixture(autouse=True)
def clean_tables(monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "super-secret-admin")
    monkeypatch.setenv("ADMIN_ALLOWED_EMAILS", "ops@chiketto.co,founder@chiketto.co")
    monkeypatch.setenv("TESTING", "1")
    with sql_adapter._get_session() as session:
        session.query(AdminOtpChallengeModel).delete()
        session.query(AdminAuthRateLimitModel).delete()
        session.query(CompanyChannelLinkModel).delete()
        session.query(ContactChannelModel).delete()
        session.query(CompanyModel).delete()
        session.query(HitlReviewItemModel).delete()
        session.commit()
    yield


def test_query_param_admin_key_is_rejected():
    client = TestClient(app)
    res = client.get("/api/v1/admin/settings?admin_key=super-secret-admin")
    assert res.status_code == 401


def test_option_a_2fa_login_cookie_audit_and_logout():
    client = TestClient(app)
    captured_otp = {"code": ""}

    def fake_dispatch(email: str, code: str, client_ip: str) -> str:
        captured_otp["code"] = code
        return "dev_console"

    # Reject non-allowlisted email even with valid passphrase
    r_bad = client.post(
        "/api/v1/admin/auth/request-otp",
        json={"email": "intruder@gmail.com", "passphrase": "super-secret-admin"},
    )
    assert r_bad.status_code == 401

    # Valid allowlisted email + passphrase -> dispatches 6-digit OTP
    with patch("src.application.services.admin_auth_service._dispatch_otp_email", side_effect=fake_dispatch):
        r_req = client.post(
            "/api/v1/admin/auth/request-otp",
            json={"email": "ops@chiketto.co", "passphrase": "super-secret-admin"},
        )
    assert r_req.status_code == 200
    body = r_req.json()
    assert body["status"] == "otp_sent"
    assert "code" not in body  # OTP must NEVER leak in HTTP response
    assert len(captured_otp["code"]) == 6
    challenge_id = body["challenge_id"]

    # Wrong OTP fails
    r_wrong = client.post(
        "/api/v1/admin/auth/verify-otp",
        json={"challenge_id": challenge_id, "email": "ops@chiketto.co", "code": "000000"},
    )
    assert r_wrong.status_code == 401

    # Correct OTP sets HttpOnly session cookie & authenticates
    r_ok = client.post(
        "/api/v1/admin/auth/verify-otp",
        json={"challenge_id": challenge_id, "email": "ops@chiketto.co", "code": captured_otp["code"]},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["operator_email"] == "ops@chiketto.co"
    assert "michito_admin_session" in r_ok.cookies

    # Replaying same OTP fails (single-use)
    r_replay = client.post(
        "/api/v1/admin/auth/verify-otp",
        json={"challenge_id": challenge_id, "email": "ops@chiketto.co", "code": captured_otp["code"]},
    )
    assert r_replay.status_code == 401

    # Session endpoint & protected admin endpoint work via HttpOnly cookie alone (no X-Admin-Api-Key header)
    r_sess = client.get("/api/v1/admin/auth/session")
    assert r_sess.status_code == 200
    assert r_sess.json()["operator_email"] == "ops@chiketto.co"

    # HITL resolution attributes real operator email from signed cookie
    hitl = sql_adapter.create_hitl_review_item(order_id="ord_audit_1", triggers=["zero_yield"])
    r_resolve = client.post(
        f"/api/v1/admin/hitl/{hitl['review_id']}/resolve",
        json={"action": "dismiss"},
    )
    assert r_resolve.status_code == 200
    assert r_resolve.json()["item"]["resolved_by"] == "ops@chiketto.co"

    # Logout clears session cookie
    r_out = client.post("/api/v1/admin/auth/logout")
    assert r_out.status_code == 200
    assert client.get("/api/v1/admin/auth/session").status_code == 401


def test_admin_auth_brute_force_lockout():
    client = TestClient(app)
    for _ in range(5):
        r = client.post(
            "/api/v1/admin/auth/request-otp",
            json={"email": "ops@chiketto.co", "passphrase": "wrong"},
        )
        assert r.status_code == 401

    # 6th attempt must be rate-limited (429) even with valid credentials
    r_locked = client.post(
        "/api/v1/admin/auth/request-otp",
        json={"email": "ops@chiketto.co", "passphrase": "super-secret-admin"},
    )
    assert r_locked.status_code == 429


def test_lakehouse_enrichment_audit_and_qa_actions():
    client = TestClient(app)
    now = datetime.now(timezone.utc)

    with sql_adapter._get_session() as session:
        c1 = CompanyModel(
            company_id="CO_900111222",
            tax_id="900111222",
            country="CO",
            legal_name="ACME LOGISTICA SAS",
            clean_name="acme logistica",
            municipality="Medellín",
            primary_ciiu="4923",
            website_url="https://acmelogistica.com.co",
            website_status="ONLINE_ACTIVE_HTTP200",
            business_summary="Transporte y logística corporativa en Medellín",
            semantic_confidence=94.0,
            enrichment_priority=100,
            enrichment_status="enriched",
            enrichment_source="dns_probe",
            enriched_at=now - timedelta(hours=3),
        )
        c2 = CompanyModel(
            company_id="DO_131555666",
            tax_id="131555666",
            country="DO",
            legal_name="LOCKERS CARIBE SRL",
            clean_name="lockers caribe",
            municipality="Santo Domingo",
            enrichment_priority=100,
            enrichment_status="pending",
        )
        ch1 = ContactChannelModel(
            channel_id="ch_email_1",
            channel_type="email",
            normalized_value="ventas@acmelogistica.com.co",
            raw_value="ventas@acmelogistica.com.co",
            verification_state="smtp_deliverable",
            mx_host="aspmx.l.google.com",
            suppressed_opt_out=False,
        )
        link1 = CompanyChannelLinkModel(
            link_id="ccl_CO_900111222_ch_email_1",
            company_id="CO_900111222",
            channel_id="ch_email_1",
            channel_usage="sales_inbox",
        )
        session.add_all([c1, c2, ch1, link1])
        session.commit()

    headers = {"X-Admin-Api-Key": "super-secret-admin"}
    r = client.get("/api/v1/admin/enrichment?page=1&page_size=10", headers=headers)
    assert r.status_code == 200
    d = r.json()
    assert d["summary"]["total_companies"] == 2
    assert d["summary"]["enriched_total"] == 1
    assert d["summary"]["enriched_last_24h"] == 1
    assert d["summary"]["p0_queue_pending"] == 1
    assert len(d["analytics"]["by_country"]) == 2
    assert d["analytics"]["by_source"] == [{"source": "dns_probe", "count": 1}]
    assert d["companies"][0]["company_id"] == "CO_900111222"
    assert d["companies"][0]["email_count"] == 1

    # QA Action 1: Suppress channel (Habeas Data opt-out)
    r_opt = client.post(
        "/api/v1/admin/enrichment/CO_900111222/action",
        headers=headers,
        json={"action": "suppress_channel", "channel_id": "ch_email_1"},
    )
    assert r_opt.status_code == 200

    # QA Action 2: Reject bad domain
    r_rej = client.post(
        "/api/v1/admin/enrichment/CO_900111222/action",
        headers=headers,
        json={"action": "reject_domain"},
    )
    assert r_rej.status_code == 200
    assert r_rej.json()["result"]["enrichment_status"] == "no_website_confirmed"
    assert r_rej.json()["result"]["website_url"] == ""

    # Confirm email_count is now 0 (suppressed) and website cleared
    r_after = client.get("/api/v1/admin/enrichment?search=900111222", headers=headers)
    comp_after = r_after.json()["companies"][0]
    assert comp_after["website_url"] == ""
    assert comp_after["email_count"] == 0
    assert comp_after["channels"][0]["suppressed_opt_out"] is True
