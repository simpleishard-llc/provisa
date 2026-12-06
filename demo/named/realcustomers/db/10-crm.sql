-- Copyright (c) 2026 Kenneth Stott
--
-- This source code is licensed under the Business Source License 1.1
-- found in the LICENSE file in the root directory of this source tree.
--
-- NOTICE: Use of this software for training artificial intelligence or
-- machine learning models is strictly prohibited without explicit written
-- permission from the copyright holder.
--
-- The CRM: one row per customer record, as sales typed it. Several companies were entered more
-- than once, with their names spelled differently; aka lists the other names a rep has heard a
-- company called, separated by ';'. lei is the company's Legal Entity Identifier, where sales recorded
-- one: most records have none, so they resolve by name alone. loaded_at is when the nightly load
-- wrote the row.
\connect crm

CREATE TABLE customers (
  customer_id integer PRIMARY KEY,
  customer_name varchar NOT NULL,
  aka varchar,
  email varchar,
  lei varchar,
  city varchar NOT NULL,
  created_on date NOT NULL,
  loaded_at timestamp NOT NULL
);
INSERT INTO customers VALUES
  (1,  'Northwind Traders',            'Northwind; NW Traders',     'orders@northwind.example',      NULL,                   'Seattle',    '2021-03-02', '2026-12-01 02:00:00'),
  (2,  'Northwind Traders Inc.',       NULL,                         'ap@northwind.example',          NULL,                   'Seattle',    '2023-07-19', '2026-12-01 02:00:00'),
  (3,  'Contoso Ltd',                  'Contoso; Contoso Group',    'purchasing@contoso.example',    NULL,                   'Chicago',    '2020-11-12', '2026-12-01 02:00:00'),
  (4,  'Contoso Limited',              NULL,                         'finance@contoso.example',       NULL,                   'Chicago',    '2024-02-05', '2026-12-01 02:00:00'),
  (5,  'HSBC Bank USA, N.A.',          'HSBC; HSBC USA',             'treasury@hsbc-usa.example',    '1IE8VN30JCEQV1H4R804', 'New York',   '2022-05-23', '2026-12-01 02:00:00'),
  (6,  'Adventure Works Cycles',       'AdventureWorks; AW Cycles', 'procure@adventure-works.example',  NULL,                   'Bothell', '2019-09-30', '2026-12-01 02:00:00'),
  (7,  'AW Cycles',                    NULL,                         'shop@adventure-works.example',  NULL,                   'Bothell',    '2025-01-14', '2026-12-01 02:00:00'),
  (8,  'Tailspin Toys',                'Tailspin',                   'hello@tailspin.example',        NULL,                   'Austin',     '2022-08-08', '2026-12-01 02:00:00'),
  (9,  'Wide World Importers',         'WWI; Wide World',           'trade@wideworld.example',       NULL,                   'Miami',      '2021-06-17', '2026-12-01 02:00:00'),
  (10, 'WWI',                          NULL,                         'invoices@wideworld.example',    NULL,                   'Miami',      '2025-04-03', '2026-12-01 02:00:00'),
  (11, 'State Street Corporation',     'State Street',               'custody@statestreet.example',  NULL,                   'Boston',     '2023-01-09', '2026-12-01 02:00:00'),
  (12, 'Nike, Inc.',                   'Nike',                       'procurement@nike.example',     '787RXPR0UX0O0XUXPZ81', 'Beaverton',  '2024-10-21', '2026-12-01 02:00:00'),
  (13, 'Fourth Coffee',                '4th Coffee',                 'beans@fourthcoffee.example',    NULL,                   'Seattle',    '2020-04-27', '2026-12-01 02:00:00'),
  (14, 'Fourth Coffee Company',        NULL,                         'office@fourthcoffee.example',   NULL,                   'Seattle',    '2025-08-11', '2026-12-01 02:00:00'),
  (15, 'Adventure Works Europe GmbH',  'AW Europe',                  'eu@adventure-works.example',    NULL,                   'Berlin',     '2023-03-15', '2026-12-01 02:00:00'),
  (16, 'Contoso Pharmaceuticals',      'Contoso Pharma',             'labs@contoso.example',          NULL,                   'Chicago',    '2024-06-30', '2026-12-01 02:00:00');
