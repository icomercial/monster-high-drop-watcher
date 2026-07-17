# Monster High Drop Watcher 🦇

An always-on AWS agent that watches [Mattel Creations](https://creations.mattel.com/pages/monster-high) for Monster High collectible drops and emails me when something changes — so I never have to refresh the page again.

Built for the **AWS Builder Center Weekend Agent Challenge** (`#agents`).

## What it does

Every morning at 8:00 AM the agent wakes up on its own, checks the Monster High collection, and compares it against yesterday. If anything changed, an AI writes me a short email. If nothing changed, it stays quiet.

It detects:

- 🆕 **New products** (a fresh drop)
- ♻️ **Restocks** (sold out → available again)
- ❌ **Sold-out** items
- 💲 **Price changes**

The trigger is a schedule, not a button — the work happens while I'm asleep.

## Architecture

```
EventBridge Scheduler  (8:00 AM daily)
        |
        v
     AWS Lambda  ------>  Mattel Creations products.json
        |   \
        |    \--> Amazon S3  (read yesterday / write today)
        |
        |--> Amazon Bedrock (Nova)  writes the email
        |
        v
     Amazon SNS  ------>  my inbox
```

| Service | Role |
|---------|------|
| Amazon EventBridge Scheduler | Triggers the agent daily |
| AWS Lambda (Python 3.12) | Fetches, compares, decides |
| Amazon S3 | Stores yesterday's snapshot |
| Amazon Bedrock (Nova) | Writes the email in natural language |
| Amazon SNS | Delivers the email |

## How it works

1. Download the Monster High collection as JSON (Shopify's `/collections/monster-high/products.json`).
2. Build a snapshot: title, price, and availability per product.
3. Load yesterday's snapshot from S3.
4. Diff the two snapshots.
5. If there are changes, Bedrock turns them into a readable email, sent via SNS.
6. Save today's snapshot to S3 for tomorrow.

The first run just saves a baseline and sends a "monitoring started" message. If the Bedrock call ever fails, the agent falls back to a plain-text summary so a notification always goes out.

## Configuration

The Lambda reads these environment variables:

| Variable | Example |
|----------|---------|
| `BUCKET_NAME` | `mh-watcher-2026` |
| `STATE_KEY` | `monster_high_state.json` |
| `SNS_TOPIC_ARN` | `arn:aws:sns:us-east-1:123456789012:monster-high-alerts` |
| `MODEL_ID` | `amazon.nova-lite-v1:0` |
| `COLLECTION_URL` | `https://creations.mattel.com/collections/monster-high/products.json` |

## Cost

Runs once a day and stays comfortably within the AWS Free Tier.

---

*Built during the AWS Builder Center Weekend Agent Challenge — one weekend, one always-on agent, zero manual refreshes.*
