# Churn Model Card

The churn model scores how likely each current customer is to cancel. It ships as a Python package with its fitted scikit-learn model, and as a JavaScript twin with the same coefficients.

## Intended Use

The account teams use the score to choose whom to call first. It is not used to set prices or to refuse service. A customer is scored only by a reader who may see that customer: the EU account team sees EU customers' scores only.

## Inputs

The model reads one row for each current customer: plan, billing region, months as a customer, average sign-ins a month over the last year, and support tickets in the last year. A customer who has cancelled is not a current customer and is not scored.

## Score

The churn risk is a number from 0 to 1: the model's estimate of the chance the customer cancels in the next three months. A score of 0.7 or above is high risk. Each score carries the reasons that raise it most, in words.

## Limits

The model was trained on customers who joined in the last three years. Its scores for a new plan, or for a region it has not seen, are not reliable until it is retrained.

## Churn Rate

The churn rate is the number of customers who have cancelled divided by the number of customers. The model is retrained when the churn rate moves by more than two points from the rate it was trained on.
