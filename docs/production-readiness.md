# Production readiness review

8 December 2026, after Phase 8.6. "Tested" means it was run, not only read. **The platform is not
ready for paying customers yet.** The software is in good shape; what is missing is listed first.

## Before anyone outside uses it
| # | Missing | Why it blocks |
|---|---|---|
| 1 | **Who may sign up** | Anyone who finds the site can create a business, without confirming their email, and use up to 1,000 minutes or $50 a month at your cost. Close sign-up or approve new businesses, and require a confirmed email |
| 2 | **Online speech-to-text and text-to-speech** | Only the free local servers are connected. On an ordinary server they are too slow for a phone call |
| 3 | **Search model for documents** | Runs on Ollama on this PC. The server needs its own, or an online one |
| 4 | **The online language model, tried on real calls** | It is connected in code, but every voice test so far used the free local model |
| 5 | **A server, a domain and a mail service** | Then the voice and load tests again there: numbers from a PC don't carry over |
| 6 | **Backups copied off the server** | See disaster-recovery.md. Until then, losing the server loses everything |
| 7 | **A real phone line and real callers** | All phone tests used a local softphone and synthetic voices. An Indian carrier needs business documents (KYC) |
| 8 | **Terms, privacy policy, consent to recording** | Callers' voices and numbers are personal data. Outgoing calls in India also fall under TRAI's rules. Needs a lawyer, not code |

## Soon after
| Missing | Until then |
|---|---|
| Shared file storage (S3-compatible) | Recordings stay off with LiveKit Cloud |
| Two-step sign-in | Password only, with limits on attempts |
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
| Automatic checks on GitHub | Fixed, to be confirmed | Failed on every push from 8.1 to 8.5. Passes in a copy of that setup on this PC; the first real run is the push of 8.6 |
