# Store API Migration Notes

The outfitter's store app moves from Hasura to Provisa without a change to the app. These notes record what the team agreed for the cutover, and what the app may rely on after it.

## Customers

The app signs a customer in by their email address and reads only that customer's record, orders and order lines. The same row rules hold after the move: a customer token carries the user id, and every read is filtered by it.

A customer's email address is personal data. Support reads it to answer a request; reports leave it out.

## Orders

An order is a purchase a customer placed, with its lines, a status and a total. The status moves from placed to packed, shipped and delivered, or to cancelled. Support may change the delivery address or cancel an order only while it is placed or packed.

Reporting counts orders without the cancelled ones.

## Order Revenue

Order revenue is what the orders came to, in US dollars. The store keeps each order's total in cents, so revenue is the sum of the totals divided by 100. Revenue reported to finance leaves out cancelled orders, as reporting does.

## Salesforce Accounts

Hasura could not join the store to the sales team's Salesforce org. After the move, a business customer names the account it buys for, and support sees the account beside the customer.

An account is a business the sales team manages, known by its name in Salesforce. Two customers buying for one business share one account. When sales merges two accounts in Salesforce, the store follows on the next load.

## Cutover Checklist

1. Import the Hasura metadata and confirm every table, relationship and permission came across.
2. Run the app's own queries against Provisa and compare the answers with Hasura's.
3. Point the app at Provisa and keep Hasura running, read-only, for one week.
