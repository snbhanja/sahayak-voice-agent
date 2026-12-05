# 90 second demo video script

Goal: 1-2 minutes showing the exact Track 1 demonstration items. Record with any screen
recorder (OBS, QuickTime) plus your phone as "plant noise" speaker if you want real
factory ambience (play any factory ambience video on the phone, phone facing your mic).

Before recording:
- Open the voice UI on the left, dashboard on the right (split screen if possible)
- Press "Plant noise: on" in the UI (or the phone ambience)
- Press Start mic, wait for green dot and "live session ready"

## The 8 shots

1. (5s) Say, looking at camera: "This is Sahayak, our plant floor voice agent. Line 3
   has stopped. Let me fix it hands-free." Screen: voice UI visible.

2. (10s) Say in Hinglish: "Line 3 pe E-217 error aa gaya hai, kya karna hai?"
   Agent searches knowledge, then answers citing SOP-217 section 4.2. Point at the
   green citation chips: "It answers in my language and tells me which SOP it used."

3. (8s) Let the agent start answering another question ("Aur belt change mein kitna time
   lagta hai?") and INTERRUPT mid-sentence: "Nahi nahi, spare stock poochho pehle."
   Agent stops instantly. Say: "It stops the moment I speak, no push-to-talk."

4. (10s) Ask: "T280 belt ka stock kahan hai?" Agent calls check_inventory, action card
   shows "BELT-T280 qty 3 at Store B, Rack 2". Say: "Real inventory lookup, not a guess."

5. (12s) Say: "Fault log kar do aur work order bana do." Agent does a spoken read-back:
   "Line 3, E-217, belt tension, confirm karein?" You say: "Haan, banao." Work order
   card appears. Show dashboard: "The fault is logged and a work order is created in
   the CMMS, live."

6. (8s) Play the Tamil TTS line into the mic from your phone or laptop speaker
   (generate with any AI voice tool, sample text below). Agent replies in Tamil,
   citing the Tamil SOP. Say: "Tamil works the same way."

7. (8s) Say: "Rakesh ka fix bhi note kar do: alignment check karo tension ke saath."
   Agent offers to save, you confirm "haan". Dashboard shows KB entry. Say: "Every fix
   spoken on the floor feeds back into the knowledge base."

8. (10s) Show dashboard cards: median latency, barge-ins handled, MTTR. Say:
   "Under a second to first word, every interruption handled, MTTR tracked per work
   order. That is Sahayak: ask in your language, act hands-free, measure everything."
   End card: repo link + live link.

## Tamil TTS line to generate (any AI voice tool, natural voice, slight speed up)

- "லைன் 5 ல் E-118 பிழை வந்துள்ளது, என்ன செய்ய வேண்டும்?"
  (meaning: E-118 error has come on Line 5, what should I do?)
- Expected answer cites the Tamil SOP-118 summary: clean the sensor first, spare
  SENSOR-PT12 in Store C Rack 1.

## Backup lines if the agent misses

- "Line 3 ka E-217 error, full procedure batao"
- "Safety pe kya dhyan rakhna hai isme?"
- "MOTOR-5HP stock mein hai?" (zero stock case, shows escalation)

## Recording tips

- Record at 720p or above, browser window only, no need for your face
- Keep the HUD visible top right: latency number should show under 2000 ms
- One take per shot is fine, edit cuts between the 8 shots
- ffmpeg to trim and stitch: ffmpeg -i in.mp4 -ss 00:00:05 -to 00:01:35 -c copy out.mp4
