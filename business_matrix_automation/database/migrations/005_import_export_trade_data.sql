-- Migration 005: Import & Export Trade Intelligence (EIDB, FTSPCC, FTPA)
-- Stores Import-wise and Export-wise trade records across the three Commerce departments.

USE business_matrix;

CREATE TABLE IF NOT EXISTS import_export_trade_data (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    department VARCHAR(32) NOT NULL,
    trade_type VARCHAR(16) NOT NULL,
    hs_code VARCHAR(32) NOT NULL DEFAULT '',
    commodity VARCHAR(255) NOT NULL,
    partner_country VARCHAR(128) NOT NULL,
    region VARCHAR(128) NOT NULL DEFAULT 'Global',
    period VARCHAR(64) NOT NULL DEFAULT 'FY 2025-26',
    value_usd_mn DOUBLE NOT NULL DEFAULT 0,
    value_inr_cr DOUBLE NOT NULL DEFAULT 0,
    quantity VARCHAR(64) NOT NULL DEFAULT '',
    yoy_growth_pct DOUBLE NOT NULL DEFAULT 0,
    share_pct DOUBLE NOT NULL DEFAULT 0,
    dept_dimension VARCHAR(128) NOT NULL DEFAULT '',
    notes TEXT NULL,
    created_by VARCHAR(160) NOT NULL DEFAULT '',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_ie_dept_flow (department, trade_type),
    INDEX idx_ie_country (partner_country),
    INDEX idx_ie_period (period)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
