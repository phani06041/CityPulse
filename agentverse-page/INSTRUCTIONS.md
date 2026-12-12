# Finish the CityPulse Agentverse page

Agent: agent1qf6q8heux8v8zhehdnus9wjl2zvhdud2gw45l002xhjr8t5uyc2gv5m04c4 (handle @citypulse-blr), on Phani's Agentverse account.
Ask Phani before replacing anything that is already filled in. Never change the agent seed or mailbox settings.

## Files in this folder
- citypulse-avatar.png: 512x512 profile picture
- citypulse-banner.png: 1500x500 banner (crop or skip if Agentverse has no banner slot)
- README-draft.md: README / listing text, with keywords at the end
- test-questions.csv: 8 test prompts with the reply each should get (columns: question, expected_response)

## Steps
1. agentverse.ai > Agents > CityPulse. Upload citypulse-avatar.png as the avatar, and the banner if there's a slot.
2. Check the profile checklist: name, short description, handle @citypulse-blr, avatar, README, keywords, geolocation.
   Geolocation for Bengaluru: latitude 12.9716, longitude 77.5946, radius about 30 km.
   For a mailbox (external) agent this may need `geolocation` metadata in code plus a restart: ask Phani before changing code.
3. Paste README-draft.md into the README if it is empty, otherwise show Phani the difference first.
4. Testing page > Questions: upload test-questions.csv (or add the 8 questions by hand if the CSV format is rejected). Run them.
5. Runs tab: note any "Needs attention" items and their reasons. "Technical error" means re-run (Render free may be waking up).
6. Testing > Automations: create a daily run of these questions, then approve it.

---

# Part 2: CityPulse Hosted (the Agentverse-hosted agent)

Agent: agent1qthq4682l33z7uuachj4v7ky7s9x7p0xdasd6q3g45yg6z4y27zpsg262lu, name "CityPulse Hosted", now @city-pulse-936.
Do NOT change or delete @citypulse-blr (agent1qf6q8heux8…m04c4). Don't touch the hosted agent's Secrets or code unless Phani asks.

## Profile
1. Avatar: citypulse-avatar.png. Banner: citypulse-banner.png (if there's a slot).
2. Handle: change @city-pulse-936 to a nicer one (max 20 chars). Try in order:
   `citypulse-bengaluru`, `citypulse-hosted`, `citypulse-av`, `citypulse-blr-av`.
   After changing it, check https://asi1.ai/ai/<new-handle> opens (it can 404 for a few minutes; the address link always works).
3. Description (short): "Report Bengaluru potholes, garbage and broken streetlights with a photo and one line. Get the ward, department, priority and a ready-to-file complaint."
4. README: paste README-draft.md.
5. Keywords (same 10 as the main agent): bengaluru, bangalore, pothole, garbage, streetlight, civic complaint, report pothole, bbmp complaint, ward, road repair.
6. Geolocation: 12.9716, 77.5946, radius 30 km (hosted agents: dashboard Geolocation tab).
7. Starter prompts (3):
   - Pothole near Marathahalli bridge, two-wheelers swerving
   - status near Indiranagar
   - CP-1001

## Test on ASI:One (each reply should arrive in under 20 s)
- A photo of a pothole or garbage + "Big hole on Outer Ring Road near Bellandur flyover, see photo". Footer should say classifier: gemini-flash.
- `status near Indiranagar`
- `CP-1001`
If a reply times out, open https://citypulse-hk4q.onrender.com/api/health first (Render free may be asleep), then resend.

## Testing page
1. Questions: import test-questions.csv (8 questions).
2. Run Test. If it says "Failed to reach the automation", it's Agentverse's side: wait and retry.
3. Automations: create a daily run of the 8 questions and approve it.
4. Note any "Needs attention" reasons for Phani.
