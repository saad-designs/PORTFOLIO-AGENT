# Agency architecture: CEO brain + worker agents

The owner's goal: a personal agency. A CEO-level central brain gathers what worker agents
find, learns from it, and recommends what to do with the portfolio. Everything runs free
(Oracle VM, Supabase Postgres, Groq / Gemini free tiers).

```
                    CEO (central brain)
     reads reports · keeps the knowledge base · writes briefings
                           │
  ┌──────────┬─────────────┼─────────────┬──────────┐
Social      News       Business        Email     WhatsApp      (+ "You": notes from the app)
```

## Build order (one PR each)
1. Brain foundation (this PR): reports, knowledge, briefings, CEO job, Agency screen, in-app inbox, Discord alerts.
2. News agent: RSS feeds (Dawn, Business Recorder, Express Tribune, The News, Reuters, Google News per holding).
3. Business + Email agents: Gmail (read-only) PDFs and images, company sites, quarterly numbers and trends.
4. Social agent: YouTube channels (ARN Securities, Abdul Rehman Najam, Meeshal Khan, Investkaar,
   Sarmaaya Financials) via the free YouTube Data API + transcripts. Instagram / LinkedIn have no free
   legitimate API: forwarded through WhatsApp or email instead.
5. WhatsApp agent: two-way bot on a spare number (later).

## The contract every worker follows
A worker never decides anything. It files **reports** into `pm.agent_reports`:

| field | meaning |
|---|---|
| agent | `news`, `social`, `business`, `email`, `whatsapp`, `manual` |
| title, summary | what was found, in plain words (summary ≤ 2,000 chars) |
| url | where it came from (always, when there is one) |
| symbols | PSX symbols it concerns (may be empty: market-wide) |
| importance | 1 (trivia) … 5 (act now) |
| published_at | when the source published it |
| dedupe_key | unique: the same item is never filed twice |

## The CEO
A scheduled job (`ceo_briefing`, 08:30 and 17:30 PKT on weekdays, or "Run now"):
1. Reads the reports not yet seen by a briefing, the active knowledge base and the live portfolio
   (with its honest price statuses).
2. Asks the LLM for strict JSON: headline, summary, recommendations, lessons learned, risks.
3. Keeps only valid output:
   - Actions: buy / add / hold / trim / sell / watch.
   - Buy / add only for holdings or watchlist symbols: the owner curates the Shariah-compliant universe.
   - Sources must be real report ids.
4. Saves the briefing and upserts lessons into `pm.knowledge`. Lessons are "learning": rules,
   tactics, company notes, facts, each with sources. The owner can switch off or delete any of them.
5. Marks the reports as seen and sends "CEO briefing ready" to the inbox (plus Discord when configured).

Nothing is ever traded automatically; KTrade executes, the owner decides.

## Delivery
- **In-app inbox:** every alert (`pm.alerts`) with read / unread, a bell with a badge on Home.
- **Discord:** optional. A webhook URL in `DISCORD_WEBHOOK_URL` makes every alert also arrive as a
  bot message in a private Discord channel, with a normal phone notification.
- Web push and WhatsApp stay as they are.
