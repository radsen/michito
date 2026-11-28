"""
End-to-end enrichment integration test for WebsiteContactExtractor in Universal Prospecting Use Case.
"""

from unittest.mock import MagicMock
from src.application.use_cases.generate_prospects_use_case import GenerateProspectsUseCase
from src.domain.entities.universal_prospecting_request import (
    UniversalProspectingRequest,
    LocationAllocation,
)


def test_enrichment_qualifies_candidate_with_missing_registry_phone():
    """
    Verifies that an active company whose commercial registry lacked a direct phone
    is enriched via WebsiteAuditor deep extraction and qualified with multi-contact attributes.
    """
    mock_harvester = MagicMock()
    mock_harvester.fetch_candidates.return_value = [
        {
            "nit": "900999888",
            "company_name": "CARIBBEAN LOCKERS SAS",
            "city": "Santo Domingo",
            "department": "Distrito Nacional",
            "email": "notificaciones@externallegal.com",
            "phone": "",  # Missing registry phone!
            "website": "https://caribbeanlockers.com.do",
            "ciiu_code": "3100",
        }
    ]

    mock_auditor = MagicMock()
    mock_auditor.audit_and_extract.return_value = (
        True,
        "https://caribbeanlockers.com.do",
        "Portal Activo Verificado",
        {
            "emails": ["ventas@caribbeanlockers.com.do", "info@caribbeanlockers.com.do"],
            "phones": ["+1 809 555 1234"],
            "whatsapp": "+18095551234",
            "primary_email": "ventas@caribbeanlockers.com.do",
            "primary_phone": "+1 809 555 1234",
            "sales_emails": ["ventas@caribbeanlockers.com.do"],
            "procurement_emails": [],
            "executive_emails": [],
            "general_emails": ["info@caribbeanlockers.com.do"],
            "additional_emails": ["info@caribbeanlockers.com.do"],
            "additional_phones": [],
            "mobile_phones": ["+1 809 555 1234"],
            "landline_phones": [],
        }
    )
    mock_auditor.audit.return_value = (True, "https://caribbeanlockers.com.do", "Portal Activo Verificado")

    use_case = GenerateProspectsUseCase(
        harvester_dr=mock_harvester,
        web_auditor=mock_auditor,
        verify_mx_fn=lambda em: (True, "aspmx.l.google.com"),
    )

    req = UniversalProspectingRequest(
        offer_description="Lockers metálicos y casilleros",
        sectors=["manufacturing_industrial"],
        locations=[
            LocationAllocation(country="DO", region="Distrito Nacional", city="Santo Domingo", allocated_leads=1)
        ],
        keywords_include=["lockers"],
        total_leads=1,
        tier=2,
    )

    res = use_case.execute(campaign="custom", universal_request=req)
    leads = res["leads"]
    assert len(leads) == 1
    lead = leads[0]
    assert lead["nit"] == "900999888"
    assert "809" in lead["phone"]
    assert lead["email"] == "ventas@caribbeanlockers.com.do"
    assert "info@caribbeanlockers.com.do" in lead["additional_emails"]
    assert lead["contact_source"] == "Website Contact Crawler"
