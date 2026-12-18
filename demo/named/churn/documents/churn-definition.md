# Churn Definition

The customer success team and the data science team use one definition of churn. A model trained on any other definition is not used to plan outreach.

## Customers

A customer is an account that has paid for at least one month of the basic, pro or team plan. The email address on the account identifies the customer: one address, one customer. The address is personal data, and the analyst reads it with the part before the @ hidden.

## When a Customer Has Churned

A customer has churned on the day they cancel. An account that stops signing in but keeps paying has not churned. The churn rate is the number of customers who have cancelled divided by the number of customers, counted over everyone who was ever a customer.

## Monthly Usage

Usage is recorded once a month for each customer, for the last twelve months: how many times they signed in and how many support tickets they opened. A month with no sign-ins is recorded as zero, never left out.

## Training Data

The model is trained on one row a customer: plan, region, tenure, the year's average sign-ins a month, the year's tickets, and whether they churned. Rows are read through the analyst role, so the model never sees an unmasked email address.
