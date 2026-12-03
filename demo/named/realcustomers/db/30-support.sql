-- Copyright (c) 2026 Kenneth Stott
--
-- This source code is licensed under the Business Source License 1.1
-- found in the LICENSE file in the root directory of this source tree.
--
-- NOTICE: Use of this software for training artificial intelligence or
-- machine learning models is strictly prohibited without explicit written
-- permission from the copyright holder.
--
-- Support: tickets, each raised against the CRM customer record the agent found first, and the
-- documents filed with them, whose text names customers as people wrote them.
\connect support

CREATE TABLE tickets (
  ticket_id integer PRIMARY KEY,
  customer_id integer NOT NULL,
  subject varchar NOT NULL,
  priority varchar NOT NULL,
  status varchar NOT NULL,
  opened_on date NOT NULL,
  loaded_at timestamp NOT NULL
);
INSERT INTO tickets VALUES
  (701, 1,  'Invoice sent to the wrong department',        'P3', 'closed', '2026-09-04', '2026-12-01 03:00:00'),
  (702, 2,  'Two accounts billed for the same seats',      'P2', 'open',   '2026-11-02', '2026-12-01 03:00:00'),
  (703, 3,  'SSO login loop',                              'P1', 'closed', '2026-08-21', '2026-12-01 03:00:00'),
  (704, 4,  'Duplicate renewal notice',                    'P3', 'open',   '2026-11-18', '2026-12-01 03:00:00'),
  (705, 5,  'Export to CSV times out',                     'P2', 'open',   '2026-11-25', '2026-12-01 03:00:00'),
  (706, 6,  'Connector to ERP fails nightly',              'P1', 'open',   '2026-11-28', '2026-12-01 03:00:00'),
  (707, 7,  'Online store orders not syncing',             'P2', 'open',   '2026-11-29', '2026-12-01 03:00:00'),
  (708, 9,  'Customs fields missing from invoices',        'P3', 'closed', '2026-07-12', '2026-12-01 03:00:00'),
  (709, 10, 'Remittance address out of date',              'P3', 'open',   '2026-11-20', '2026-12-01 03:00:00'),
  (710, 11, 'Seat count wrong after upgrade',              'P2', 'closed', '2026-10-01', '2026-12-01 03:00:00'),
  (711, 13, 'Dashboard slow on Monday mornings',           'P3', 'open',   '2026-11-30', '2026-12-01 03:00:00'),
  (712, 14, 'Second account opened by mistake',            'P2', 'open',   '2026-11-27', '2026-12-01 03:00:00'),
  (713, 15, 'VAT number not printed on invoices',          'P2', 'open',   '2026-11-26', '2026-12-01 03:00:00'),
  (714, 16, 'Audit log export for compliance review',      'P1', 'open',   '2026-11-24', '2026-12-01 03:00:00'),
  (715, 8,  'Request for a quarterly business review',     'P3', 'closed', '2026-09-15', '2026-12-01 03:00:00');

CREATE TABLE documents (
  document_id integer PRIMARY KEY,
  ticket_id integer,
  title varchar NOT NULL,
  body text NOT NULL,
  filed_on date NOT NULL
);
INSERT INTO documents VALUES
  (1, 702, 'Call notes: Northwind billing review',
   'Spoke with the AP team at Northwind Traders. They pay two invoices a month for the same seats: one to Northwind Traders Inc. and one to NW Traders. They want one account and one invoice.',
   '2026-11-03'),
  (2, 704, 'Renewal email thread: Contoso',
   'Contoso Limited received a renewal notice that Contoso Ltd had already signed. Contoso Pharma, their subsidiary, renews separately in June.',
   '2026-11-19'),
  (3, 706, 'Escalation summary: Adventure Works',
   'Adventure Works Cycles reports the ERP connector failing every night since the upgrade. AW Cycles, their online store, sees the same failure. AW Europe is not affected.',
   '2026-11-28'),
  (4, 709, 'Letter from Wide World Importers',
   'Please send remittances for WWI to the new box. Wide World Importers closed the old one in October.',
   '2026-11-21'),
  (5, 712, 'Chat transcript: Fourth Coffee',
   'Fourth Coffee Company opened a second account by mistake while the first, Fourth Coffee, was still active. They asked us to merge them.',
   '2026-11-27'),
  (6, NULL, 'Quarterly account review notes',
   'Tailspin Toys and Litware are healthy. Fabrikam has an open export issue. Proseware has not logged a ticket this year.',
   '2026-10-05');
