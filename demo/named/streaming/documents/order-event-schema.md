# Order Event Schema

Every order placed at a till or online is published to the orders topic within a second. This note is the agreement between the point-of-sale team, who publish the events, and the analysts who read them.

## Order Events

An order event is one JSON message: the order id, the product id, the region code, the quantity and the time it was placed, in UTC. The order id is unique; an event sent twice carries the same id and is counted once.

## Regions

A region is an area the shop sells in, known by its code, such as eu-west, and its name. The region code on an event must be one the catalog lists.

## Products

The product id on an event must be one the catalog lists. The price of an order is the catalog price at the time it is read, not a price carried on the event.

## Order Volume

Order volume is the number of orders placed in a period. The dashboard shows it for the last five minutes, by region, and refreshes as each batch of events lands.
