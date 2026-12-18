-- PostgreSQL Initial Schema for System Design Lab — Customer Rating Service
-- Deliberately simple baseline schema: individual ACID transaction commits,
-- database-level UUID idempotency constraint, valid rating check, and agent_id index.

CREATE TABLE IF NOT EXISTS ratings (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_id UUID UNIQUE NOT NULL,
    customer_id BIGINT NOT NULL CHECK (customer_id >= 1),
    agent_id BIGINT NOT NULL CHECK (agent_id >= 1),
    rating SMALLINT NOT NULL CHECK (rating >= 1 AND rating <= 5),
    instance_id VARCHAR(100) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ratings_agent_id ON ratings (agent_id);
