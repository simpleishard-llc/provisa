# stripe-hooks

A Cloudflare Worker for `hooks.provisa.dev`. Stripe delivers its webhooks here instead of to cloud.
Cloud is suspended for most of the day, and a suspended cloud cannot answer Stripe within its 10 s limit.

Nothing here is deployed yet. Stripe still points at cloud until the maintainer approves the switch.

## Flow

The Worker has two halves. The `fetch` handler only checks, filters and queues, so Stripe gets its answer in milliseconds
whatever state cloud is in. The `queue` handler does the slow part: it wakes cloud when needed and delivers each
event, retrying for hours if it must. In order:

1. Stripe POSTs an event to `https://hooks.provisa.dev/stripe`.
2. The Worker reads `livemode` from the body and checks `Stripe-Signature` with the matching endpoint secret.
   The check allows 300 s of clock skew either way. Any failure gets a 400 and nothing is queued.
3. The Worker drops a verified event that is not Provisa's, answers 200 and queues nothing (`src/filter.ts`,
   REQ-2424). The main Stripe account also sells AskAmerica, and Stripe sends every event of an enabled type to
   every endpoint on the account, so without this AskAmerica's events would wake cloud. An event is forwarded only
   when both hold:
   - its type is one cloud acts on: `customer.subscription.created`, `.updated` or `.deleted` (the commerce
     plugin's `_SUBSCRIPTION_EVENTS`). Any other type is answered `{"received": true, "ignored": "event_type"}`;
   - an item of its subscription carries a Provisa price: the price's `lookup_key` or `metadata.provisa_key`, or
     its expanded product's `metadata.provisa_key`, starts with `provisa_` (the keys `stripe_setup.py` gives).
     Otherwise the answer is `{"received": true, "ignored": "foreign_price"}`.

   Each dropped event logs one JSON line, `{"message": "stripe-hooks: dropped", "reason", "event_id",
   "event_type", "livemode"}`, never the payload. Count them in Workers Logs by `reason`.
4. The Worker puts the raw body on the `provisa-stripe-events` queue and answers 200. If the queue send fails,
   Stripe gets a 500 and delivers again.
5. The queue consumer calls the front door's `GET /status`. When cloud is not `all_up`, it calls `POST /wake`
   and polls `/status` every `WAKE_POLL_SECONDS` for up to `WAKE_WAIT_SECONDS`.
6. When cloud is up, the consumer POSTs the raw body to `CLOUD_WEBHOOK_URL`. It signs the body in Stripe's header
   format (`t=<now>,v1=<hmac>`) with `FORWARD_SIGNING_SECRET`.
7. What happens next depends on cloud's answer:
   - 2xx: the message is acknowledged.
   - 5xx, a connection error, or cloud not up: the message is retried after `RETRY_BASE_SECONDS` × 2^(attempt−1),
     capped at `RETRY_MAX_SECONDS`.
   - Any other status (4xx): the message goes to `provisa-stripe-events-dlq` with reason `rejected`.
   - A retryable failure on attempt `MAX_ATTEMPTS`: the message goes to the dead-letter queue with reason
     `retries_exhausted`.

Each dead letter holds the original event plus `reason`, `attempts`, `last_status` and `last_error`. The
consumer's own `dead_letter_queue` setting is reached only if the consumer throws. Such a message holds only the
original event.

Cloud needs no code change. Its handler verifies the forward with `STRIPE_WEBHOOK_SECRET` exactly as it verifies
Stripe. The handler is already idempotent (`commercial/tests/test_billing_webhook_idempotency.py`), so a
redelivered event changes nothing.

## Settings

Plain settings live in `wrangler.jsonc` under `vars`.

The maintainer sets these secrets with `npx wrangler secret put <NAME>` from this directory:

| Secret | Value |
|---|---|
| `STRIPE_WEBHOOK_SECRET_LIVE` | Signing secret of the live-mode endpoint for `https://hooks.provisa.dev/stripe` (`whsec_...`). |
| `STRIPE_WEBHOOK_SECRET_TEST` | Signing secret of the test-mode endpoint for the same URL (`whsec_...`). |
| `FORWARD_SIGNING_SECRET` | A new random secret. Cloud's `STRIPE_WEBHOOK_SECRET` is set to the same value at cutover. |
| `FRONT_DOOR_STATUS_TOKEN` | Terraform output `front_door_status_token` (`terraform/gcp-saas`). |

The queues are created once:

```bash
npx wrangler queues create provisa-stripe-events
npx wrangler queues create provisa-stripe-events-dlq
```

## Firewall cloud needs (not applied)

The consumer's requests leave from Cloudflare's address ranges, published at https://www.cloudflare.com/ips-v4.
Today `provisa-saas-allow-protocols` and `provisa-saas-allow-front-door-status` admit only `client_cidrs`, so
those requests would be dropped. [inferred: Workers have no fixed egress address outside the Enterprise plan]

The change needed in `terraform/gcp-saas/main.tf` is one new rule:

```hcl
resource "google_compute_firewall" "cloudflare_hooks" {
  name    = "provisa-saas-allow-cloudflare-hooks"
  network = google_compute_network.main.name

  allow {
    protocol = "tcp"
    ports    = ["443", tostring(var.front_door_status_port)]
  }

  source_ranges = var.cloudflare_cidrs # the list at https://www.cloudflare.com/ips-v4
  target_tags   = ["provisa-saas-node"]
}
```

Do not add these ranges to `client_cidrs`. That list also feeds the front door's `activity_cidrs`, and traffic
from it must not wake cloud or keep it up. The consumer wakes cloud on purpose through `POST /wake`, and the
front door's boot grace keeps it up while the queue drains.

## Cutover (maintainer)

The order matters at step 4. Until then, nothing changes for Stripe or cloud, and each step can be undone.

1. Create the queues and set the four secrets. Deploy with `npx wrangler deploy`.
2. Apply the firewall rule above.
3. Before any Stripe change, check that the deployed Worker can reach `https://cloud.provisa.dev:9443/status`.
   A Worker reaching a port other than 443 on a host outside Cloudflare's proxy is not proven by these
   tests. [inferred]
4. Set cloud's `STRIPE_WEBHOOK_SECRET` to `FORWARD_SIGNING_SECRET` and point the Stripe endpoint at
   `https://hooks.provisa.dev/stripe`, at the same time. Direct deliveries from Stripe stop verifying the moment the
   cloud secret changes.
5. Check the dead-letter queue after the first deliveries, in the dashboard under Queues >
   provisa-stripe-events-dlq.

## Tests

```bash
npm ci
npx vitest run
npx tsc --noEmit
```

The tests run inside workerd through `@cloudflare/vitest-plugin` (Miniflare). Every outbound `fetch` is stubbed,
and an unstubbed URL fails the test, so the tests never contact cloud or Stripe.

In CI the Workers workflow (`.github/workflows/workers.yml`) runs the same three commands on the repository's
Node (`.nvmrc`): on a push to `main` that changes `workers/`, and on a dispatch naming the package
(`ci-test.sh <branch> workers stripe-hooks`).
