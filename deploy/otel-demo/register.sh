#!/bin/sh
set -eu
cd "$(dirname "$0")/../../backend"
cli() { .venv/bin/python -m app.services_cli "$@"; }
while read -r service deps; do
  # The dependency list is space-delimited input from the static manifest below.
  cli set "$service" --depends-on $deps
  cli slo set "$service" --availability 99.9 --latency-ms 500 --latency-target 99
done <<'SERVICES'
frontend-proxy frontend flagd-ui image-provider
frontend-web frontend-proxy
frontend ad cart checkout currency product-catalog recommendation shipping
checkout cart currency email payment product-catalog shipping kafka
cart valkey-cart
product-catalog astronomy-db
recommendation product-catalog
shipping quote
quote
payment
currency
ad
email
image-provider
accounting kafka astronomy-db
fraud-detection kafka
kafka
valkey-cart
astronomy-db
load-generator frontend-proxy
flagd-ui flagd
flagd
telemetry-docs
SERVICES
