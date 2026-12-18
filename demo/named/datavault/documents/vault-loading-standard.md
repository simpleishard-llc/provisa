# Data Vault Loading Standard

The vault keeps every version of what the order system and the CRM have told us, with the source and the load date of each. Nothing in the vault is updated or deleted. A change arrives as a new row.

## Customers

A customer is a business that buys from us. The order system knows it by its company name and the CRM by its account name. Both systems file it under one customer code, such as ALFKI. The two names often differ: "Alfreds Futterkiste" in one system can be "Alfreds Futterkiste GmbH" in the other.

The customer hub holds each code once, with the source that sent it first. Neither name is the key. When the systems disagree on a name, the vault keeps both, each in its own satellite.

## Contacts

Each customer has a contact person. Their phone number, and the email address the CRM keeps, are personal data. The satellites keep them for the data steward and mask them for an analyst, who reads European customers only.

## Orders

An order is a purchase a customer placed, with the date it was placed, wanted and shipped, and its freight. The order hub holds each order number once. The link from customer to order pairs their hash keys, so a customer's orders are found without reading the satellites.

## Line Revenue

Line revenue is what an order's lines came to after their discounts: for each line, the unit price times the quantity times one less the discount. Freight is not revenue and is left out. Use the unit price on the line, the price when the order was placed. The product's list price today does not apply.

## Loading Rules

1. Hash each business key with md5 after trimming it. The hash key never changes.
2. Compare each new row's hashdiff with the satellite's latest version. Equal means no change, and no version is written.
3. Load hubs before links, and links before satellites.
4. Stamp every row with the load date the source table gives it.
