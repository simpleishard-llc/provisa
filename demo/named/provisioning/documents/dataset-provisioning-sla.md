# Dataset Provisioning Service Levels

This note sets the service levels the data platform team keeps when it provisions the order margins dataset to finance and data science. It covers when each team is told the dataset is ready, when it may read it, and what each team is allowed to see.

## Products

Every product the roaster sells has a code and a name. Reports and pulls refer to a product by its name, and the name is unique in the catalog today. The code is the key: orders, prices and stock counts point at a product by its code.

## Notices and Pulls

When a new version of the dataset lands, the platform sends a notice to each consuming team. Finance is notified every five minutes and data science two minutes after finance. A team pulls the version its notice names, and 95 percent of pulls must finish within 60 seconds of the notice.

## Load Window

The dataset may be read from 00:30 to 23:59 UTC. A pull outside that window is refused, and the refusal says in plain words when the window next opens. The platform's own refreshes run at any hour.

## Margin

Margin is revenue less the cost of the goods sold. Finance reads margin in full. Data science reads the same rows with unit cost masked to zero, so margin there equals revenue and is used only for volume work.

## Reporting

Each Monday the platform team reports the number of pulls in the past week, the number refused and the slowest pull, by team.
