# Chiptachi promo — spec

GOAL:    a viewer who can't get a train ticket opens @railwayuzz_bot; they leave knowing every thing the bot does.
OUTPUT:  HyperFrames, 1080 x 1920, 30 fps. Two renders from one project: `newYear=true` (gift ending) and `newYear=false` (evergreen).
TIME:    58.5 s x 30 = 1755 frames. Narrated: the voice (uz-UZ-SardorNeural, normal rate) is the clock; no music bed yet (no source, slot left for one).

LOOK:    the eticket palette the mini-app already ships ("eticket" theme):
         ground #f0f2f7 flat (no texture), app canvas #ffffff, cards #f0f2f7, ink #212529, muted #6c7689,
         primary turquoise #01c3a7 (buttons, toggles, one highlighted word per shot as #019c86 on light ground),
         navy on turquoise #1c1f33, action blue #187cee for times only, red #d9534f only for "Joy qolmagan".
         Display: Inter 900, 92 px, -2% tracking, line-height 1.02, max 3 lines of ~14 chars.
         Body/UI: Inter 400/600, the app's own sizes x2.1 (app 15 px -> 31.5 px).
         Medium: the real mini-app UI, rebuilt as HTML at 2.1x on a white rounded sheet (radius 52 px,
         shadow 0 30px 70px rgba(33,37,41,.14)). No phone bezel, no 3D tilt.
         Decoration below 1330 px only: a two-rail track with sleepers sliding left (navy 8% opacity).

OBJECTS: the app sheet (white, the app's own cards and controls); a Telegram message bubble (white,
         radius 28, bot name "Chiptachi" in #2aa3ef, timestamp); a finger tap (navy 0.18 disc 96 px with a
         ring that expands on press); the Chiptachi mark (ticket with turquoise dot, the brand's own SVG).

MOTION:  enter power3.out 0.5 s (15 f); move power2.inOut 0.45 s; exit power2.in 0.3 s; taps: press
         scale 0.94 over 4 f, release 6 f, ring 0->1.8 over 12 f. One hero move per shot, secondary starts 4-6 f later.

SHOTS:
  s01 0.0-5.0   train list, every car "Joy qolmagan"; list pulls to refresh twice, counter 12 -> 48. Text "Chipta topolmayapsizmi?" on frame 0.
  s02 5.0-9.8   turquoise sheet rises bottom->top (wipe), mark lands with impact, wordmark wipes; "Joyni siz uchun kuzatadi".
  s03 9.8-16.8  wizard: route -> date -> train -> car+berth -> Saqlash; progress 1/6 -> 6/6; finger taps; "1 daqiqada sozlang".
  s04 16.8-20.8 "Hozircha sotuvda yo'q" block from TrainPicker, train ticked; "Sotuv ochilishini ham kutadi".
  s05 20.8-26.0 Telegram alert drops in (real formatter copy), chime; badge "har 10 soniyada" pops.
  s06 26.0-31.0 Home alerts list 3/3, one toggle switched to Pauzada by a tap; "3 tagacha kuzatuv".
  s07 31.0-36.0 passengers ticked, "Joylar" picker -> "Yonma-yon"; "Oila bilan yonma-yon".
  s08 36.0-42.5 order: countdown, "To'lash" tap, then paid: ticket prints, chime; "Joyni o'zi band qiladi".
  s09 42.5-46.8 "Chiptalarim" with two boarding passes sliding in; "Hamma chiptalar bir joyda".
  s10 46.8-50.2 Telegram reminder "Ertaga safar" (real copy) + PDF; "Safarni eslatadi".
  s11 50.2-58.5 end card on turquoise: mark, wordmark, @railwayuzz_bot, "Botni ochish"; newYear adds "4-yanvargacha Premium bepul".

BANNED:  dark void ground; glow, neon, particles; purple/blue gradients; glass cards; everything fading
         and sliding up at once; text moving while read; corner labels/HUD; three cards in a row;
         the logo docked in a corner; invented UI (only screens and copy that exist in the app/bot).
QA:      frames 0.2, 3.5, 6.5, 13, 18.5, 23, 28.5, 34, 39, 41.5, 45, 48.5, 54, 58 — each reads as a finished
         poster: headline inside 168-1330 px, UI text >= 26 px, no overlap.
