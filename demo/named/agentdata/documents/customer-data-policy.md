# Customer Data Policy

The order database answers questions from support agents, analysts and the AI assistants that work for them. An assistant is held to the same rules as the person it works for.

## Customer Records

A customer is a person or business that has placed at least one order with us. Each has a name, an email address and a sales region: North, South, East, West or Central. Two customers may share a name. The customer's id is the key, and every other table points at a customer by that id.

The email address is personal data. Support may read it to answer the customer, with the part before the @ hidden. Analysts never read it.

## Orders

An order belongs to one customer and is processing, shipped or cancelled. A cancelled order stays in the database and is left out of anything that sums what customers spent.

Each order has one or more lines. A line names a product, how many were ordered and the price of one at the time of the order.

## Regional Support

A support agent works one region and reads that region's customers and their orders, and nothing else. Support never reads prices.

## Order Value

Order value is what an order's lines came to: quantity times the price of one, summed over its lines. The average order value is the total over every line divided by the number of orders those lines belong to. The order count counts every order, cancelled ones included.
