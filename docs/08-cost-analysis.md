# 8. Cost analysis

Prices come from web searches in December 2026. The provider pages were **not opened directly**, so every price is
`PARTIALLY VERIFIED`: look at the linked page before you decide. Traffic figures are `ASSUMPTION`s. All in US dollars,
without tax.

## Prices used

| Provider | Free | First paid step | Source |
|---|---|---|---|
| Neon | 100 CU-hours a month per project; storage 1 GB (older sources: 0.5); no bill for overuse | $0.106 per CU-hour, $0.35 per GB-month | [pricing](https://neon.com/pricing), [limits](https://neon.com/faqs/free-plan-limits-and-quotas) |
| Render | 750 hours a month, sleeps when idle; free PostgreSQL ends after 30 days | Starter web service $7 (512 MB, 0.5 CPU) | [free](https://render.com/docs/free), [pricing](https://render.com/pricing) |
| Cloudflare Pages | 500 builds a month, 20,000 files, unlimited static requests | not needed | [limits](https://developers.cloudflare.com/pages/platform/limits/) |
| Cloudflare R2 | 10 GB-month | not needed here | [pricing](https://developers.cloudflare.com/workers/platform/pricing/) |
| Supabase | 2 projects (both used), 500 MB, sleeps after a week | Pro from $25; extra project about $10 | [pricing](https://supabase.com/pricing) |
| Railway | small credit; sources say $5 or $1 | Hobby $5 with $5 of usage | [plans](https://docs.railway.com/pricing/plans) |
| AWS | up to $200 credit, 6 months | RDS db.t4g.micro about $12 for the database alone; Lightsail price not found | [free](https://aws.amazon.com/free/), [RDS tracker](https://www.bytebase.com/dbcost/rds/instance/db.t4g.micro/) |
| Resend | 100 a day, about 3,000 a month | $20 for 50,000 | [pricing](https://resend.com/pricing) |
| Brevo | 300 a day, with its logo | from $9 for 5,000 (sources differ) | [help](https://help.brevo.com/hc/en-us/articles/208580669) |
| Oracle Always Free | reported cut to 2 OCPU and 12 GB in 2026; idle machines may be taken back | – | [docs](https://docs.oracle.com/en-us/iaas/Content/FreeTier/resourceref.htm) |

## Scenario A: free (first months)

Render Free + Neon Free + Pages + Resend or Brevo Free: **$0 a month.** No domain needed if Brevo accepts a single
sender (check). A domain costs a yearly fee; no price was researched.

Does the database budget hold? At 0.25 CU, awake all month is 0.25 × 730 ≈ 182 CU-hours: too much. With a pause of 15
minutes between worker looks and about 5 minutes awake each time, about a third of that, ≈ 61 CU-hours: enough. Real
traffic adds to it. **When the limit is reached, writes stop: that is an outage, not a bill.**

## Scenario B: first real use (`ASSUMPTION`: some thousand users, no sleeping)

| Part | Calculation | A month |
|---|---|---|
| Render Starter | fixed | $7 |
| Neon Launch | 0.25 CU × 730 h × $0.106 + 5 GB × $0.35 | ≈ $21 |
| Resend Pro, if over 100 mails a day | fixed | $0–20 |
| Pages | free | $0 |
| **Sum** | | **≈ $28–48** |

Before that, the cheapest useful step is Render Starter alone ($7): no more slow first visits.

## Scenario C: growth (`ASSUMPTION`: some ten thousand active users)

| Part | Calculation | A month |
|---|---|---|
| Two web instances and a worker | price of larger Render instances was not verified; three Starters as a lower bound | from $21 |
| Neon Launch, 1 CU on average | 730 × $0.106 + 20 GB × $0.35 | ≈ $84 |
| Mail, 50,000 | fixed | $20 |
| Shared rate limits (Redis) | not researched | ? |
| **Sum** | | **from ≈ $125** |

At this size a single managed server may be cheaper; compare then, with measured load.

## What really costs money

Not hosting: **AI calls of the products.** The Platform helps by limits per plan, credits that must be spent before the
call, and `PUT /v1/costs`, which shows the provider's cost per product. Set provider budgets as well.

## Rules

- No provider gets a payment method without the owner's decision.
- Move to a paid step when a limit was reached for two weeks, not before.
- Everything runs from one container and plain PostgreSQL, so leaving a provider means a restore and a new address
  setting. Only the public address (the token issuer) must stay: **own a domain before products depend on it.**
