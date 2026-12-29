# How Camera Buddy got here

Camera Buddy started as "a cool project for a Raspberry Pi 4B and the AI Camera" and became a desk robot that locks the PC when you leave and recognizes you when you come back. This is the story so far, with links to the work. Dates are 2026. Pull request numbers link to this repository.

## October: the desk presence system

**The idea (October 19).** The AI Camera runs a body pose model on its own chip, so the Pi only gets body points, never pictures it has to store. The Pi plugs into the PC's USB-C port and acts as an ordinary keyboard: when you walk away, it presses Windows + L. Two rules were set at the start and still hold: **the camera Pi has no network link to the PC**, and **nothing locks for real until a practice period shows it's right**.

- [#1](https://github.com/The-Osprey1/Camera-Buddy/pull/1) built auto-lock: pose tracking, the safeguards against locking by mistake, practice mode, and a small PC helper (pause hotkey, lock status, warnings).
- [#2](https://github.com/The-Osprey1/Camera-Buddy/pull/2) fixed setup on the real Pi and added `desk-check`, a guided check that tells you when to sit, stand and walk away, and updates itself from GitHub.
- [#3](https://github.com/The-Osprey1/Camera-Buddy/pull/3) added face unlock, practice first, with the Windows PIN held only in the Pi's memory.
- [#4](https://github.com/The-Osprey1/Camera-Buddy/pull/4) added the small OLED status screen under the camera.

**First practice week (October 20 to 28).** `desk-check` passed all eight checks, and the PC helper ran at every login. Of the 12 "would have locked now" moments logged on the first two days, 10 were right and 2 happened while the keyboard was in use, so practice mode stayed on. Powering the Pi from the PC once cut out the PC's mouse and keyboard; a better cable fixed it, and a USB-C power and data splitter became the long-term plan.

**The Pi goes quiet (late October to November).** After a PC shutdown cut the Pi's power, the PC stopped seeing it. [#6](https://github.com/The-Osprey1/Camera-Buddy/pull/6) made the USB setup survive power cuts and added a plain [troubleshooting guide](pi-not-showing-up.md). [#5](https://github.com/The-Osprey1/Camera-Buddy/pull/5) stopped the Windows tests from stopping the real helper.

**First mounts.** A monitor-top clip and a desk stand were sketched in OpenSCAD, before Buddy got a body of its own.

## December 19 to 21: Buddy gets a body

**Version 1 body.** Designed in Fusion with another AI tool: a printed base that holds the Pi flat and an upright, one-piece head with the camera above the screen, tilting by hand on M4 screws. Several layouts were tried first; two of the early concepts:

| "Arc" retrofit | "Cove" enclosed |
|---|---|
| ![Arc concept](images/history/v1-concept-arc.png) | ![Cove concept](images/history/v1-concept-cove.png) |

An independent engineering review ([v1 head review](reviews/v1-head-review.md)) rated the upright head "ready after minor revisions": it prints without supports and the fasteners were right, but the screen's hole spacing needed measuring and the hinge relied on screw tension alone. Files: [`hardware/v1`](../hardware/v1/README.md) (added in [#32](https://github.com/The-Osprey1/Camera-Buddy/pull/32)).

**Version 2 body.** Seven printed parts with separate arms, a tilt of 0 to 40 degrees, and every screw into a metal nut. The nut test plate was printed and passed. Reviewed as "ready after minor revisions" ([v2 review](reviews/v2-review.md)). Files: [`hardware/v2`](../hardware/v2/README.md).

**Buddy comes alive (December 21).** The Pi was back, mounted in a printed body with the camera and screen upside down (so [#9](https://github.com/The-Osprey1/Camera-Buddy/pull/9) and [#10](https://github.com/The-Osprey1/Camera-Buddy/pull/10) turn both pictures over by default). A burst of features followed:

- [#7](https://github.com/The-Osprey1/Camera-Buddy/pull/7): never lock while you're typing, dim the screen before locking, and a lock scorecard that says when practice is good enough to go live.
- [#8](https://github.com/The-Osprey1/Camera-Buddy/pull/8), [#16](https://github.com/The-Osprey1/Camera-Buddy/pull/16): animated eyes on the OLED, with moods, blinks and glances.
- [#11](https://github.com/The-Osprey1/Camera-Buddy/pull/11), [#15](https://github.com/The-Osprey1/Camera-Buddy/pull/15): arm gestures (wave, pause, play/pause, lock) and robot chirps. On the desk the camera looks up and rarely sees wrists, so a wave is also read from movement beside your head.
- [#17](https://github.com/The-Osprey1/Camera-Buddy/pull/17), [#23](https://github.com/The-Osprey1/Camera-Buddy/pull/23): hand tracking on the Pi's own processor (MediaPipe). The newest MediaPipe crashes on a Pi 4, so it runs version 0.10.18 on its own Python 3.12.
- [#12](https://github.com/The-Osprey1/Camera-Buddy/pull/12) to [#14](https://github.com/The-Osprey1/Camera-Buddy/pull/14), [#18](https://github.com/The-Osprey1/Camera-Buddy/pull/18) to [#20](https://github.com/The-Osprey1/Camera-Buddy/pull/20): reliability, diagnostics, cleanup and the [V1 software release runbook](v1-release.md).

The goal of a **V1 software release** was set: the camera's chip does body pose, the Pi's processor does hands and faces. Speech and a language model were set aside to keep Buddy offline.

## December 21 to 23: stronger software

Work ran in parallel with Claude, OpenAI Codex and Google Gemini, then was combined and tested on Buddy:

- [#24](https://github.com/The-Osprey1/Camera-Buddy/pull/24): desk habits: desk time, breaks and posture, with daily summaries (numbers only, never pictures).
- [#30](https://github.com/The-Osprey1/Camera-Buddy/pull/30), [#31](https://github.com/The-Osprey1/Camera-Buddy/pull/31): an offline desk object finder (a phone held up during face unlock, a drink reminder) and better face recognition and fake-face checks.
- Smoother 30-pictures-a-second face with a mouth, and reactions to looks, winks and smiles (first as #34 and #35).
- `desk-ready`, the check for the day the splitter arrives, and a full rehearsal of locking and unlocking with a pretend PC (first as #41).
- [#25](https://github.com/The-Osprey1/Camera-Buddy/pull/25) to [#28](https://github.com/The-Osprey1/Camera-Buddy/pull/28): hardened background services, a health check, and a [Pi operations guide](pi-linux-ops.md). [#21](https://github.com/The-Osprey1/Camera-Buddy/pull/21): [splitter research](usb-c-power-data-splitter.md).
- [#42](https://github.com/The-Osprey1/Camera-Buddy/pull/42) brought everything Buddy runs into `main` as one V1 release candidate.
- [#44](https://github.com/The-Osprey1/Camera-Buddy/pull/44), [#49](https://github.com/The-Osprey1/Camera-Buddy/pull/49): rock, paper, scissors with hand signs.
- [#36](https://github.com/The-Osprey1/Camera-Buddy/pull/36) to [#39](https://github.com/The-Osprey1/Camera-Buddy/pull/39), [#45](https://github.com/The-Osprey1/Camera-Buddy/pull/45) to [#48](https://github.com/The-Osprey1/Camera-Buddy/pull/48), [#50](https://github.com/The-Osprey1/Camera-Buddy/pull/50): warmer sounds, eye-health and drowsiness alerts with an optional blink check for face unlock, a meeting guard and focus timer, native media keys, finger-count "air macros", a sharper camera stream for face unlock with screen brightness from room light, a Bluetooth phone-nearby check, printable desk cards, and an auto-framing USB webcam mode. Every new action starts in practice mode or off.
- [#51](https://github.com/The-Osprey1/Camera-Buddy/pull/51) to [#53](https://github.com/The-Osprey1/Camera-Buddy/pull/53): polish.
- [#54](https://github.com/The-Osprey1/Camera-Buddy/pull/54): time in the dark no longer lengthens a desk stretch for the break reminder.

By December 23, `main` passed about 1,100 tests.

## December 21 to 23: version 3 body

The ask: a version with a splitter, microphone and speaker, motors, a touch sensor and a light ring, built from parts you can buy and assemble easily.

1. **Concept.** A weighted round foot, a lazy susan bearing, a turning body with the Pi inside, two arms, a tilting head and a translucent halo cap.
2. **Fusion model.** A fully parametric Fusion model with the official Raspberry Pi and camera models, M2 and M3 screws only, and working pan and tilt joints. An independent review of it (by another AI tool) asked for fit samples before any full print: a longer left pivot screw, a printable foot, a separate bearing plate, better tool access and a proven power supply.
3. **Web model.** The fixes went into a 3D Builds model, which then became the reference. Machine screws into nuts everywhere, a two-part foot, the tilt servo on its own holder.
4. **One final parts list.** After several changing lists, one set of plug-in modules was chosen against Buddy's goals ([parts list](../hardware/v3/parts-list.md)): a PCA9685 servo board, a NeoDriver and Grove light ring, a USB sound card and enclosed speaker, a touch sensor and a radar presence sensor, all on one plug-in bus. The body grew about 15 mm taller to fit them.
5. **Servo check.** An independent calculation found the MG90S servos strong enough under four conditions ([servo check](reviews/v3-servo-check.md)), and the model and software were changed to meet them.
6. **Looks and fit.** The camera moved forward until only its lens shows, the front became symmetrical, the arms and openings were restyled, and the bought parts were checked against the makers' drawings and downloaded models.
7. **Final check.** No collisions over the whole pan and tilt range, all 12 printed parts support-free, all 40 build steps clear.
8. **Taller light cap.** The cap grew from 5 mm to 11 mm so the LEDs blend into one glow instead of 20 dots; the touch pad moved up with it, and Buddy is now about 177 mm tall.
9. **First-build parts.** The inside was moved around so the real USB adapter fits. For a first build with parts that ship free, the NeoDriver and Qwiic SHIM were left out, the speaker became CQRobot's, the touch pad a TTP223 board, and the light ring a 16-light, 48 mm ring wired straight from Pi pin 19. The bearing became an HSTECH 3 inch bearing, and every screw, nut and washer was drawn into the build steps. On December 26 the deck's splitter bay was redrawn for the GODIYMODULES splitter.
10. **Parts arrived (December 27).** Sizes from photos of the real parts went into the model: the bearing's holes are 58.5 mm apart, the sound card turned round, the radar's pins sit on its long edge, the ring carrier's cup grew, and the body's microphone holes moved to its front corners. The servo board turned round and moved back, and the screen got its own two-wire bus straight from the Pi ([#64](https://github.com/The-Osprey1/Camera-Buddy/pull/64)). The foot top and ring carrier can print. The body waits for the USB pieces and power socket to be checked, and the deck also waits for the splitter.
11. **Frame and cover (December 28 and 29).** After a fit test print the visor was redrawn to screw on from the front with no keeper, and every part was refined for printing. Then the deck and body were replaced from the ground up by a C-shaped frame that carries every board, the pan servo and the arms, and a cover that slides on from the front. The Pi now stands upright on the frame's back wall, all three cables leave the back in one row, and the fasteners dropped from 108 to 92. Later rounds stiffened the frame, bevelled the back corners, added an optional 180 mm base plate (in the model, the push needed to tip Buddy roughly doubles), and polished where the surfaces meet. A whole-robot check found that the foot top's nuts were on the wrong side, so it could lift off its tray; a corrected foot top replaces it ([version 3 overview](../hardware/v3/README.md)).

[#43](https://github.com/The-Osprey1/Camera-Buddy/pull/43) and [#52](https://github.com/The-Osprey1/Camera-Buddy/pull/52) added software for the version 3 parts, off by default; [#55](https://github.com/The-Osprey1/Camera-Buddy/pull/55) moved it to the final parts list. Files: [`hardware/v3`](../hardware/v3/README.md).

## Where things stand (December 29)

- **Locking and face unlock are in practice mode.** Buddy writes down what it would do and presses no keys. Real locking waits for the USB-C power and data splitter, so the PC can receive the Pi's keys without powering it, and then for the scorecard to show fewer than 5% wrong and 5% missed locks.
- **Face unlock** recognizes the enrolled face in practice, but its fake-photo check still turns the real user away too often. Tuning it needs more time at the desk.
- **Version 3:** all the parts arrived on December 27 and printing has started: the foot tray, ring carrier, visor and tilt servo holder are printed. The head, arms, cap, cover and base plate can print now, and the foot top must be reprinted from the corrected file. The frame waits until the splitter and the servo power socket are measured. Nothing has been assembled yet.
