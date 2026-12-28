# Camera Buddy version 3: the turning, nodding body

Version 3 turns Buddy from a camera on a stand into a small desk robot. The body turns left and right on a bearing (pan), the head nods (tilt), a 16-light ring glows under a translucent cap, a touch pad on top reacts to a pat, a speaker and two microphones give it sound, and a radar sensor can tell you're still sitting when the camera can't see you. Every module plugs in: there's no soldering.

![Version 3, front three-quarter view](images/front-three-quarter.png)

> **Status: parts arrived, not built yet.** All the version 3 parts arrived on December 27, and some sizes in the model now come from photos of them. Printing has started, but nothing has been assembled, and the software (added in pull request 55) hasn't run on the real parts. The checks below were all done in the model. Expect to adjust a few sizes once the real parts arrive. Have someone qualified check the design before you build or use it.

## At a glance

| | |
|---|---|
| Size | About 177 mm tall at rest (top of the light cap), on a 128 mm round foot |
| Movement | Pan ±90 degrees (MG90S servo under the deck), tilt −10 to +35 degrees (MG90S in the head) |
| Printed parts | 12, all support-free: about 190 g of PLA and 120 g of PETG |
| Fasteners | Button-head M2, M2.5 and M3 machine screws into metal nuts; no self-tapping screws, no heat-set inserts |
| Parts cost | About $107 for the essential parts, $137 with the light ring, NeoDriver and radar ([parts list](parts-list.md)) |
| Power | The Pi gets its own 5.1 V 3 A supply through a GODIYMODULES USB-C power and data splitter (the PC gets data only); the servos and lights get a separate 5 V 3 A adapter |

![Version 3, back view](images/back.png)

## Files

| Path | What it is |
|---|---|
| [`BUILD.md`](BUILD.md) | Step-by-step build guide: extra supplies, tools, what to do before you start, and 42 assembly steps |
| [`parts-list.md`](parts-list.md) | The final parts list: what each module does, why it was picked, prices and where to buy |
| [`fit-tests/`](fit-tests/README.md) | Six small test prints (about 2 hours) that check every fit a big print depends on. Print these first |
| `stl/` | One STL per printed part, already laid in its print orientation |
| `3mf/` | The same parts as three print plates (two PLA, one PETG), with each part's walls and infill set |
| `step/camera-buddy-v3-assembly.step` | The whole assembly at the home pose. The bought parts in it are simplified stand-ins sized from the makers' drawings, not the makers' own models |
| [`model-source/`](model-source/README.md) | The editable model the files above were exported from |
| `images/` | Renders, and before-and-after pictures from the design work |

## Printed parts

> **What can print now, and what waits.** The foot top (`foot.stl`) and the light ring carrier (`ring_carrier.stl`) can print now. Their sizes come from the arrived parts: the bearing's holes are 58.5 mm apart, measured from a photo, and its 4.8 mm holes take M3 screws at anything from 57.5 to 59.5 mm. The speaker's and servo board's holes now match photos of the real parts. **Hold `body.stl`** until the USB pieces and the servo power socket are checked, and **hold `deck.stl`** (both on plate 3) until those and the splitter are checked. Try the bearing on the printed foot top before printing the deck. The bearing's 8 M3 x 6 screws must be button heads, because taller cap heads hit each other as Buddy turns; cap heads fit everywhere else. Don't print a foot, deck or body from an earlier version of these files (model version 1798323485-1317 or before), or a body from before 1798430973-2b0a.

| File | Part | Material | Walls / infill | Lies on the bed |
|---|---|---|---|---|
| `foot_tray.stl` | Foot tray (holds 33 steel washers as weight) | PLA | 3 / 20% | Bottom face down |
| `foot.stl` | Foot top (bearing seat, pan horn pedestal) | PLA | 3 / 20% | Flat underside down |
| `deck.stl` | Deck (turns on the bearing; carries the Pi, splitter and pan servo) | PETG | 3 / 25% | Underside down, posts up |
| `body.stl` | Body shell (speaker grille, vents, port windows) | PETG | 3 / 15% | Upside down, roof on the bed |
| `arm_left.stl`, `arm_right.stl` | Arms that hold the head | PLA | 4 / 40% | Lying flat, inner face down |
| `head.stl` | Head | PLA | 3 / 15% | Upright, chin down |
| `tilt_saddle.stl` | Tilt servo holder | PLA | 4 / 40% | Plate's outer face down |
| `visor.stl` | Visor that holds the camera and screen (dark PLA) | PLA | 3 / 100% | Front face down |
| `keeper.stl` | Camera keeper (dark PLA) | PLA | 3 / 100% | Flat |
| `ring_carrier.stl` | Light ring carrier (holds the 48 mm ring and its wire connectors) | PLA | 3 / 30% | Top face down |
| `halo.stl` | Halo cap, 11 mm tall (translucent PLA or PETG) | PLA | 2 / 15% | Top face down |

All at 0.2 mm layers with a 0.4 mm nozzle, no supports.

## How it's wired

- **Servo board:** two-wire bus 1, with four female-to-female jumpers from the Pi's pins 1 (3.3 V), 3 (data), 5 (clock) and 6 (ground) to the board's side pins (address 0x40: pan on channel 0, tilt on channel 1). The board sits turned round, 6 mm further back than before.
- **Screen:** its own two-wire bus 6, wired straight to the Pi: 3.3 V on pin 17, data on pin 15, clock on pin 16 and ground on pin 20 (address 0x3C, `i2c_bus = 6` under `[display]`).
- **Touch pad:** a TTP223 touch board, signal on GPIO17 (pin 11), power from GPIO4 (pin 7, switched on at boot), ground on pin 9. **Radar presence output:** GPIO27 (pin 13).
- **Sound:** a Waveshare USB sound card (two microphones and an amplifier) in the Pi's lower USB 2 port, driving a CQRobot enclosed speaker (70 x 31 x 16 mm). The card sits with its label to the back, because its speaker socket opens through the label side. The speaker uses the socket's VOLP and VOLN pins; tape off VORP and VORN separately and never join them.
- **Light ring:** a 16-light WS2812B ring, 48 mm across, with its signal straight from Pi pin 19 (GPIO10). Its 5 V and ground come from servo board channel 15, never from the Pi. Three lever connectors inside the head join its wires, so nothing is soldered. The head's back wall stays free for a signal converter in case the lights flicker.
- **Left out:** the NeoDriver and the Qwiic SHIM. Two glued M2 nuts in the deck stay for a light driver later.
- **Power:** the servo board takes the separate 5 V 3 A adapter through a barrel socket on the deck (with 22 AWG wire, not thin jumpers). The camera ribbon is the 200 mm one that comes with the camera, with one 90 degree twist through the neck.
- No wire crosses the turntable: the pan servo hangs from the deck and pushes against its horn, which sits in a pocket in the foot.

The full pin list and cable lengths are in the [build guide](BUILD.md) and [parts list](parts-list.md).

## What was checked, in the model

| Check | Result |
|---|---|
| Collisions over the whole pan and tilt range | None. Smallest moving gaps: head to tilt horn 0.9 mm, head to body 1.37 mm, head to arms 1.5 mm |
| Every build step | All 42 steps fit with no collisions, with every screw, nut and washer drawn |
| Printing | All 12 printed parts support-free; thin walls and floating features fixed |
| Servo strength and power | MG90S servos strong enough, with conditions: smooth moves (at least 0.75 s per 90 degrees), the left pivot nut snug not tight, slack cables, 22 AWG power wires. The servo supply's worst case is 2.6 A against 3 A ([servo check](../../docs/reviews/v3-servo-check.md)) |
| Tipping | A 2.5 N nudge at the top of the head doesn't tip it (about 3 N by calculation) |
| Camera view | The camera's lens sits flush with the face, so the visor doesn't block the picture |
| Bought parts' sizes | Checked against makers' published drawings and downloaded models where available. The servo board, NeoDriver, Qwiic SHIM, servo and camera were corrected to match |

These are model checks and estimates, not tests of a real build.

## Measure these when the parts arrive

Before printing the big parts, measure with calipers and compare with the model:

- The speaker's ear hole spacing (the model uses 63 mm; one drawing says 64)
- The servo shaft height, horn arm length (10.5 mm) and tab hole spacing (27.6 to 29.7 mm; the holes are slotted to take either)
- Try the real bearing on the printed foot top before printing the deck
- The speaker's size and mounting holes (the model uses CQRobot's 70 x 31 x 16 mm speaker)
- The splitter board (25 x 30 mm, its USB and PWR sockets together on one long side), the USB extension's end lengths, and the screen glass position
- With a multimeter, that the splitter keeps the PC's 5 V apart from the power supply's: the GODIYMODULES listing doesn't say (see the [splitter notes](../../docs/usb-c-power-data-splitter.md))

The [fit tests](fit-tests/README.md) check most of these in about 2 hours of printing.

## Known limits

- Leave about 1 cm of slack in the neck cables for full tilt.
- The upper speaker nuts sit about 1 mm under the sound card and radar: hold them by their side flats.
- The light cap is 11 mm tall, so the lights glow through it rather than showing as sharp dots. Print it in translucent natural PLA or PETG. Fit the cap only after the lights pass `desk-body ring`.
- The ring's signal comes straight from the Pi's 3.3 V pin into a 5 V ring. Most rings accept it; if the lights flicker, add a signal converter on the head's back wall.
- The servo board's hole spacing comes from Adafruit's 815 board. Copies can differ.

## Software

The software for these parts is in `main` (added in pull requests [#43](https://github.com/The-Osprey1/Camera-Buddy/pull/43), [#52](https://github.com/The-Osprey1/Camera-Buddy/pull/52) and [#55](https://github.com/The-Osprey1/Camera-Buddy/pull/55)). It drives the motors on the PCA9685 servo board, the light ring, adds the radar, and makes every servo move ease in and out. Every part stays **off** by default until you build it and turn it on; see the [software guide](../../docs/software-guide.md#version-3-body-motors-light-ring-touch-pad-speaker-and-radar). Driving this 16-light ring straight from pin 19, and the `desk-body ring` test, come in pull request [#58](https://github.com/The-Osprey1/Camera-Buddy/pull/58), which isn't merged yet.

## How the design got here

Version 3 went through several rounds in a few days (see the [project history](../../docs/history.md)):

- It started as a concept with a weighted round foot, a lazy susan bearing, a turning body, and a tilting head under a halo.
- A parametric Fusion model with the official Raspberry Pi and camera models was built and independently reviewed. The review asked for fit samples before any full print. The fixes went into this web model, which then moved ahead of Fusion. **The Fusion model is older and not the reference.**
- The parts were narrowed to one final set of plug-in modules, and the body grew about 15 mm taller to fit them.
- The camera was moved forward until only its lens shows through the face, the front was made symmetrical, and the arms and openings were restyled to match the body's rounded design.
- The light cap grew from 5 mm to 11 mm tall so the ring's 20 LEDs blend into one glow. The same two M2 x 16 screws hold it: their heads now sit down pockets in the cap's top. The touch pad on top moved up 6 mm with it.
- The servo board moved 10 mm left and now takes three screws, and the sound card moved 3 mm left, so the real right-angle USB adapter and extension fit. The cap's screw pockets got small bridge steps so they print cleanly upside down.
- For a first build with parts that ship free, the NeoDriver and Qwiic SHIM were left out, the servo board wires straight to the Pi's pins, the speaker became CQRobot's 70 x 31 x 16 mm one, and the touch pad a TTP223 board. The light ring became a 16-light, 48 mm WS2812B ring wired straight from Pi pin 19, with a new carrier.
- The deck's splitter bay was redrawn for the GODIYMODULES USB-C splitter in place of the Geekworm one.
- Once the parts arrived, sizes from photos went into the model: the bearing's holes 58.5 mm apart (with 8 new M3 flat washers under its screws), the sound card turned label side to the back, the radar's pins on its long edge, and a wider cup for the light ring. The body's microphone holes then moved to its two front corners, beside the opening in the sound card's end.
- The servo board turned round and moved 6 mm back to fit its real sideways pins, the body's back window grew slightly, the screen moved to its own two-wire bus straight from the Pi, and the touch board's power moved to pin 7.
- The bearing became an HSTECH 3 inch bearing, the lever connectors DIANN SPL-2, and every screw, nut and washer was drawn in the model and given its own build step.

![Front, before and after making it symmetrical](images/front-symmetry-before-after.png)
![Arms and openings, before and after](images/arms-and-openings-before-after.png)
