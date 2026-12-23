# F15: public page checks on the live site, 23 December 2026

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

**Not covered yet:** signed-in pages, a screen reader, sign-in return, resume upload, data export and
deletion, opt-out, the Razorpay sandbox, and the restore drill. Most need the staging accounts.
