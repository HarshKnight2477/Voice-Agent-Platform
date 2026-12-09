# Production readiness review

9 December 2026, after Phase 9.1. "Tested" means it was run, not only read. **The platform is not
ready for paying customers yet.** The software is in good shape; what is missing is listed first.

## Before anyone outside uses it
| # | Missing | Why it blocks |
|---|---|---|
| 1 | **Keys for the online services, tried on real calls** | Speech, model and search are connected (9.1) and tested against stand-ins, not yet with a real key. Paste keys on the AI services page, test, then make real calls |
| 2 | **A server, a domain and a mail service** | Then the voice and load tests again there: numbers from a PC don't carry over |
| 3 | **Backups copied off the server** | See disaster-recovery.md. Until then, losing the server loses everything |
| 4 | **A real phone line and real callers** | All phone tests used a local softphone and synthetic voices. An Indian carrier needs business documents (KYC) |
| 5 | **Terms, privacy policy, consent to recording** | Callers' voices and numbers are personal data. Outgoing calls in India also fall under TRAI's rules. Needs a lawyer, not code |

## Soon after
| Missing | Until then |
|---|---|
| Shared file storage (S3-compatible) | Recordings stay off with LiveKit Cloud |
| Two-step sign-in | Password only, with limits on attempts. Matters most for the operator's account |
| Pages for team members and business settings | Only through the API |
| Deleting a business or an account | By hand in the database |
| A second speech provider and a second server | An outage there means an apology, or no service |
| Backups more often than every 6 hours | Lower `BACKUP_EVERY_HOURS`, or use a managed database |
| Taking payment from businesses | Usage is counted; invoices are by hand |
| Hindi and other languages | The turn-taking rules are English only |

## Checked
| Area | State | Evidence |
|---|---|---|
| One business can't see another's data | Tested | Every endpoint and table, automatically (8.2) |
| Sign-in, roles, request forgery | Tested | Same sweep (8.2) |
| Secrets | Tested | Carrier and integration passwords are encrypted; no keys found in the git history (pattern search) |
| Known vulnerabilities in packages | Tested | None found, Python and dashboard, 8 December |
| Outages of model, speech, database, Redis | Tested | Live drills (8.3) |
| Limits on calls, minutes and spending | Tested | 8.4. Incoming calls have no hard spending stop |
| Conversation quality | Tested with synthetic voices | 40 of 40 (8.5) |
| Backup and restore | Tested | 24 of 24 checks (8.6) |
| Old data is deleted | Tested | 8.6. Before, the setting existed but did nothing |
| Told when something breaks | Partly | Emails for backups and disk. An outside uptime monitor still has to be set up |
| Automatic checks on GitHub | Tested | Passed on the push of 8.6 |
| Who may sign up | Tested | Closed when hosted, confirmed email required (9.1) |
| Attacks on a hosted copy | Tested | 39 of 39 (`scripts/security_check.py`, 9.1) |
| An AI service that is too busy | Tested with stand-ins | Calls carry on (9.1) |
