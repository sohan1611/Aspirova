# F01, F02: sending email through Cloudflare

Written 2026-12-23. The switch is built and tested. It is off: with no new settings, every email still goes through Resend exactly as before.

## Why

Resend's free plan allows 100 emails a day and 3,000 a month. On 22 December the digest reached 75 of 355 readers and put off 280. The founder ruled out Resend Pro ($20 a month) and asked for Cloudflare instead, with the Resend dependency removed at the end.

Workers Paid, which hosts the site already, includes 3,000 emails a month and charges $0.35 per 1,000 after that.

| Plan | Emails a month | Extra cost |
|---|---:|---:|
| Free allowance: 90 a day, 210 left for sign-in mail | 2,790 | $0 |
| Daily digest for all 355 readers, plus alerts | about 11,000 | about $3 |

At the free allowance each reader gets a digest about every four days. The application cap stays at 85 a day until the founder changes `EMAIL_DAILY_BUDGET`.

## How the switch works

`EMAIL_CLOUDFLARE_GROUPS` lists the groups that Cloudflare sends. Blank means Resend sends everything. Unknown names are ignored and reported in the logs, on the delivery page and in `delivery_health counts`. Valid names still take effect.

| Group | Emails |
|---|---|
| `alerts` | company, instant, closing-soon and saved-search alerts |
| `account` | payment, waitlist, report and account emails |
| `digest` | daily digest and weekly report |

A group with missing credentials or sender settings waits in the queue without using a budget slot or recording an attempt. The run reports the configuration error. It never falls back to the other provider, because that could send the same email twice.

Sign-up and password emails do not pass through this code. Supabase sends them over SMTP and they move separately.

## Never sending twice

Resend accepts a key that makes a retry safe. Cloudflare has no such key, so the rules differ.

| What happened | What we do |
|---|---|
| Could not connect, or Cloudflare definitely refused the request and it can be retried | Retry normally. An account recovery remains available. |
| No answer, a server error, or our worker crashed mid-send | It may have been sent. Alerts and digests are not sent again. Account mail is eligible for one recovery after 15 minutes if no delivery event has settled it. A recovery with an uncertain result or an abandoned lease uses that chance. |
| Rate or daily limit reached (429) | A usable `Retry-After` of up to 15 minutes sets when the email can retry. Otherwise digests wait until the next UTC day, and alerts and account mail use their existing backoff. Throttling does not use up an email's retry limit. |
| Token, permission or account problem (401, 403, 404) | The email is parked and the run logs an error. `delivery_health requeue --apply` sends it once the setup is fixed. |
| Cloudflare says the message is suppressed | We mark that message suppressed. |
| Cloudflare reports a hard bounce | We record the bounce and stop writing to that address. |

An HTTP 200 confirms a send when the response has a message ID and lists the intended recipient under `delivered` or `queued`. If acceptance is unclear, the log shows response types and list sizes.

An email whose last attempt on Resend was uncertain is retried on Resend only, with its original key, even after its group has moved.

A second receipt is better than a missing one, which is why account mail gets the single extra attempt.

## Delivery events

Cloudflare puts delivery events on the queue `aspirova-email-events`, which keeps them for 14 days. Each notification run, including the overdue report reminder, collects waiting events before sending. Collection skips a blank queue ID. A queue outage is reported and sending continues.

- Hard bounces and complaints stop future email to that address. This includes hard bounces of Supabase's own sign-in emails. A Cloudflare suppression event applies to the matching message only.
- Soft bounces and spam rejections mark the email as failed but do not block the reader.
- Cloudflare's documentation shows event ids in a different form from the ids in its send reply. Both are compared without brackets, then without the domain. If the ID is unknown, the address and subject must identify exactly one uncertain Cloudflare attempt in the preceding 24 hours, with no later Cloudflare attempt for that pair. Other events are stored as unmatched. Check the unmatched count after the first real send.
- Malformed events with a queue lease, including out-of-range timestamps, are counted and acknowledged. The remaining events in the batch are processed.

`/admin/delivery` and `delivery_health counts` now show sent, delivered, bounced, complained, deferred and uncertain emails for each provider over seven days, and the time of the last event.

## Order of the move

1. Test email to the founder's own address.
2. Alerts.
3. Account mail, and Supabase sign-in mail over SMTP. Turn off Cloudflare's Email preview first: it stores message content for about seven days, and those emails carry sign-in links.
4. Digests, only after Cloudflare confirms they are allowed. Its email service is for transactional mail, and the digest is on by default for every account. A suspension would stop all of our email. **Update, 23 December:** Cloudflare raised the limit to 1,000 a day and allows newsletters as an early beta if readers consented and can unsubscribe in one click. So the digest now asks first, and only readers who said yes move (`core/digest_consent.py`).
5. Remove Resend after seven healthy days in a row.

Leave a day or more between steps and check the counts for each one.

To undo a step, remove its group from `EMAIL_CLOUDFLARE_GROUPS`. New emails go back to Resend at the next run.

If Cloudflare declines the digest, Amazon SES would cost about $2 a month for the same volume.

## Capacity test, 28 December

The forecast is one digest a day for every account, about 365. Twice that is 730.

- On the live runs of 24 to 27 December, 74 or 75 digests took 714 to 849 seconds, about 10.6 seconds each. Almost all of it is the trip between GitHub and the database: 42 statements per email.
- The digest job stopped after 1,200 seconds, so four runs a day could reach about 440 readers. It now stops after 3,000 seconds, about 280 readers a run.
- Run on a local copy with 85,564 listings, 730 made-up readers, a budget of 1,000 and no real sending. Stopping after 110 emails a run served 440 of 730 in four runs. Stopping after 280 served all 730 in three. Nobody was served twice and nothing failed.

This proves the job, not the sending allowance. `EMAIL_DAILY_BUDGET` is still 85, and the monthly allowance that is included covers about 95 a day. Reaching every reader daily needs a higher budget, or fewer readers after the consent cut-off on 22 January.

## State on 28 December

- Alerts moved on 24 December, account email on 28 December. Supabase sign-in and reset email moved the same day. Test emails of both kinds reached the founder's Gmail inbox.
- Digests for readers with a stored yes use Cloudflare from the 28 December run. All other digests stay on Resend.
- Still open: seven days in a row with no important email delayed (24 to 27 December were healthy), and then removing Resend.

## Tests

`tests/test_cloudflare_email.py` covers group routing, every documented error code, uncertain sends, throttling, each event type, replays, a queue outage and two workers racing. No test reaches the network. The outage drill adds a Cloudflare run: of 20 readers, 10 sends never connect and 10 lose the reply; all 20 end up sent once.
