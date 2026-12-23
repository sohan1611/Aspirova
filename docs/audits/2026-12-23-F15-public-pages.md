# F15: public pages, backup restore and accounts, 23 December 2026

Headless Chrome, signed out, 24 pages at 390 x 844 and 1280 x 900: home, jobs, a job search,
internships, competitions, scholarships, remote, the Hiring Calendar, companies, one company, one
listing, programmes, one programme, pricing, resume, saved, account, copilot, about, FAQ, contact,
report, privacy and terms.

| Check | Result |
|---|---|
| axe-core 4.12, WCAG 2.0 to 2.2 levels A and AA | no violations |
| Reports from the strict content security policy | none |
| Script and console errors | none |
| Sideways scrolling | none |
| One main heading a page | yes, on all of them |

axe finds only part of what a person would. The strict policy is still report-only on the live site. Read
its reports before axe runs, because axe fetches the stylesheets itself and triggers two.

The contact and privacy pages named Aspirova twice in their titles; both are fixed.

**Backup restore.** The backup of 22 December restored into a throwaway database on GitHub in 82 s: 8 s
to download, 59 s to restore and 15 s for the four migrations it was missing. The target is 30 minutes.
Every check passed, including that deleted accounts hold no personal data. No email can be sent from it.

**Accounts, by automated tests on a real Postgres.** One reader cannot read or change another's data on
the private routes (`test_cross_user_access.py`, `test_programme_watch_api.py`, `test_home_desk.py`,
`test_career_calendar.py`). Export holds only the reader's own rows. Deletion purges everything except
billing, and a deleted account cannot sign in. Unsubscribe links work in one click, for one person and one
preference. All of these passed on 23 December.

**Not covered yet, needs staging accounts:** the same flows by hand in a browser, a screen reader, the
sign-in return, a real resume upload, and the Razorpay sandbox.
