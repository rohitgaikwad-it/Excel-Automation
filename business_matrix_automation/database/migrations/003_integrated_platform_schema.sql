-- Migration 003: Integrated Business Matrix Platform Schema
-- Safe & idempotent for MySQL 8.x: preserves all existing rows in business_ideas (20k+),
-- outside_india_business_ideas (181k+), international_business_ideas, and taxonomy tables.

USE business_matrix;

-- 1. Ensure shared taxonomy tables exist and support descriptions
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
    description TEXT NULL,
    source_scope VARCHAR(32) NOT NULL DEFAULT 'indian',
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
    description TEXT NULL,
    source_scope VARCHAR(32) NOT NULL DEFAULT 'indian',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_business_subcategories_category
        FOREIGN KEY (category_id) REFERENCES business_categories(id)
        ON DELETE CASCADE,
    UNIQUE KEY uq_business_subcategories_cat_norm (category_id, normalized_name),
    INDEX idx_business_subcategories_norm (normalized_name),
    INDEX idx_business_subcategories_scope (source_scope)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 2. AI Research & Discovery Audit Logs
CREATE TABLE IF NOT EXISTS ai_research_logs (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    batch_id VARCHAR(64) NULL,
    business_idea_id BIGINT NULL,
    sector_id BIGINT NULL,
    category_id BIGINT NULL,
    subcategory_id BIGINT NULL,
    research_mode VARCHAR(32) NOT NULL DEFAULT 'india_discovery',
    economic_sector VARCHAR(255) NULL,
    category VARCHAR(255) NULL,
    subcategory VARCHAR(255) NULL,
    business_name VARCHAR(255) NULL,
    new_sector_created TINYINT(1) NOT NULL DEFAULT 0,
    new_category_created TINYINT(1) NOT NULL DEFAULT 0,
    new_subcategory_created TINYINT(1) NOT NULL DEFAULT 0,
    ai_provider VARCHAR(50) NOT NULL,
    ai_model VARCHAR(100) NOT NULL,
    status VARCHAR(32) NOT NULL,
    verification_status VARCHAR(50) NULL,
    approval_status VARCHAR(32) NULL,
    duration_ms INT NULL,
    error_message TEXT NULL,
    warnings_json TEXT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_ai_research_logs_idea
        FOREIGN KEY (business_idea_id) REFERENCES business_ideas(id)
        ON DELETE SET NULL,
    INDEX idx_ai_research_logs_batch (batch_id),
    INDEX idx_ai_research_logs_status (status),
    INDEX idx_ai_research_logs_mode (research_mode),
    INDEX idx_ai_research_logs_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 3. Website Synchronization Logs
CREATE TABLE IF NOT EXISTS website_sync_logs (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    trigger_source VARCHAR(64) NOT NULL,
    batch_id VARCHAR(64) NULL,
    entity_type VARCHAR(64) NOT NULL,
    entity_id BIGINT NULL,
    records_synced INT NOT NULL DEFAULT 1,
    total_ideas_snapshot INT NOT NULL DEFAULT 0,
    total_categories_snapshot INT NOT NULL DEFAULT 0,
    total_subcategories_snapshot INT NOT NULL DEFAULT 0,
    status VARCHAR(32) NOT NULL DEFAULT 'SYNCED',
    message TEXT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_website_sync_logs_trigger (trigger_source),
    INDEX idx_website_sync_logs_entity (entity_type),
    INDEX idx_website_sync_logs_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
