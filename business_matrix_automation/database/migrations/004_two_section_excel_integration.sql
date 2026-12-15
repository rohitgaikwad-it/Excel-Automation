-- Migration 004: Two-Section Excel Automation & Web Dashboard Integration
-- Preserves all existing rows in `business_ideas` (20k+) and `international_business_ideas`.
-- Exposes `indian_business_ideas` SQL VIEW backed by `business_ideas` (zero row duplication)
-- and adds `excel_upload_logs` for Indian & International upload tracking and failed-row reporting.

USE business_matrix;

CREATE TABLE IF NOT EXISTS excel_upload_logs (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    section VARCHAR(32) NOT NULL,
    filename VARCHAR(255) NOT NULL,
    file_type VARCHAR(16) NOT NULL,
    total_rows INT NOT NULL DEFAULT 0,
    inserted_count INT NOT NULL DEFAULT 0,
    duplicate_count INT NOT NULL DEFAULT 0,
    failed_count INT NOT NULL DEFAULT 0,
    failed_records_json LONGTEXT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'COMPLETED',
    error_message TEXT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_excel_upload_section (section),
    INDEX idx_excel_upload_status (status),
    INDEX idx_excel_upload_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
