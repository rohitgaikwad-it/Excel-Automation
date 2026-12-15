-- Migration 005: Performance indexes for fast dashboard status, latency, and aggregation queries
-- Non-destructive: adds indexes only, preserves all existing databases, tables, and records.

USE business_matrix;

-- Fast MAX(updated_at) and 7-day recent queries on business_ideas
CREATE INDEX idx_bi_updated_at ON business_ideas(updated_at);
CREATE INDEX idx_bi_created_at ON business_ideas(created_at);
CREATE INDEX idx_bi_sub_cat_sec ON business_ideas(subcategory(120), category(120), economic_sector(100));

-- Fast MAX(updated_at), 7-day recent, country summary, stats, and India opportunities on international_business_ideas
CREATE INDEX idx_intl_updated_at ON international_business_ideas(updated_at);
CREATE INDEX idx_intl_created_at ON international_business_ideas(created_at);
CREATE INDEX idx_intl_country_cov ON international_business_ideas(source_country, india_adaptation_possibility, ai_implementation, robots_used, research_date);
CREATE INDEX idx_intl_adapt_id ON international_business_ideas(india_adaptation_possibility, id);
CREATE INDEX idx_intl_stats_cov ON international_business_ideas(india_adaptation_possibility, ai_implementation, robots_used, created_at);
