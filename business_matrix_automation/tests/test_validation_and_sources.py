"""Tests for JSON validation, domain validation, and source verification rules."""

from __future__ import annotations

import unittest

from research.source_verification import SourceVerifier, classify_url_verification
from research.web_research import WebResearchBundle, WebSourceSnippet
from validation.data_validator import DataValidator
from validation.json_validator import SourceAttributionItem, parse_and_validate_json


class TestValidationAndSources(unittest.TestCase):
    def test_parse_and_validate_json_with_fences_and_normalization(self) -> None:
        raw = """```json
        {
          "scale_of_business": "Medium (MSME)",
          "requirement_of_business": "Industrial shed, DPIIT license, CNC welding",
          "investment_required": "₹5.50 Cr - ₹7.00 Cr",
          "capital_investment": "Fixed: ₹4.20 Cr; Working: ₹1.80 Cr",
          "source_of_finance": "Promoter Equity & SIDBI Term Loan",
          "bank_loan_facilities": "SIDBI SMILE, CGTMSE",
          "government_policies": "DAP 2020, Maharashtra Defence Policy",
          "government_funds": "iDEX DIF, DRDO TDF",
          "financial_assistance": "Interest subvention under Maharashtra PSI",
          "government_subsidies": "Maharashtra PSI 2019 SGST Refund",
          "documents_required": "DPIIT Industrial License, MHA Clearance, MPCB CTE/CTO",
          "area": "15,000 sq. ft.",
          "location": "Pune (Chakan MIDC), Nashik (Ambad MIDC), Maharashtra, India",
          "machinery_and_equipment": "CNC Fiber Laser, Press Brake",
          "raw_material_requirement": "Ballistic steel plates",
          "employment": "35 personnel",
          "skills_required": "AWS D1.1 welding, CAD/CAM",
          "technology_required": "Siemens NX, SAP ERP",
          "ai_implementation": "no",
          "robots_used": "YES",
          "source_attributions": [
            {
              "information_field": "Government policies",
              "source_name": "Department of Defence Production",
              "source_url": "https://ddpmod.gov.in/",
              "is_estimate": false
            }
          ]
        }
        ```"""

        payload, sources = parse_and_validate_json(raw)
        self.assertEqual(payload.ai_implementation, "No")
        self.assertEqual(payload.robots_used, "Yes")
        self.assertEqual(len(sources), 1)

        validator = DataValidator()
        result = validator.validate_payload(
            "Defence Manufacturing & Military Supplies",
            "Military Armoured Vehicles Rural & Frugal Solutions",
            payload,
        )
        self.assertTrue(result.is_valid)
        self.assertTrue(result.normalized_data["investment_required"].startswith("Estimated (Research-Based):"))

    def test_invalid_binary_field_raises_validation_error(self) -> None:
        raw = '{"ai_implementation": "Maybe", "robots_used": "No"}'
        with self.assertRaises(ValueError):
            parse_and_validate_json(raw)

    def test_source_verification_never_marks_estimates_verified(self) -> None:
        self.assertEqual(classify_url_verification("https://msme.gov.in/schemes", is_estimate=False), "Verified")
        self.assertEqual(
            classify_url_verification("https://msme.gov.in/schemes", is_estimate=True),
            "Pending Verification",
        )
        self.assertEqual(
            classify_url_verification("https://example-blog.com/guide", is_estimate=False),
            "Partially Verified",
        )

        verifier = SourceVerifier()
        bundle = WebResearchBundle(
            category="Defence",
            subcategory="Frugal Vehicles",
            snippets=[
                WebSourceSnippet(
                    title="iDEX Official Portal",
                    url="https://idex.gov.in/",
                    snippet="Defence innovation grants",
                    query="test",
                )
            ],
        )
        records = verifier.build_source_records(
            sr_no="3",
            category="Defence",
            subcategory="Frugal Vehicles",
            researched_data={"investment_required": "Estimated: ₹5 Cr", "capital_investment": "Estimated: ₹4 Cr"},
            web_bundle=bundle,
            ai_sources=[
                SourceAttributionItem(
                    information_field="Investment required",
                    source_name="Project Estimate",
                    source_url="https://msme.gov.in/",
                    is_estimate=True,
                )
            ],
        )
        statuses_by_field = {r["information_field"]: r["verification_status"] for r in records}
        self.assertEqual(statuses_by_field["Policies / Schemes / Industry Reference"], "Verified")
        self.assertEqual(statuses_by_field["Investment required"], "Pending Verification")


if __name__ == "__main__":
    unittest.main()
