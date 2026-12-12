# CityPulse on Agentverse (hosted agent)

Two files here. Use **`agent_full.py`**.

| File | What it is |
|---|---|
| `agent_full.py` | **Full CityPulse inside Agentverse.** Photo reading (Gemini), place lookup, merging, priority, routing and the complaint all run in the hosted agent. Saves to the same Turso database as the web map, over HTTP. Works even when Render is asleep. |
| `agent.py` | Thin relay to Render's `/api/agent-chat` (needs `CITYPULSE_AGENT_KEY` on both sides). Backup option. |

The mailbox agent `@citypulse-blr` (Render, its seed and mailbox) is not touched by either.

## Setup for agent_full.py (about 10 minutes)

1. Agentverse → **Agents → Launch an Agent → Blank agent** (hosted). Name: `CityPulse Hosted`.
2. Open the code editor, replace everything in `agent.py` with the contents of `agent_full.py`, save.
3. Agent page → **Secrets**, add (copy the values from Render → citypulse → Environment):
   - `TURSO_DATABASE_URL`
   - `TURSO_AUTH_TOKEN`
   - `GEMINI_API_KEY`
   - `CITYPULSE_REPORTER_SALT` (same value as Render, so one person reporting through both agents merges)
   - optional: `MS_PROJECT_ID`, `MS_INGEST_KEY` (usage counter), `PUBLIC_BASE_URL` (defaults to the Render map)
4. **Start** the agent and check the logs for errors.
5. Copy the profile from the main agent: README, avatar, banner, keywords, 3 starter prompts,
   handle such as `@citypulse-blr-hosted`.
6. Test on ASI:One with the new handle: a text report, a photo report, `status near Indiranagar`,
   `CP-1001`. Each should answer within 20 s, and new reports should appear on the web map within
   about 15 s (Render re-syncs from Turso every 15 s).

## Differences from the mailbox agent

- No map picture inside the reply (Agentverse has no image library); the live map link is there.
- No ward boundaries file: the card shows the OpenStreetMap locality as the ward.
- Place lookup and photo reading run one after the other (no threads in hosted code), so a photo
  report takes a few seconds longer.
- Unverified guess: how hosted code reads secrets. The code tries a global named like the secret,
  then the environment. If replies say "isn't configured", check the Secrets tab and the logs.
