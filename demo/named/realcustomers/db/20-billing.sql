-- Copyright (c) 2026 Kenneth Stott
--
-- This source code is licensed under the Business Source License 1.1
-- found in the LICENSE file in the root directory of this source tree.
--
-- NOTICE: Use of this software for training artificial intelligence or
-- machine learning models is strictly prohibited without explicit written
-- permission from the copyright holder.
--
-- Billing: one account per CRM customer record (customer_id is the CRM's key, unique here), the
-- account a subsidiary rolls up to (parent_account_id), its billing and shipping addresses, the
-- products it buys, its invoices with their status codes, and each invoice's lines.
\connect billing

CREATE TABLE accounts (
  account_id integer PRIMARY KEY,
  customer_id integer NOT NULL UNIQUE,
  account_name varchar NOT NULL,
  parent_account_id integer REFERENCES accounts (account_id),
  currency char(3) NOT NULL,
  opened_on date NOT NULL,
  loaded_at timestamp NOT NULL
);
INSERT INTO accounts VALUES
  (1001, 1,  'NORTHWIND TRADERS',           NULL, 'USD', '2021-03-10', '2026-12-01 02:15:00'),
  (1002, 2,  'Northwind Traders, Inc.',     NULL, 'USD', '2023-07-20', '2026-12-01 02:15:00'),
  (1003, 3,  'Contoso Ltd.',                NULL, 'USD', '2020-11-15', '2026-12-01 02:15:00'),
  (1004, 4,  'CONTOSO LIMITED',             NULL, 'USD', '2024-02-06', '2026-12-01 02:15:00'),
  (1005, 5,  'Fabrikam Inc',                NULL, 'USD', '2022-05-25', '2026-12-01 02:15:00'),
  (1006, 6,  'Adventure Works Cycles',      NULL, 'USD', '2019-10-01', '2026-12-01 02:15:00'),
  (1007, 7,  'AW Cycles Online Store',      1006, 'USD', '2025-01-15', '2026-12-01 02:15:00'),
  (1008, 8,  'Tailspin Toys',               NULL, 'USD', '2022-08-09', '2026-12-01 02:15:00'),
  (1009, 9,  'Wide World Importers',        NULL, 'USD', '2021-06-18', '2026-12-01 02:15:00'),
  (1010, 10, 'WWI Accounts Payable',        1009, 'USD', '2025-04-04', '2026-12-01 02:15:00'),
  (1011, 11, 'Litware, Inc.',               NULL, 'USD', '2023-01-10', '2026-12-01 02:15:00'),
  (1012, 12, 'Proseware Inc',               NULL, 'USD', '2024-10-22', '2026-12-01 02:15:00'),
  (1013, 13, 'Fourth Coffee',               NULL, 'USD', '2020-04-28', '2026-12-01 02:15:00'),
  (1014, 14, 'Fourth Coffee Co.',           NULL, 'USD', '2025-08-12', '2026-12-01 02:15:00'),
  (1015, 15, 'Adventure Works Europe GmbH', 1006, 'EUR', '2023-03-16', '2026-12-01 02:15:00'),
  (1016, 16, 'Contoso Pharmaceuticals',     1003, 'USD', '2024-07-01', '2026-12-01 02:15:00');

CREATE TABLE billing_addresses (
  address_id integer PRIMARY KEY,
  account_id integer NOT NULL REFERENCES accounts (account_id),
  street varchar NOT NULL,
  city varchar NOT NULL,
  postal_code varchar NOT NULL,
  country char(2) NOT NULL
);
INSERT INTO billing_addresses VALUES
  (1, 1001, '1 Pike Pl',             'Seattle',  '98101', 'US'),
  (2, 1002, 'PO Box 4410',           'Seattle',  '98194', 'US'),
  (3, 1003, '233 S Wacker Dr',       'Chicago',  '60606', 'US'),
  (4, 1004, '233 South Wacker Drive', 'Chicago', '60606', 'US'),
  (5, 1005, '1700 Lincoln St',       'Denver',   '80203', 'US'),
  (6, 1006, '18000 Bothell Way NE',  'Bothell',  '98011', 'US'),
  (7, 1007, '18000 Bothell Way NE',  'Bothell',  '98011', 'US'),
  (8, 1008, '600 Congress Ave',      'Austin',   '78701', 'US'),
  (9, 1009, '1 Biscayne Blvd',       'Miami',    '33132', 'US'),
  (10, 1010, 'PO Box 9921',          'Miami',    '33199', 'US'),
  (11, 1011, '1 Federal St',         'Boston',   '02110', 'US'),
  (12, 1012, '1120 NW Couch St',     'Portland', '97209', 'US'),
  (13, 1013, '400 Broad St',         'Seattle',  '98109', 'US'),
  (14, 1014, '400 Broad Street',     'Seattle',  '98109', 'US'),
  (15, 1015, 'Unter den Linden 21',  'Berlin',   '10117', 'DE'),
  (16, 1016, '233 S Wacker Dr',      'Chicago',  '60606', 'US');

CREATE TABLE shipping_addresses (
  address_id integer PRIMARY KEY,
  account_id integer NOT NULL REFERENCES accounts (account_id),
  street varchar NOT NULL,
  city varchar NOT NULL,
  postal_code varchar NOT NULL,
  country char(2) NOT NULL
);
INSERT INTO shipping_addresses VALUES
  (1, 1001, '2401 Utah Ave S',       'Seattle',  '98134', 'US'),
  (2, 1001, '3500 Port of Tacoma Rd', 'Tacoma',  '98424', 'US'),
  (3, 1003, '4800 S Kilbourn Ave',   'Chicago',  '60632', 'US'),
  (4, 1005, '4950 Nome St',          'Denver',   '80239', 'US'),
  (5, 1006, '19200 120th Ave NE',    'Bothell',  '98011', 'US'),
  (6, 1007, '19200 120th Ave NE',    'Bothell',  '98011', 'US'),
  (7, 1008, '9600 N Lamar Blvd',     'Austin',   '78753', 'US'),
  (8, 1009, '3400 NW 74th Ave',      'Miami',    '33122', 'US'),
  (9, 1011, '100 Terminal St',       'Boston',   '02129', 'US'),
  (10, 1012, '5800 NE Columbia Blvd', 'Portland', '97218', 'US'),
  (11, 1013, '400 Broad St',         'Seattle',  '98109', 'US'),
  (12, 1015, 'Am Borsigturm 100',    'Berlin',   '13507', 'DE'),
  (13, 1016, '1 Pharma Way',         'North Chicago', '60064', 'US');

CREATE TABLE products (
  product_id integer PRIMARY KEY,
  product_name varchar NOT NULL,
  unit_price numeric(10, 2) NOT NULL
);
INSERT INTO products VALUES
  (1, 'Analytics seat (annual)',   1200.00),
  (2, 'Storage, 1 TB (monthly)',     95.00),
  (3, 'Premium support (annual)',  4800.00),
  (4, 'Onboarding workshop',       2500.00),
  (5, 'API calls, 1M (monthly)',     40.00),
  (6, 'Data connector (annual)',    900.00);

CREATE TABLE invoice_status (
  status_code varchar PRIMARY KEY,
  label varchar NOT NULL
);
INSERT INTO invoice_status VALUES
  ('DR', 'Draft'), ('OP', 'Open'), ('PD', 'Paid'), ('OD', 'Overdue'), ('VD', 'Void');

CREATE TABLE invoices (
  invoice_id integer PRIMARY KEY,
  account_id integer NOT NULL REFERENCES accounts (account_id),
  status_code varchar NOT NULL REFERENCES invoice_status (status_code),
  issued_on date NOT NULL,
  loaded_at timestamp NOT NULL
);
-- Three invoices an account, a month apart, the latest open or overdue for every fourth account.
INSERT INTO invoices
SELECT 5000 + (a.account_id - 1000) * 10 + m,
       a.account_id,
       CASE WHEN m < 3 THEN 'PD'
            WHEN a.account_id % 4 = 0 THEN 'OD'
            WHEN a.account_id % 5 = 0 THEN 'VD'
            ELSE 'OP' END,
       DATE '2026-09-01' + (m - 1) * INTERVAL '1 month',
       TIMESTAMP '2026-12-01 02:30:00'
FROM accounts a, generate_series(1, 3) AS m;

CREATE TABLE invoice_lines (
  invoice_id integer NOT NULL REFERENCES invoices (invoice_id),
  product_id integer NOT NULL REFERENCES products (product_id),
  quantity integer NOT NULL,
  amount numeric(12, 2) NOT NULL,
  PRIMARY KEY (invoice_id, product_id)
);
-- Two or three products an invoice, picked by the invoice's number.
INSERT INTO invoice_lines
SELECT i.invoice_id, p.product_id, 1 + (i.invoice_id + p.product_id) % 4,
       (1 + (i.invoice_id + p.product_id) % 4) * p.unit_price
FROM invoices i
JOIN products p ON (i.invoice_id + p.product_id) % 3 = 0 OR p.product_id = 1 + i.invoice_id % 6;
