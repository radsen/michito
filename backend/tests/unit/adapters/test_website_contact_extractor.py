"""
Unit tests for WebsiteAuditor multi-country phone extraction, WhatsApp harvesting,
intent classification, deep crawling, and parallel batch enrichment (Phase 2 / Pillar 1).
"""

import pytest
from src.adapters.verifiers.website_auditor import WebsiteAuditor


@pytest.fixture
def auditor():
    return WebsiteAuditor(timeout=1.5)


def test_extract_whatsapp_links(auditor):
    html = """
    <html>
        <body>
            <a href="https://wa.me/573001234567?text=Hola">Escríbenos a WhatsApp</a>
            <p>Atención inmediata por chat.</p>
        </body>
    </html>
    """
    contacts = auditor.extract_contacts_from_html(html, target_domain="empresa.com")
    assert contacts["whatsapp"] == "+573001234567"
    assert "+573001234567" in contacts["phones"]
    assert contacts["primary_phone"] == "+573001234567"


def test_extract_dominican_republic_contacts(auditor):
    html = """
    <div>
        <h2>Oficina Principal Santo Domingo</h2>
        <p>Teléfono: (809) 555-1234</p>
        <p>WhatsApp Comercial: +1 829 777 8888</p>
        <a href="mailto:ventas@caribbeanlockers.com.do">Cotizaciones</a>
        <a href="mailto:info@caribbeanlockers.com.do">Información General</a>
    </div>
    """
    contacts = auditor.extract_contacts_from_html(html, target_domain="caribbeanlockers.com.do")
    assert any("809" in p for p in contacts["phones"])
    assert any("829" in p for p in contacts["phones"])
    assert "ventas@caribbeanlockers.com.do" in contacts["sales_emails"]
    assert contacts["primary_email"] == "ventas@caribbeanlockers.com.do"
    assert "info@caribbeanlockers.com.do" in contacts["additional_emails"]


def test_extract_ecuador_contacts(auditor):
    html = """
    <footer>
        <p>Quito, Ecuador - Av. Amazonas y República</p>
        <p>PBX: +593 2 234 5678</p>
        <p>Móvil / WhatsApp: +593 99 123 4567</p>
        <a href="mailto:comercial@agroecuador.ec">Ventas</a>
        <a href="mailto:compras@agroecuador.ec">Licitaciones y Proveedores</a>
    </footer>
    """
    contacts = auditor.extract_contacts_from_html(html, target_domain="agroecuador.ec")
    assert any("593" in p for p in contacts["phones"])
    assert any("99" in p for p in contacts["mobile_phones"])
    assert "comercial@agroecuador.ec" in contacts["sales_emails"]
    assert "compras@agroecuador.ec" in contacts["procurement_emails"]


def test_intent_email_classification(auditor):
    html = """
    <ul>
        <li><a href="mailto:ventas@soluciones.co">Ventas</a></li>
        <li><a href="mailto:compras@soluciones.co">Proveedores</a></li>
        <li><a href="mailto:gerencia@soluciones.co">Presidencia</a></li>
        <li><a href="mailto:contacto@soluciones.co">PBX</a></li>
    </ul>
    """
    contacts = auditor.extract_contacts_from_html(html, target_domain="soluciones.co")
    assert "ventas@soluciones.co" in contacts["sales_emails"]
    assert "compras@soluciones.co" in contacts["procurement_emails"]
    assert "gerencia@soluciones.co" in contacts["executive_emails"]
    assert "contacto@soluciones.co" in contacts["general_emails"]
    # Primary email should prioritize commercial/sales
    assert contacts["primary_email"] == "ventas@soluciones.co"
    # Additional emails should have all others
    assert len(contacts["additional_emails"]) == 3


def test_merge_contact_dicts(auditor):
    home_contacts = {
        "emails": ["info@constructora.com"],
        "phones": ["+57 604 444 0000"],
        "whatsapp": "",
        "primary_email": "info@constructora.com",
        "primary_phone": "+57 604 444 0000",
        "sales_emails": [],
        "procurement_emails": [],
        "executive_emails": [],
        "general_emails": ["info@constructora.com"],
        "additional_emails": [],
        "additional_phones": [],
        "mobile_phones": [],
        "landline_phones": ["+57 604 444 0000"],
    }
    subpage_contacts = {
        "emails": ["ventas@constructora.com", "info@constructora.com"],
        "phones": ["+57 310 999 8888"],
        "whatsapp": "+573109998888",
        "primary_email": "ventas@constructora.com",
        "primary_phone": "+57 310 999 8888",
        "sales_emails": ["ventas@constructora.com"],
        "procurement_emails": [],
        "executive_emails": [],
        "general_emails": ["info@constructora.com"],
        "additional_emails": ["info@constructora.com"],
        "additional_phones": [],
        "mobile_phones": ["+57 310 999 8888"],
        "landline_phones": [],
    }

    merged = auditor.merge_contact_dicts(home_contacts, subpage_contacts)
    assert "ventas@constructora.com" in merged["emails"]
    assert "info@constructora.com" in merged["emails"]
    assert "+57 310 999 8888" in merged["phones"]
    assert "+57 604 444 0000" in merged["phones"]
    assert merged["whatsapp"] == "+573109998888"
    assert len(merged["additional_emails"]) >= 1


def test_batch_audit_and_extract_empty_graceful(auditor):
    results = auditor.batch_audit_and_extract([])
    assert results == {}
