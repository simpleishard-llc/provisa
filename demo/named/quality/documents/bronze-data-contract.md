# Bronze Feed Data Contract

The five shops send their sales as a feed, one batch a day. Bronze keeps every batch exactly as it arrived. This contract says what a batch must hold before its sales reach silver and gold.

## Shops

A shop is one of the chain's five stores, known by its code, S-01 to S-05, and its name. A shop code in the feed counts when, trimmed and upper-cased, it is one of the five.

## Feed Lines

A feed line is one line of a batch: a sale, when it was sold, how many, the shop, the product and the price of one. Lines are never changed or deleted after landing. A correction arrives as a new line in a later batch.

## Sale Ids

Every line carries a sale id. The id identifies the sale but is not unique in bronze: a shop that resends a sale sends the same id again, and silver keeps the latest line for each id.

## Prices

The feed writes the price of one as text, sometimes with a dollar sign. A price counts when, its dollar sign dropped, it is a number with at most two decimals. The invalid price share is the number of lines whose price does not count divided by the number of lines.

## Batches

A batch passes when every line passes every check: a sale id present, a known shop, a quantity above zero and a price that counts. A batch that fails any check is held out of silver whole, and the batches before it stay.
