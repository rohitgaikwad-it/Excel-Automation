-- Business Matrix Platform - Unified MySQL 8.x Schema Script
-- Preserves all existing tables (`business_ideas`, `international_business_ideas`,
-- `economic_sectors`, `business_categories`, `business_subcategories`, etc.)
-- and exposes the `indian_business_ideas` VIEW backed by `business_ideas`.

CREATE DATABASE IF NOT EXISTS business_matrix
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

USE business_matrix;

SOURCE database/schema.sql;
SOURCE database/international_schema.sql;
SOURCE database/migrations/003_integrated_platform_schema.sql;
SOURCE database/migrations/004_two_section_excel_integration.sql;
SOURCE database/migrations/005_import_export_trade_data.sql;

CREATE OR REPLACE VIEW indian_business_ideas AS
SELECT
    id,
    excel_sr_no AS sr_no,
    COALESCE(NULLIF(business_name, ''), subcategory) AS business_name,
    COALESCE(economic_sector, '') AS economic_sector,
    category,
    subcategory,
    COALESCE(NULLIF(business_type, ''), scale_of_business) AS business_type,
    COALESCE(business_description, '') AS business_description,
    investment_required,
    scale_of_business,
    requirement_of_business AS business_requirements,
    COALESCE(source_state, '') AS source_state,
    COALESCE(source_city, '') AS source_city,
    machinery_and_equipment AS machinery_equipment,
    raw_material_requirement AS raw_material,
    employment,
    skills_required,
    CONCAT_WS(' | ', NULLIF(government_policies, ''), NULLIF(government_subsidies, ''), NULLIF(government_funds, '')) AS government_schemes,
    ai_implementation,
    robots_used,
    COALESCE(source_url, '') AS source_url,
    research_date,
    approval_status,
    record_source,
    verification_status,
    location,
    capital_investment,
    source_of_finance,
    bank_loan_facilities,
    government_policies,
    government_funds,
    financial_assistance,
    government_subsidies,
    documents_required,
    area,
    technology_required,
    created_at,
    updated_at
FROM business_ideas;
