# Demo video script (about 90 seconds)

A 1 to 2 minute video is one of the three links in the submission. Every line
below was rehearsed against the real model on 2026-12-05 and passed.

## Before you record

- Use **earbuds** on the phone, or a laptop with headphones. On a phone speaker
  Sahayak's own voice can reach the mic. The page shows a yellow warning when
  that happens.
- Close all other tabs of the app. Keep the screen on.
- Screen layout: voice page on the left, `/dashboard` on the right. Keep the
  top right numbers visible (answer time, median, interrupts).
- Press **Reset demo data** first (bottom of the voice page, or top right of
  the dashboard), so the recording starts with a clean dashboard.
- Press **Start mic** and wait for "Ready".
- Optional: press **Noise** to add plant noise. It shows the agent working in
  noise.
- Demo audio files are in `demo/` (see `demo/LINES.md`). Play the Tamil one
  from a laptop or a second phone into the mic.

## Shots

**1. Title (5 s)**
Text on screen: "Sahayak: a hands-free voice agent for the plant floor.
Team voiceForge."

**2. Ask in Hinglish (about 14 s)**
Say: "Line 3 pe E-217 error aa gaya hai, kya karna hai?"
Sahayak (about 1 s after you stop): "SOP-217 ke hisaab se, error code E-217 ka
matlab hai ki belt tension sahi nahi hai. Line apne aap ruk gayi hai taaki belt
kharab na ho. Kya aap tension reset karne ka procedure shuru karna chahte hain?"
A green Sources card under her answer shows SOP-217.

**3. Interrupt her (about 14 s)**
Say: "Haan, procedure batao." She starts the steps.
After 3 seconds, talk over her: "Ruko. Motor five HP ka stock kitna hai?"
She stops in about 1.5 s and answers: "MOTOR-5HP abhi out of stock hai. Main
senior engineer ko page kar rahi hoon." The interrupt counter goes up by one.

**4. Tamil (about 10 s)**
Play `demo/tamil-stock.wav` into the mic.
Sahayak answers in Tamil: "BELT-T280 ஸ்டாக்ல இருக்கு. இது ஸ்டோர் பி, ரேக் 2-ல
இருக்கு, மொத்தம் 3 பீஸ்கள் கையிருப்புல இருக்கு."

**5. Act, but only after your yes (about 18 s)**
Say: "Iske liye work order bana do."
Sahayak: "Main Line 3 par BELT-T280 ko replace karne ke liye ek naya work order
bana rahi hoon. Kya aap confirm karte hain?" (nothing is written yet). A card
under her line shows the details with Yes and No buttons.
Say: "Haan, confirm karo." (or tap **Yes, confirm** on the card.)
Sahayak: "Work order WO-4823 create kar diya gaya hai." A green card under her
line shows the work order, and the dashboard lists it.

**6. Result (8 s)**
Show the dashboard: answer time, interrupts handled, tokens, work orders.
Text on screen with the repo link and the live link.

Total: about 70 seconds. You can add the fault log (same pattern: "iska fault
log kar do", then "haan, confirm karo") to reach about 90 seconds.

## Backup lines if something goes wrong

- "Line 3 ka E-217 error, kya karna hai?"
- "Belt T 280 ka stock kitna hai?"
- "Motor five H P ka stock kitna hai?" (zero stock, shows the escalation)
- Type the question in the text box under the buttons if the mic fails.

## Recording tips

- Record the browser window at 720p or higher. Your face is not needed.
- One shot at a time is fine. Cut between shots.
- Trim and join with ffmpeg, for example:
  `ffmpeg -i in.mp4 -ss 00:00:02 -to 00:01:15 -c copy out.mp4`
- Upload as an unlisted video and paste the link in the form.
- If the answer time shown is above 2 s, check that the dashboard subtitle says
  region asia-south1.
