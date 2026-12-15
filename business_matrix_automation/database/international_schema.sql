-- Business Matrix Automation - Outside India Business Ideas & Shared Taxonomy MySQL 8.0 Schema
-- Database: business_matrix
-- Note: Preserves all existing Indian tables (business_ideas, research_sources, research_logs, processing_status, api_settings).

CREATE DATABASE IF NOT EXISTS business_matrix
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

USE business_matrix;

CREATE TABLE IF NOT EXISTS economic_sectors (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    normalized_name VARCHAR(255) NOT NULL,
    description TEXT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_economic_sectors_norm (normalized_name),
    INDEX idx_economic_sectors_name (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS business_categories (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    sector_id BIGINT NOT NULL,
    name VARCHAR(255) NOT NULL,
    normalized_name VARCHAR(255) NOT NULL,
    source_scope VARCHAR(32) NOT NULL DEFAULT 'international',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_business_categories_sector
        FOREIGN KEY (sector_id) REFERENCES economic_sectors(id)
        ON DELETE RESTRICT,
    UNIQUE KEY uq_business_categories_sector_norm (sector_id, normalized_name),
    INDEX idx_business_categories_norm (normalized_name),
    INDEX idx_business_categories_scope (source_scope)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS business_subcategories (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    category_id BIGINT NOT NULL,
    name VARCHAR(255) NOT NULL,
    normalized_name VARCHAR(255) NOT NULL,
    source_scope VARCHAR(32) NOT NULL DEFAULT 'international',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_business_subcategories_category
        FOREIGN KEY (category_id) REFERENCES business_categories(id)
        ON DELETE CASCADE,
    UNIQUE KEY uq_business_subcategories_cat_norm (category_id, normalized_name),
    INDEX idx_business_subcategories_norm (normalized_name),
    INDEX idx_business_subcategories_scope (source_scope)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS international_business_ideas (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    sr_no INT NOT NULL,
    record_hash CHAR(64) NOT NULL,
    business_name VARCHAR(255) NOT NULL,
    sector_id BIGINT NOT NULL,
    category_id BIGINT NOT NULL,
    subcategory_id BIGINT NOT NULL,
    economic_sector VARCHAR(255) NOT NULL,
    category VARCHAR(255) NOT NULL,
    subcategory VARCHAR(255) NOT NULL,
    business_type VARCHAR(150) NOT NULL,
    business_description LONGTEXT NOT NULL,
    source_country VARCHAR(100) NOT NULL,
    source_city VARCHAR(150) NOT NULL,
    original_investment TEXT NOT NULL,
    original_currency VARCHAR(20) NOT NULL,
    investment_required_in_india TEXT NOT NULL,
    indian_market_potential LONGTEXT NOT NULL,
    indian_competitors LONGTEXT NOT NULL,
    india_adaptation_possibility VARCHAR(50) NOT NULL,
    required_changes_for_india LONGTEXT NOT NULL,
    suitable_indian_locations TEXT NOT NULL,
    machinery_and_equipment LONGTEXT NOT NULL,
    raw_material LONGTEXT NOT NULL,
    employment TEXT NOT NULL,
    skills_required LONGTEXT NOT NULL,
    ai_implementation VARCHAR(10) NOT NULL DEFAULT 'No',
    robots_used VARCHAR(10) NOT NULL DEFAULT 'No',
    source_url TEXT NOT NULL,
    research_date DATE NOT NULL,
    verification_status VARCHAR(50) NOT NULL DEFAULT 'Pending Verification',
    approval_status VARCHAR(32) NOT NULL DEFAULT 'Approved',
    ai_provider VARCHAR(50) NULL,
    ai_model VARCHAR(100) NULL,
    batch_id VARCHAR(64) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_intl_ideas_sector
        FOREIGN KEY (sector_id) REFERENCES economic_sectors(id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_intl_ideas_category
        FOREIGN KEY (category_id) REFERENCES business_categories(id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_intl_ideas_subcategory
        FOREIGN KEY (subcategory_id) REFERENCES business_subcategories(id)
        ON DELETE RESTRICT,
    UNIQUE KEY uq_intl_ideas_record_hash (record_hash),
    INDEX idx_intl_ideas_sr_no (sr_no),
    INDEX idx_intl_ideas_country (source_country),
    INDEX idx_intl_ideas_sector (economic_sector),
    INDEX idx_intl_ideas_cat_sub (category, subcategory),
    INDEX idx_intl_ideas_adaptation (india_adaptation_possibility),
    INDEX idx_intl_ideas_approval (approval_status),
    INDEX idx_intl_ideas_verification (verification_status),
    INDEX idx_intl_ideas_research_date (research_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS international_research_logs (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    idea_id BIGINT NULL,
    batch_id VARCHAR(64) NULL,
    target_country VARCHAR(100) NOT NULL,
    target_category VARCHAR(255) NULL,
    business_name VARCHAR(255) NULL,
    ai_provider VARCHAR(50) NOT NULL,
    ai_model VARCHAR(100) NOT NULL,
    status VARCHAR(32) NOT NULL,
    duration_ms INT NULL,
    error_message TEXT NULL,
    warnings_json TEXT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_intl_logs_idea
        FOREIGN KEY (idea_id) REFERENCES international_business_ideas(id)
        ON DELETE SET NULL,
    INDEX idx_intl_logs_batch (batch_id),
    INDEX idx_intl_logs_status (status),
    INDEX idx_intl_logs_country (target_country),
    INDEX idx_intl_logs_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS international_automation_runs (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    batch_id VARCHAR(64) NOT NULL,
    countries_json TEXT NOT NULL,
    categories_json TEXT NOT NULL,
    requested_count INT NOT NULL DEFAULT 5,
    status VARCHAR(32) NOT NULL DEFAULT 'RUNNING',
    processed_count INT NOT NULL DEFAULT 0,
    succeeded_count INT NOT NULL DEFAULT 0,
    failed_count INT NOT NULL DEFAULT 0,
    duplicate_count INT NOT NULL DEFAULT 0,
    last_checkpoint_json TEXT NULL,
    started_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at DATETIME NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_intl_runs_batch_id (batch_id),
    INDEX idx_intl_runs_status (status),
    INDEX idx_intl_runs_started (started_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
