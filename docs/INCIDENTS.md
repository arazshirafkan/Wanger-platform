# When something breaks

For whoever is on duty. First stop the damage, then tell people, then look for the cause.

## Who notices

| What | Who tells you |
|---|---|
| A product is down, a job failed for good, costs or the database run full, a new ticket | Mail to owners (and admins, or support), and Telegram for those who linked it |
| The platform itself is down, or an alert reached nobody | The GitHub workflow *Tick* fails, and GitHub mails the owner |
| The nightly backup failed or could not be restored | The workflow *Backup* fails, same way |

Limits: *Tick* runs every half hour at best, and GitHub may start it late. For faster notice, add a free outside
monitor on `/readyz`. If mail and Telegram are both broken, only *Tick* tells you.

## Targets

These are goals until a drill on the real hosts has confirmed them.

| | Target | Why |
|---|---|---|
| Data lost at worst | 24 hours | Nightly backup. Neon's own history may give less; check your plan |
| Back after a bad release | 15 minutes | Redeploy the previous one |
| Back after losing the database | 2 hours | New database, restore, new address in Render |

## Severity

| | Example | Act | Tell users |
|---|---|---|---|
| 1 | Data of others visible, credits lost, nobody can sign in | At once | At once on the status page; mail if their data is affected |
| 2 | One module or product down | Same day | Status page |
| 3 | A failed job, a slow page | Next working day | No |

## First ten minutes

1. Open `/readyz`, the dashboard page *Alerts and jobs*, and Render's log. Every error carries a `request_id`.
2. Did it start with a release? **Roll back first** (below), think later.
3. Publish an incident on *Service status*: what does not work, when the next message comes. No internal details.
4. Note times and what you did. You need it for the review.

## Recipes

**Bad release.** Render → *Events* → the last good deploy → *Rollback*. The older release accepts the newer database. If
it stops with `needs a release with migration … or later`, it is not compatible on purpose: repair forward, or restore
the backup from before the release. Do not run `downgrade` in production: it deletes the newer data.

**Jobs failed.** *Alerts and jobs* shows the error. Repair the cause, then *Run again*. Mail and notifications that are
run again can arrive twice; credits cannot be counted twice.

**Notifications do not arrive.** The alert names the channel and the last error. Check the provider's key, limit and status
page. It closes by itself when messages are sent again; the failed ones are not repeated.

**Unusual use.** Look at the product's page and its keys. A bug or a stolen key: revoke the key, or switch the feature off.

**A webhook was switched off.** Repair the receiver, switch the webhook on, and send the failed deliveries again.

**One feature of a product misbehaves.** *Flags and settings* → *Switch off*. Products using the SDK notice within a
minute.

**A key leaked.** Revoke it on the product's page; it stops at once. Then look in the audit log for `actor` = that key.
If `WP_SECRET_KEY` or the signing key leaked, rotate it ([DEPLOYMENT](DEPLOYMENT.md#operations)).

**A staff account was taken over.** Suspend it (only owners can do this to an admin); all its sessions end. Filter the
audit log by its id and undo what it did.

**An owner lost phone and recovery codes.** Another owner removes the second step on the user's page. The only owner runs
`wanger-platform reset-second-factor <address>` with the production `WP_DATABASE_URL`. Both are recorded and mailed.

**The database is gone or damaged.** Create an empty one, run `infrastructure/restore.sh` with the newest file from the
backup repository, put its address into `WP_DATABASE_URL`. The script compares the number of rows of every table. You
also need the passphrase and `WP_SECRET_KEY`: without that key, second factors and webhook secrets cannot be read.

**Neon stops writing** (storage limit). Free space or move to a paid plan; the owner decides about paying.

**Personal data was exposed.** Stop it, keep the logs, write down whose data and since when. Laws set short deadlines for
telling authorities and users: call the lawyer on the same day.

## Afterwards, within a week

Five questions, one page, no blame: what happened, how did we notice, what did it do to users, why was it possible,
what changes so that it does not happen again (with a name and a date).

## Drill, every three months

Restore the newest backup into an empty database, roll back one release on staging, and check that a test alert arrives.
