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
