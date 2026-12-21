# Customer Records Policy

Sales, finance and service each keep their own records of the companies we sell to. This policy says what each record is, and which one answers the question "who is the customer?".

## Customers

A customer is a company we sell to, however many records the CRM, billing and support keep for it. The CRM keeps one row for each time sales typed a customer in, so one company can have several rows with spelling variants of its name. Where sales recorded a Legal Entity Identifier, that identifier names the company exactly, and GLEIF's legal name for it is the name reports use.

## Invoices

An invoice is a bill sent to one billing account for what it bought in a period. Each invoice has one line for each product on it, with the quantity and the amount in USD. The invoiced amount is the sum of the amounts on the invoice lines.

## Support Tickets

A ticket is raised against the CRM record the agent found first, which may not be the record billing uses for the same company. Notes, letters and call transcripts are filed with the ticket they concern.
