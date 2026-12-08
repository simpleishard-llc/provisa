-- MV cache schema for materialized views (org-scoped; org_default is the bootstrap org)
CREATE SCHEMA IF NOT EXISTS org_default_mv_cache;

-- Allow provisa user to create tables in public schema (required for Iceberg JDBC catalog)
GRANT CREATE ON SCHEMA public TO provisa;

-- Iceberg JDBC catalog metadata tables (required for Trino results catalog)
CREATE TABLE IF NOT EXISTS iceberg_tables (
    catalog_name VARCHAR(255) NOT NULL,
    table_namespace VARCHAR(255) NOT NULL,
    table_name VARCHAR(255) NOT NULL,
    metadata_location VARCHAR(1000),
    previous_metadata_location VARCHAR(1000),
    iceberg_type VARCHAR(5),
    PRIMARY KEY (catalog_name, table_namespace, table_name)
);

CREATE TABLE IF NOT EXISTS iceberg_namespace_properties (
    catalog_name VARCHAR(255) NOT NULL,
    namespace VARCHAR(255) NOT NULL,
    property_key VARCHAR(255),
    property_value VARCHAR(1000),
    PRIMARY KEY (catalog_name, namespace, property_key)
);

-- Demo schema for Provisa development
-- Two schemas: public (sales data) and analytics (reporting views)
-- Used to test cross-source routing through Trino

CREATE TABLE customers (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    email VARCHAR(200) NOT NULL,
    region VARCHAR(50) NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE TABLE products (
    id SERIAL PRIMARY KEY,
    name VARCHAR(200) NOT NULL,
    price NUMERIC(10, 2) NOT NULL,
    category VARCHAR(100) NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE TABLE orders (
    id SERIAL PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    amount NUMERIC(10, 2) NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    region VARCHAR(50) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);

-- Table and column descriptions (sourced into GraphQL SDL)
COMMENT ON TABLE customers IS 'Registered customer accounts';
COMMENT ON COLUMN customers.id IS 'Unique customer identifier';
COMMENT ON COLUMN customers.name IS 'Full name of the customer';
COMMENT ON COLUMN customers.email IS 'Primary email address';
COMMENT ON COLUMN customers.region IS 'Geographic region code (e.g., us-east, eu-west)';

COMMENT ON TABLE products IS 'Product catalog';
COMMENT ON COLUMN products.name IS 'Product display name';
COMMENT ON COLUMN products.price IS 'Unit price in USD';
COMMENT ON COLUMN products.category IS 'Product category (widgets, gadgets, etc.)';

COMMENT ON TABLE orders IS 'Customer purchase orders';
COMMENT ON COLUMN orders.customer_id IS 'FK to customers table';
COMMENT ON COLUMN orders.product_id IS 'FK to products table';
COMMENT ON COLUMN orders.amount IS 'Total order amount in USD';
COMMENT ON COLUMN orders.quantity IS 'Number of units ordered';
COMMENT ON COLUMN orders.region IS 'Region where the order was placed';
COMMENT ON COLUMN orders.status IS 'Order status: pending, shipped, delivered, cancelled';

-- Seed customers
INSERT INTO customers (name, email, region) VALUES
    ('Alice Johnson', 'alice@example.com', 'us-east'),
    ('Bob Smith', 'bob@example.com', 'us-west'),
    ('Carol White', 'carol@example.com', 'eu-west'),
    ('David Brown', 'david@example.com', 'us-east'),
    ('Eve Davis', 'eve@example.com', 'eu-west'),
    ('Frank Miller', 'frank@example.com', 'us-west'),
    ('Grace Wilson', 'grace@example.com', 'ap-south'),
    ('Henry Moore', 'henry@example.com', 'us-east'),
    ('Iris Taylor', 'iris@example.com', 'eu-west'),
    ('Jack Anderson', 'jack@example.com', 'ap-south'),
    ('Karen Thomas', 'karen@example.com', 'us-west'),
    ('Leo Jackson', 'leo@example.com', 'us-east'),
    ('Mia Harris', 'mia@example.com', 'eu-west'),
    ('Nathan Clark', 'nathan@example.com', 'ap-south'),
    ('Olivia Lewis', 'olivia@example.com', 'us-east'),
    ('Paul Robinson', 'paul@example.com', 'us-west'),
    ('Quinn Walker', 'quinn@example.com', 'eu-west'),
    ('Rachel Hall', 'rachel@example.com', 'ap-south'),
    ('Sam Allen', 'sam@example.com', 'us-east'),
    ('Tina Young', 'tina@example.com', 'us-west');

-- Seed products
INSERT INTO products (name, price, category) VALUES
    ('Widget A', 19.99, 'widgets'),
    ('Widget B', 29.99, 'widgets'),
    ('Gadget X', 49.99, 'gadgets'),
    ('Gadget Y', 79.99, 'gadgets'),
    ('Tool Alpha', 14.99, 'tools'),
    ('Tool Beta', 24.99, 'tools'),
    ('Part 001', 9.99, 'parts'),
    ('Part 002', 4.99, 'parts'),
    ('Premium Widget', 99.99, 'widgets'),
    ('Micro Gadget', 149.99, 'gadgets'),
    ('Power Tool', 59.99, 'tools'),
    ('Nano Part', 2.49, 'parts'),
    ('Super Widget', 199.99, 'widgets'),
    ('Ultra Gadget', 249.99, 'gadgets'),
    ('Pro Tool', 89.99, 'tools');

-- Seed orders
INSERT INTO orders (customer_id, product_id, amount, quantity, region, status, created_at) VALUES
    (1, 1, 19.99, 1, 'us-east', 'completed', '2025-01-15 10:30:00'),
    (1, 3, 99.98, 2, 'us-east', 'completed', '2025-01-20 14:00:00'),
    (2, 2, 29.99, 1, 'us-west', 'completed', '2025-02-01 09:15:00'),
    (3, 5, 44.97, 3, 'eu-west', 'shipped', '2025-02-10 11:00:00'),
    (4, 1, 39.98, 2, 'us-east', 'completed', '2025-02-15 16:45:00'),
    (5, 4, 79.99, 1, 'eu-west', 'pending', '2025-03-01 08:00:00'),
    (6, 6, 49.98, 2, 'us-west', 'shipped', '2025-03-05 12:30:00'),
    (7, 3, 49.99, 1, 'ap-south', 'completed', '2025-03-10 07:00:00'),
    (8, 9, 99.99, 1, 'us-east', 'completed', '2025-03-12 15:20:00'),
    (9, 10, 299.98, 2, 'eu-west', 'pending', '2025-03-15 10:00:00'),
    (10, 7, 29.97, 3, 'ap-south', 'shipped', '2025-03-18 13:00:00'),
    (2, 13, 199.99, 1, 'us-west', 'completed', '2025-03-20 09:00:00'),
    (1, 14, 249.99, 1, 'us-east', 'pending', '2025-03-22 11:30:00'),
    (3, 11, 59.99, 1, 'eu-west', 'completed', '2025-03-23 14:15:00'),
    (4, 8, 9.98, 2, 'us-east', 'shipped', '2025-03-24 08:45:00'),
    (11, 2, 59.98, 2, 'us-west', 'completed', '2025-03-25 10:00:00'),
    (12, 15, 89.99, 1, 'us-east', 'pending', '2025-03-26 16:00:00'),
    (13, 1, 19.99, 1, 'eu-west', 'completed', '2025-03-27 09:30:00'),
    (14, 12, 7.47, 3, 'ap-south', 'shipped', '2025-03-28 11:00:00'),
    (15, 3, 149.97, 3, 'us-east', 'completed', '2025-03-28 14:00:00'),
    (16, 4, 159.98, 2, 'us-west', 'pending', '2025-03-29 08:00:00'),
    (17, 9, 199.98, 2, 'eu-west', 'shipped', '2025-03-29 12:00:00'),
    (18, 10, 149.99, 1, 'ap-south', 'completed', '2025-03-30 07:30:00'),
    (19, 5, 14.99, 1, 'us-east', 'completed', '2025-03-30 10:00:00'),
    (20, 6, 74.95, 3, 'us-west', 'pending', '2025-03-30 15:00:00');

-- Domain-prefixed view for ADBC/Arrow Flight tests (sa = sales domain alias)
CREATE OR REPLACE VIEW sa__orders AS SELECT * FROM orders;

-- Second schema: analytics (simulates a separate data source)
CREATE SCHEMA IF NOT EXISTS analytics;

CREATE TABLE analytics.customer_segments (
    customer_id INTEGER NOT NULL,
    segment VARCHAR(50) NOT NULL,
    score NUMERIC(5, 2) NOT NULL,
    assigned_at TIMESTAMP NOT NULL DEFAULT NOW()
);

INSERT INTO analytics.customer_segments (customer_id, segment, score) VALUES
    (1, 'high-value', 92.5),
    (2, 'medium-value', 65.0),
    (3, 'high-value', 88.3),
    (4, 'low-value', 32.1),
    (5, 'medium-value', 55.7),
    (6, 'high-value', 91.0),
    (7, 'low-value', 28.4),
    (8, 'medium-value', 60.2),
    (9, 'high-value', 85.9),
    (10, 'low-value', 30.0);

-- Pet store schema: demonstrates cross-source virtualization with parquet + sqlite
CREATE SCHEMA IF NOT EXISTS pet_store;

CREATE TABLE pet_store.pets (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    species VARCHAR(50) NOT NULL,
    breed_name VARCHAR(100) NOT NULL,
    price NUMERIC(10, 2) NOT NULL,
    available BOOLEAN NOT NULL DEFAULT TRUE
);

COMMENT ON TABLE pet_store.pets IS 'Available pets for sale';
COMMENT ON COLUMN pet_store.pets.breed_name IS 'Breed name — joins to breed_info parquet source';
COMMENT ON COLUMN pet_store.pets.available IS 'Whether the pet is currently available for adoption';

-- Names match the petstore3 API default seed so JOIN on name works reliably.
INSERT INTO pet_store.pets (name, species, breed_name, price, available) VALUES
    ('Cat 1',    'cat',    'Siamese',          380.00, TRUE),
    ('Cat 2',    'cat',    'Maine Coon',        450.00, TRUE),
    ('Dog 1',    'dog',    'Golden Retriever',  800.00, TRUE),
    ('Lion 1',   'lion',   'African Lion',     1500.00, FALSE),
    ('Lion 2',   'lion',   'African Lion',     1500.00, TRUE),
    ('Lion 3',   'lion',   'Barbary Lion',     1600.00, TRUE),
    ('Rabbit 1', 'rabbit', 'Holland Lop',       150.00, TRUE);

-- REQ-1586: an associative table declared as a Cypher relationship rather than a node.
-- relation_type discriminates three edge types out of the one table (BONDED_PAIR, LITTERMATE,
-- SHARES_ENCLOSURE); since/note are the edge's own attributes, which is what a junction carries
-- and an FK/PK column pair cannot.
CREATE TABLE pet_store.pet_companions (
    id SERIAL PRIMARY KEY,
    pet_id INTEGER NOT NULL REFERENCES pet_store.pets(id),
    companion_pet_id INTEGER NOT NULL REFERENCES pet_store.pets(id),
    relation_type VARCHAR(50) NOT NULL,
    since DATE NOT NULL,
    note VARCHAR(200) NOT NULL
);

COMMENT ON TABLE pet_store.pet_companions IS 'Junction table backing the pet-to-pet companion relationships';

INSERT INTO pet_store.pet_companions (pet_id, companion_pet_id, relation_type, since, note) VALUES
    (1, 2, 'littermate',       '2024-03-11', 'Same litter, rehomed together'),
    (4, 5, 'bonded pair',      '2023-07-02', 'Will not settle when separated'),
    (5, 6, 'shares enclosure', '2025-01-20', 'Rotating access to the outdoor run'),
    (2, 3, 'bonded pair',      '2024-11-05', 'Cat grooms the dog daily'),
    (3, 7, 'shares enclosure', '2025-04-18', 'Supervised yard time only'),
    (4, 6, 'littermate',       '2023-07-02', 'Half-siblings, same sire');

-- REQ-1586: the second junction, and the first that links two different entities. pet_companions
-- is recursive (pets to pets), which is the harder shape to read; this one is the ordinary
-- many-to-many, and its label comes from the relationship's alias (via_label_source: fixed)
-- rather than from a discriminator column.
CREATE TABLE pet_store.vets (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    clinic VARCHAR(100) NOT NULL,
    specialty VARCHAR(50) NOT NULL
);

COMMENT ON TABLE pet_store.vets IS 'Veterinarians the store refers pets to';

INSERT INTO pet_store.vets (name, clinic, specialty) VALUES
    ('Dr. Amara Osei',   'Riverside Animal Hospital', 'small animal'),
    ('Dr. Ben Halloran', 'Riverside Animal Hospital', 'exotics'),
    ('Dr. Ingrid Vance', 'Northgate Veterinary',      'large carnivore'),
    ('Dr. Paulo Reyes',  'Northgate Veterinary',      'dentistry');

CREATE TABLE pet_store.pet_visits (
    id SERIAL PRIMARY KEY,
    pet_id INTEGER NOT NULL REFERENCES pet_store.pets(id),
    vet_id INTEGER NOT NULL REFERENCES pet_store.vets(id),
    visit_date DATE NOT NULL,
    reason VARCHAR(200) NOT NULL
);

COMMENT ON TABLE pet_store.pet_visits IS 'Junction table backing the TREATED_BY relationship between pets and vets';

INSERT INTO pet_store.pet_visits (pet_id, vet_id, visit_date, reason) VALUES
    (1, 1, '2025-02-14', 'Annual vaccination'),
    (2, 1, '2025-03-02', 'Dental scaling referral'),
    (2, 4, '2025-03-19', 'Dental scaling'),
    (3, 1, '2025-04-08', 'Limp in left forepaw'),
    (4, 3, '2025-01-27', 'Weight check'),
    (5, 3, '2025-05-11', 'Claw trim under sedation'),
    (6, 3, '2025-06-02', 'Skin condition follow-up'),
    (7, 2, '2025-06-21', 'Overgrown incisors');

-- REQ-1586: the third junction, and the third way a junction can be labelled — here the edge type
-- is the junction table's own name (via_label_source: table), so no alias and no discriminator
-- column is involved.
CREATE TABLE pet_store.playgroups (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    yard VARCHAR(50) NOT NULL,
    max_size INTEGER NOT NULL
);

COMMENT ON TABLE pet_store.playgroups IS 'Supervised exercise groups run in the store yards';

INSERT INTO pet_store.playgroups (name, yard, max_size) VALUES
    ('Morning Small Animals', 'Yard A', 6),
    ('Afternoon Dogs',        'Yard B', 4),
    ('Carnivore Rotation',    'Yard C', 3);

CREATE TABLE pet_store.playgroup_members (
    id SERIAL PRIMARY KEY,
    pet_id INTEGER NOT NULL REFERENCES pet_store.pets(id),
    playgroup_id INTEGER NOT NULL REFERENCES pet_store.playgroups(id),
    joined_on DATE NOT NULL,
    note VARCHAR(200) NOT NULL
);

COMMENT ON TABLE pet_store.playgroup_members IS 'Junction table backing the PLAYGROUP_MEMBERS relationship between pets and playgroups';

INSERT INTO pet_store.playgroup_members (pet_id, playgroup_id, joined_on, note) VALUES
    (1, 1, '2025-01-09', 'Settles quickly with the rabbits'),
    (2, 1, '2025-01-09', 'Needs a high perch'),
    (7, 1, '2025-02-01', 'Shortened sessions'),
    (3, 2, '2025-02-17', 'Recall training in progress'),
    (1, 2, '2025-03-04', 'Supervised trial'),
    (4, 3, '2025-01-20', 'Alternates days with Lion 2'),
    (5, 3, '2025-01-20', 'Alternates days with Lion 1'),
    (6, 3, '2025-04-14', 'Solo slot only');

-- Hello-world DB function: returns customers filtered by region.
-- Exposed as the "hello_get_customers" tracked function in Provisa.
CREATE OR REPLACE FUNCTION get_customers_by_region(p_region TEXT DEFAULT NULL)
RETURNS TABLE (
    id         INTEGER,
    name       VARCHAR,
    email      VARCHAR,
    region     VARCHAR,
    created_at TIMESTAMP
) LANGUAGE sql STABLE AS $$
    SELECT id, name, email, region, created_at
    FROM customers
    WHERE p_region IS NULL OR region = p_region
    ORDER BY id;
$$;

-- REQ-2387: the login the demo's and the tests' PostgreSQL sources connect as. A source never signs
-- in to this database as the control plane's own login (provisa): it is provisa_source, with rights
-- on the schemas the sources read and write, and on the tables the control-plane login creates in
-- them later. Its password is the launcher's, generated per deployment like the control plane's:
-- PROVISA_SOURCE_PG_PASSWORD in the server's environment (docker-compose.core.yml; on the native
-- tier provisa/core/control_plane_pg.py sets it). Rerunnable.
\getenv provisa_source_password PROVISA_SOURCE_PG_PASSWORD
\if :{?provisa_source_password}
\else
DO $$ BEGIN RAISE EXCEPTION 'PROVISA_SOURCE_PG_PASSWORD is not set: the source login''s password, which the launcher generates (REQ-2387)'; END $$;
\endif
SELECT 'CREATE ROLE provisa_source LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'provisa_source') \gexec
ALTER ROLE provisa_source LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    PASSWORD :'provisa_source_password';
SELECT format('GRANT CONNECT ON DATABASE %I TO provisa_source', current_database()) \gexec
GRANT USAGE, CREATE ON SCHEMA public, analytics, pet_store TO provisa_source;
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER
    ON ALL TABLES IN SCHEMA public, analytics, pet_store TO provisa_source;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public, analytics, pet_store TO provisa_source;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public, analytics, pet_store TO provisa_source;
-- The Iceberg JDBC catalog's metadata is the control plane's, not a source's.
REVOKE ALL ON iceberg_tables, iceberg_namespace_properties FROM provisa_source;
ALTER DEFAULT PRIVILEGES FOR ROLE provisa IN SCHEMA public, analytics, pet_store
    GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON TABLES TO provisa_source;
ALTER DEFAULT PRIVILEGES FOR ROLE provisa IN SCHEMA public, analytics, pet_store
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO provisa_source;
ALTER DEFAULT PRIVILEGES FOR ROLE provisa IN SCHEMA public, analytics, pet_store
    GRANT EXECUTE ON FUNCTIONS TO provisa_source;
