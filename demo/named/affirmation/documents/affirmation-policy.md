# Trade Affirmation Policy

Larkspur Asset Management affirms every trade on its trade date. This policy says what the middle office checks before it affirms a trade, and what it does with a trade that fails a check. It applies to the equity desks and to every market the funds trade in.

## Orders

The trader enters each order in the order system with the security's ISIN, the side, the quantity, the market and the broker. The ISIN names the security; the order id is the key the other systems use. A trader's name is recorded on each order and is personal data, so reports on the desk's breaks name the order and the broker, not the trader.

## Allocations

An allocation is the part of an order given to one fund. The order system allocates each order to the funds before the market closes, and each allocation gets its own trade reference. The broker's confirmation and the custodian's instruction carry that reference, so it is the one key that ties the four systems together.

## Confirmations

The broker is the firm that executed the order. It sends a confirmation of each allocation through the matching platform, with its side, quantity, price, commission, net amount, settlement date and the account it will deliver to. Brokers are known by their code: HRBR, NFCM and OSTB.

## Standing Settlement Instructions

Each fund keeps one standing settlement instruction for each market: the custodian and the safekeeping account its securities are held in. The broker must deliver to exactly that account. A safekeeping account number identifies the fund's holding in that market, and it is checked character by character.

## Breaks

A break is any difference between the four records of one allocation: a missing confirmation or instruction, a different side, quantity, price, settlement date, net amount or delivery account. The price may differ from the average execution price by no more than one basis point. Every other field must agree exactly.

## Affirmation

An allocation is affirmed when all four records agree. Affirmation is logged at the desk's time and cannot be undone; a correction afterwards is a new trade. Each market has a cutoff on the trade date, and an allocation not affirmed by then is at risk of failing to settle.

## Failed Settlement

A trade that fails to settle accrues a penalty each day, in basis points of its value, at the rate its market sets. The break queue is worked in order of time left to the cutoff, and then by the penalty a day.
