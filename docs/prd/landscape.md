# Landscape notes

Part of the [product requirements](prd.md).

The loop this bot is built around, proposing a change to an existing issue from what a team said, is already on sale. So the project's contribution has to be what no product documents together: explicit standards, owner controls, a record of outcomes, self-hosting on the team's own model, and measured accuracy.

> **How to read this page.** These notes rest on public pages read on November 30, 2026. No product was tested hands-on. Descriptions of products are their vendors' own claims, and "not documented" does not prove a feature is absent. Products change quickly, so check the linked sources before relying on any cell. A simple comparison from public documentation is planned again at the v1.0 release.

## Closest products

| Feature | [Troopr](https://www.troopr.ai/ai-scrum-assistant) | [Telos](https://telos-ai.org) | [Atlassian native](https://support.atlassian.com/loom/docs/get-ai-suggested-work-item-updates-from-loom-meetings-in-jira/) | This project (planned) |
| --- | --- | --- | --- | --- |
| Reads async Slack standups | Yes | Yes, in designated channels | Only when someone asks | Yes |
| Proposes changes to existing issues | Status, assignee, due date, links | Status, comments, blockers, dates | For Loom-recorded meetings only | Yes |
| Who is asked | The issue's owner | One reviewer, in a batch | Whoever recorded or owns the meeting, inside Jira | The issue's owner, by DM |
| Responses | Confirm, edit, dismiss with a reason | Approve, edit, reject | Accept, discard, accept all | Accept, edit, reject with a note, mute |
| Mute | Not documented | Not documented | Not documented | Yes |
| Standards per issue type | Not documented | Not documented | A readiness agent grades issues, but proposes nothing to owners | Explicit rules |
| Memory users can inspect | Yes, reviewable | Not documented | Per-channel instructions | Yes, with history and undo |
| Dashboard of outcomes | Not documented | Not documented | Usage dashboards only | Yes |
| Self-hosted | Enterprise plan only | Not documented | No | Yes |
| Team's own LLM key | Not documented | Not documented | No | Yes |
| Open source | No | No | No | Yes |
| Cost for 10 people | [$0](https://www.troopr.ai/pricing) | [$250 a month](https://telos-ai.org/pricing) | An allowance, then [metered](https://support.atlassian.com/rovo/docs/rovo-usage-limits/) from December 3, 2026 | LLM usage only |

Troopr also goes further than this plan in places. Its documentation describes drafting from code activity, joining live standup calls, and support for Teams and Jira Data Center.

## What already exists

These are built in their plainest form here, and none is presented as new.

- **Staleness alerts:** scheduled Jira Automation rules, Troopr routines, the Jira Delivery Agent and Marketplace apps.
- **Standup digests and status summaries:** every project-management suite.
- **Slack cards that transition, assign and comment:** the official Jira Cloud for Slack app.
- **Thread or meeting to new ticket:** the `@Jira` agent in Slack and most meeting notetakers.
- **Status changes from pull requests:** default rules in Linear, and Jira smart commits.

## Where the project is still alone

No product or open-source project found documents these five together:

1. Team standards and what the owner said, joined in one drafted change.
2. Accept, edit, reject with a note, and mute in one DM.
3. A record of every proposal and its outcome.
4. Open source and self-hosted, in one file, on the team's own LLM key.
5. A team memory with history and undo.

No vendor found publishes how often its proposals are right. A simulated team with known answers can score every proposal, which makes measured accuracy the most distinctive thing this project can publish.

## Mechanisms to borrow

| Mechanism | Seen in | Use here |
| --- | --- | --- |
| Reminders that fire near the target, two days later, four days later, then stop | [Swarmia](https://www.swarmia.com/changelog/2023-01-31-review-nudges-and-automated-change-failure-detection) | The opt-in reminder ladder |
| Report-only rules, and a preview of how often a rule would have fired | [LinearB](https://linearb.helpdocs.io/article/3mg383y7xh-feature-goals) | Per-rule modes and the standards preview |
| One message per owner, and nothing when nothing is due | [DX](https://docs.getdx.com/scorecards/initiatives/), [Cortex](https://docs.cortex.io/improve/initiatives) | The digest |
| A time-bound exemption with a reason | [Cortex](https://docs.cortex.io/standardize/scorecards/rule-exemptions) | Mute |
| Show, auto-apply or hide per field, with reasoning in place of a confidence score | [Linear](https://linear.app/docs/triage-intelligence) | Later per-rule autonomy, and the evidence line |
| A dismissal reason that becomes a standing rule | [Troopr](https://www.troopr.ai/ai-scrum-master) | Reject notes feeding memory |
| Start with 5 to 10 agreements | [Swarmia](https://www.swarmia.com/blog/agile-team-working-agreements/) | Starter standards |

## Cautions from published experience

- **One-click fixes break on required fields.** [LinearB](https://linearb.helpdocs.io/article/f2wvgwp7od-one-click-jira-ticket-creation-with-worker-b) documents that its ticket button is unavailable on projects with mandatory custom fields. The lesson: read each project's field and transition requirements before drafting.
- **Auto-closing drives people away.** A [study](https://arxiv.org/abs/2305.18150) of 20 projects with a stale bot found faster closure and fewer active contributors. The lesson: never close or move an issue without consent.
- **A false "done" destroys trust.** One [customer post](https://feedback.clickup.com/ai-super-agents/p/clickup-ai-not-ready-and-souring-entire-platform) on a vendor's feedback board describes a bulk update that an agent reported as done when it was not. The lesson: report a change as applied only after Jira confirms it.
- **Rankings of people backfire.** Show teams and rules, never a list of the worst assignees.
- **Evidence for nudges is narrow.** Trials at [Microsoft](https://arxiv.org/abs/2011.12468v5) and [Meta](https://newsletter.getdx.com/p/accelerating-code-reviews-with-nudges) cut review times by 60% and 6.8%, but only for code review. No independent study of ticket-hygiene nudges was found.

## Open source and components

No open-source project found does this job in a reusable form. A GitHub search for "jira hygiene" on the research date returned 21 repositories, none with more than one star.

| Decision | Items | Why |
| --- | --- | --- |
| Adopt | `slack-bolt`, SQLAlchemy with Alembic, APScheduler 3.11, Pydantic AI or Instructor, `httpx` or its successor `httpx2`, `pytest-recording`, `respx` | Maintained, permissively licensed, released during 2026 |
| Write | A thin Jira Cloud client covering about ten endpoints | A small client is easy to keep current, and the `jira` package had gone 16 months without [a release](https://pypi.org/project/jira/) |
| Avoid | LiteLLM | [Compromised](https://www.helpnetsecurity.com/2026/10/22/litellm-compromised-supply-chain-attack-pypi-docker/) on PyPI in March and October 2026 |
| Avoid | APScheduler 4, MCP on the core path, n8n or Activepieces as host | Alpha since 2022; no buttons or events over MCP; no place for the memory editor or dashboard |
| Study | [mySlackAgent](https://github.com/omerm55/mySlackAgent), [jibsa-ai](https://github.com/peterjhwang/jibsa-ai) | mySlackAgent is the closest by behavior, but has no license file, so nothing can be reused. jibsa-ai is the closest by stack. |
| Test data | [Public Jira Dataset](https://zenodo.org/doi/10.5281/zenodo.5882881), [OrgForge corpus](https://huggingface.co/datasets/aeriesec/orgforge) | 2.7 million real issues under CC BY 4.0, and generated standups with tickets under MIT. No public set of real standups was found. |

## Likeliest change

Atlassian already matches spoken decisions to issues for Loom recordings, and already reads Slack threads on request. Joining the two would close the central gap. This is an inference from shipped features, not an announcement.

The gaps a hosted, metered vendor has least reason to close are self-hosting on the team's own key, explicit reviewable rules, mute in the recipient's hands, and a decision record the team owns. Those are the parts this project builds first.
