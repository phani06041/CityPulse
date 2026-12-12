# CityPulse, hosted on Agentverse

A second CityPulse agent that lives in Agentverse's own code editor. It is a thin relay:
it acknowledges the message, passes the text and photo link to the CityPulse web service on
Render (`POST /api/agent-chat`), and sends back the same reply card. Same backend and database
as the mailbox agent `@citypulse-blr`, so reports from both agents merge.

The mailbox agent (`@citypulse-blr`, its seed and mailbox) is not touched by any of this.

## Setup (about 10 minutes)

1. **Make a shared key.** Any long random string, for example
   `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
2. **Render:** citypulse service → Environment → add `CITYPULSE_AGENT_KEY` = that key → Save
   (redeploys). Until it is set, `/api/agent-chat` answers 403.
3. **Agentverse:** Agents → Launch an Agent → Blank agent (hosted). Name it e.g. `CityPulse Hosted`.
4. Open the agent's code editor, replace `agent.py` with the contents of `agent.py` in this folder,
   and save.
5. Agent page → **Secrets** → add `CITYPULSE_AGENT_KEY` with the same key.
6. Start the agent. Copy the profile setup from the main agent: README, avatar, banner, keywords,
   3 starter prompts, and a handle like `@citypulse-blr-hosted`.
7. Test on ASI:One with the new handle: a text report, a photo report, `status near Indiranagar`,
   and `CP-1001`. Each should answer within 20 s.

## Notes

- If Render is asleep (free tier, no UptimeRobot ping), the call times out after 17 s and the
  agent replies "CityPulse is waking up, please send again in about 30 seconds".
- Unverified: how hosted code reads secrets. `agent.py` tries a global variable named like the
  secret first, then the environment. If you see "missing key" in replies, check the Secrets tab
  and the agent logs.
- Telemetry: the Render side pings Merry Shipmas usage with the real ASI:One sender, as the
  mailbox agent does.
