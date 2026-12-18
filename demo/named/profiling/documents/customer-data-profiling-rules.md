# Customer Data Profiling Rules

Harbor's customer records came to us with the acquisition. Before they are merged into our CRM, the data team profiles them every night and checks the results against the rules below. A rule that fails holds the merge until the owner of the records explains or fixes it.

## Customer Records

A customer is a person or business that has bought from Harbor or signed up to. Each record carries a name, an email address, a phone number, a country and a postal code. The email address and the phone number identify a customer in practice, though neither was ever declared unique in Harbor's system.

## Null Share

The null share of a column is the share of its rows with no value. A customer's name and email address may have a null share of at most 1 percent. Phone numbers may be missing for up to 20 percent of customers. Any column whose null share rises by more than 5 points between two runs is reported to the record owner the next morning.

## Duplicate Rows

A duplicate row repeats another customer in every profiled column, usually because one customer was entered twice under two numbers. Each run counts them. More than 50 duplicate rows in one run holds the merge until they are reviewed.

## Formats

Every column is expected to hold one format. A postal code column that holds both five-digit and nine-digit codes is reported, and so is a phone column that mixes national and international forms.

## Orders

An order belongs to one customer and is recorded in its currency. Order amounts are profiled for placeholder values such as 999999.99, which are removed before revenue is reported.
