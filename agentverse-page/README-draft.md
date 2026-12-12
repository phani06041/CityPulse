# CityPulse: report Bengaluru civic issues in seconds

Send CityPulse a photo and one line, like "Pothole near Marathahalli bridge, two-wheelers swerving".
It reads the photo, finds the place and ward, checks whether others already reported the same issue,
scores the priority, picks the right department and gives you a ready-to-file complaint and a live map link.

## What you can ask
- **Report an issue:** a photo plus one line naming the place. Potholes, garbage, streetlights, water logging, broken footpaths, fallen trees, open drains.
- **`status near <area>`:** the top open issues within 2 km, e.g. `status near Indiranagar`.
- **`CP-1001`:** look up one incident and how many people reported it.
- **`help`:** how to use CityPulse.

## What you get back
Category and severity, place and ward, "you're report #N" when it merges with earlier reports,
a priority score with its reasons, the department to send it to, complaint text you can paste
into the city's grievance portal, and a link to the public map: https://citypulse-hk4q.onrender.com

## Good to know
- Covers Bengaluru (Greater Bengaluru Authority area) only.
- CityPulse prepares complaints. It does not file them and is not an official government service.
- Reporter ids are stored only as salted hashes.

Keywords: Bengaluru, Bangalore, civic issues, pothole, garbage, streetlight, complaint, ward, GBA, city map
