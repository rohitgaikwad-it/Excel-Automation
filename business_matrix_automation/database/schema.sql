-- Business Matrix Automation - MySQL 8.0 Schema
-- Database: business_matrix

CREATE DATABASE IF NOT EXISTS business_matrix
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

USE business_matrix;

CREATE TABLE IF NOT EXISTS business_ideas (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    excel_sr_no VARCHAR(64) NOT NULL,
    record_hash CHAR(64) NOT NULL,
    category VARCHAR(255) NOT NULL,
    subcategory VARCHAR(255) NOT NULL,
    scale_of_business TEXT NOT NULL,
    requirement_of_business LONGTEXT NOT NULL,
    investment_required TEXT NOT NULL,
    capital_investment LONGTEXT NOT NULL,
    source_of_finance LONGTEXT NOT NULL,
    bank_loan_facilities LONGTEXT NOT NULL,
    government_policies LONGTEXT NOT NULL,
    government_funds LONGTEXT NOT NULL,
    financial_assistance LONGTEXT NOT NULL,
    government_subsidies LONGTEXT NOT NULL,
    documents_required LONGTEXT NOT NULL,
    area TEXT NOT NULL,
    location TEXT NOT NULL,
    machinery_and_equipment LONGTEXT NOT NULL,
    raw_material_requirement LONGTEXT NOT NULL,
    employment TEXT NOT NULL,
    skills_required LONGTEXT NOT NULL,
    technology_required LONGTEXT NOT NULL,
    ai_implementation VARCHAR(10) NOT NULL DEFAULT 'No',
    robots_used VARCHAR(10) NOT NULL DEFAULT 'No',
    verification_status VARCHAR(50) NOT NULL DEFAULT 'Pending Verification',
    ai_provider VARCHAR(50) NULL,
    ai_model VARCHAR(100) NULL,
    workbook_path VARCHAR(512) NULL,
    excel_row_number INT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_business_ideas_record_hash (record_hash),
    INDEX idx_business_ideas_cat_sub (category, subcategory),
    INDEX idx_business_ideas_sr_no (excel_sr_no),
    INDEX idx_business_ideas_verification (verification_status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS research_sources (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    business_idea_id BIGINT NOT NULL,
    excel_sr_no VARCHAR(64) NOT NULL,
    category VARCHAR(255) NOT NULL,
    subcategory VARCHAR(255) NOT NULL,
    information_field VARCHAR(150) NOT NULL,
    source_name VARCHAR(255) NOT NULL,
    source_url TEXT NOT NULL,
    verification_status VARCHAR(50) NOT NULL DEFAULT 'Pending Verification',
    research_date DATE NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_research_sources_idea
        FOREIGN KEY (business_idea_id) REFERENCES business_ideas(id)
        ON DELETE CASCADE,
    INDEX idx_research_sources_idea_id (business_idea_id),
    INDEX idx_research_sources_status (verification_status),
    INDEX idx_research_sources_cat_sub (category, subcategory)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS research_logs (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    business_idea_id BIGINT NULL,
    batch_id VARCHAR(64) NULL,
    excel_sr_no VARCHAR(64) NOT NULL,
    category VARCHAR(255) NOT NULL,
    subcategory VARCHAR(255) NOT NULL,
    ai_provider VARCHAR(50) NOT NULL,
    ai_model VARCHAR(100) NOT NULL,
    status VARCHAR(32) NOT NULL,
    duration_ms INT NULL,
    error_message TEXT NULL,
    warnings_json TEXT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_research_logs_idea
        FOREIGN KEY (business_idea_id) REFERENCES business_ideas(id)
        ON DELETE SET NULL,
    INDEX idx_research_logs_batch (batch_id),
    INDEX idx_research_logs_status (status),
    INDEX idx_research_logs_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS processing_status (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    record_hash CHAR(64) NOT NULL,
    excel_sr_no VARCHAR(64) NOT NULL,
    category VARCHAR(255) NOT NULL,
    subcategory VARCHAR(255) NOT NULL,
    workbook_path VARCHAR(512) NULL,
    excel_row_number INT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
    retry_count INT NOT NULL DEFAULT 0,
    last_error TEXT NULL,
    batch_id VARCHAR(64) NULL,
    last_checkpoint_at DATETIME NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_processing_status_hash (record_hash),
    INDEX idx_processing_status_state (status),
    INDEX idx_processing_status_batch (batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS api_settings (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    setting_key VARCHAR(100) NOT NULL,
    setting_value VARCHAR(512) NOT NULL,
    description VARCHAR(255) NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_api_settings_key (setting_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
