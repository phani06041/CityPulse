# CityPulse

Bengaluru's civic issue agent on ASI:One (Fetch.ai). Send a one-line report such as "Pothole near Marathahalli bridge" and get back a classified, located, de-duplicated incident with the right BBMP department and a ready-to-file complaint.

Citizen-side tool. Not an official BBMP service.

Built for Merry Shipmas 2026, starting from [nerdconf/shipmas-starter](https://github.com/nerdconf/shipmas-starter) `fetch-agent/`.

## Run

```bash
cd fetch-agent
cp .env.example .env   # set AGENT_SEED, NEBIUS_API_KEY, NEBIUS_MODEL_ID
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 agent.py
```
