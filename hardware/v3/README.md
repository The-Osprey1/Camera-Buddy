# Camera Buddy version 3: the turning, nodding body

Version 3 turns Buddy from a camera on a stand into a small desk robot. The body turns left and right on a bearing (pan), the head nods (tilt), a 16-light ring glows under a translucent cap, a touch pad on top reacts to a pat, a speaker and two microphones give it sound, and a radar sensor can tell you're still sitting when the camera can't see you. Every module plugs in: there's no soldering.

![Version 3, front three-quarter view](images/front-three-quarter.png)

> **Status: parts arrived, printing started, not built yet.** All the version 3 parts arrived on December 27. On December 28 the body was redesigned from the ground up as a **frame and a slide-on cover** (see below). The foot tray, the light ring carrier, the visor and the tilt servo holder are printed. The head, arms, cap, cover and wide base plate can print now. **The frame waits** until the splitter and the servo power socket are measured, and the **foot top must be reprinted** from the corrected file. Nothing has been assembled, and the software (added in pull request 55) hasn't run on the real parts. Every check below was done in the model. Have someone qualified check the design before you build or use it.

## At a glance

| | |
|---|---|
| Size | About 193 mm tall at rest (top of the light cap). The body is 116 x 74 x 78 mm, on a 128 mm round foot, with an optional 180 mm base plate |
| Movement | Pan ±90 degrees (MG90S servo in the frame's floor), tilt −10 to +35 degrees (MG90S in the head) |
| Printed parts | 12, all support-free: frame and cover in PETG, the rest in PLA (cap in translucent PLA) |
| Fasteners | 92 button-head M2, M2.5 and M3 machine screws, nuts and washers; no self-tapping screws, no heat-set inserts, no glue |
| Parts cost | About $107 for the essential parts, $137 with the light ring and radar ([parts list](parts-list.md)) |
| Power | The Pi gets its own 5.1 V 3 A supply through a GODIYMODULES USB-C power and data splitter (the PC gets data only); the servos and lights get a separate 5 V 3 A adapter |

![Version 3, back view](images/back.png)

## The frame and the cover

The body used to be a deck that turned on the bearing with a shell screwed over it. It is now two parts:

- **The frame** (`frame.stl`, PETG) is shaped like a C seen from the side: a floor, a back wall and a roof. It carries every board, the pan servo and both arms, so the whole robot can be wired and tested with the cover off. It prints lying on its back wall with no supports. Four ribs inside the back wall stiffen the roof.
- **The cover** (`cover.stl`, PETG) is a U that slides on from the front and is held by two M3 x 8 screws into nuts in the back wall.

Inside the frame:

- The Pi stands upright against the back wall, its USB ports to the right seen from the front, and its USB-C power plug pointing down through a slot in the floor.
- The splitter sits at the back right between two rails and the servo power socket in the back right corner, so all three cables leave the back in one row.
- The speaker sits in a cradle on foam tape; the sound card stands on edge behind it, with the straight USB extension on its plug (no right-angle adapter needed).
- The servo board slides in from the front under the roof, in grooves, with no screws.
- The radar stands on a small fin behind the front right corner.

The back corners are bevelled 5 mm, and fine 0.5 mm bevels mark where the cover meets the frame's floor and roof.

![Frame and cover: cover off, and the frame alone](images/frame-and-cover.png)
![The old body and deck beside the new frame and cover](images/old-body-versus-frame-and-cover.png)

## Files

| Path | What it is |
|---|---|
| [`BUILD.md`](BUILD.md) | Step-by-step build guide: extra supplies, every screw, tools, what to do before you start, and 42 assembly steps |
| [`parts-list.md`](parts-list.md) | The parts list: what each module does, why it was picked, prices and where to buy |
| [`fit-tests/`](fit-tests/README.md) | Small test prints from before the redesign (partly out of date, see their notes) |
| `stl/` | One STL per printed part, already laid in its print orientation |
| `3mf/` | Print plates for a Bambu Lab printer (made for the H3C, 0.4 mm nozzle), each part with its walls and infill set |
| [`model-source/`](model-source/README.md) | The editable model the files above were exported from |
| `images/` | Renders, and before-and-after pictures from the design work |

There is no STEP file of the new assembly yet. The old assembly (with the deck and body) is in this repository's history.

## Printed parts

| STL file | Part | Material | Walls / infill | Print plate | Status |
|---|---|---|---|---|---|
| `foot_tray.stl` | Foot tray (holds 33 steel washers as weight) | PLA | 3 / 20% | none (STL only) | Printed |
| `foot.stl` | Foot top (bearing seat, pan horn pocket) | PLA | 3 / 20% | `plate-8-foot-top-PLA.3mf` | **Reprint**: see below |
| `base_plate.stl` | Wide base plate, 180 mm, optional | PLA | 4 / 25% | `plate-7-wide-base-plate-PLA.3mf` | Print now |
| `frame.stl` | Frame: floor, back wall and roof | PETG | 3 / 25% | `plate-6-frame-PETG-WAIT.3mf` | **Wait** for the splitter and power socket sizes |
| `cover.stl` | Cover that slides on from the front | PETG | 3 / 15% | `plate-5-cover-PETG.3mf` | Print now |
| `arm_left.stl`, `arm_right.stl` | Arms that hold the head | PLA | 4 / 40% | `plate-2-head-and-arms-PLA.3mf` | Print now |
| `head.stl` | Head, 68 mm tall | PLA | 3 / 15% | `plate-2-head-and-arms-PLA.3mf` | Print now |
| `tilt_saddle.stl` | Tilt servo holder | PLA | 4 / 40% | `plate-1-visor-and-servo-holder-PLA.3mf` | Printed |
| `visor.stl` | Visor that holds the camera and screen (dark PLA) | PLA | 4 / 100% | `plate-1-visor-and-servo-holder-PLA.3mf` | Printed and checked against a scan |
| `ring_carrier.stl` | Light ring carrier | PLA | 3 / 30% | none (STL only) | Printed |
| `halo.stl` | Halo cap, 11 mm tall | Translucent PLA | 2 / 15% | `plate-3-cap-translucent-PLA.3mf` | Print now |

All at 0.2 mm layers with a 0.4 mm nozzle, no supports. The plates were made for a Bambu Lab H3C but have not been opened in a slicer by us, so check them in Bambu Studio before printing.

> **Reprint the foot top.** A whole-robot check on December 29 found that in every earlier foot top the four nuts for the tray screws sat in pockets on its underside, so the foot top could lift off the tray and the ballast would not help against tipping. The corrected `foot.stl` has the nut pockets on top, inside the bearing seat. Use M3 x 16 screws with the base plate, or M3 x 10 without it.

> **The wide base plate** screws under the assembled foot with four M3 x 16 in place of the tray's shorter screws, with rubber bumpers near its rim. In the model a push at the top of the head tips Buddy at 2.5 to 3.4 N without it and 5.2 to 6.0 N with it.

## How it's wired

- **Servo board:** two-wire bus 1, with four female-to-female jumpers from the Pi's pins 1 (3.3 V), 3 (data), 5 (clock) and 6 (ground) to the board's side pins (address 0x40: pan on channel 0, tilt on channel 1). The board slides into grooves under the frame's roof.
- **Screen:** its own two-wire bus 6, wired straight to the Pi: 3.3 V on pin 17, data on pin 15, clock on pin 16 and ground on pin 20 (address 0x3C, `i2c_bus = 6` under `[display]`).
- **Touch pad:** a TTP223 touch board, signal on GPIO17 (pin 11), power from GPIO4 (pin 7, switched on at boot), ground on pin 9. **Radar presence output:** GPIO27 (pin 13).
- **Sound:** a Waveshare USB sound card (two microphones and an amplifier) in the Pi's lower USB 2 port, driving a CQRobot enclosed speaker (70 x 31 x 16 mm). The card sits with its label to the back, because its speaker socket opens through the label side. The speaker uses the socket's VOLP and VOLN pins; tape off VORP and VORN separately and never join them.
- **Light ring:** a 16-light WS2812B ring, 48 mm across, with its signal straight from Pi pin 19 (GPIO10). Its 5 V and ground come from servo board channel 15, never from the Pi. Three lever connectors inside the head join its wires, so nothing is soldered. The head's back wall stays free for a signal converter in case the lights flicker.
- **Left out:** the NeoDriver and the Qwiic SHIM.
- **Power:** the servo board takes the separate 5 V 3 A adapter through a socket in the frame's back right corner (with 22 AWG wire, not thin jumpers). The camera ribbon is the 200 mm one that comes with the camera, with one 90 degree twist through the neck.
- No wire crosses the turntable: the pan servo sits in the frame's floor and pushes against its horn, which sits in a pocket in the foot.
- The USB-C lead from the splitter to the Pi passes over the pan servo's back tab, between the servo and the Pi. It's a tight spot to check on the real parts.

The full pin list and cable lengths are in the [build guide](BUILD.md) and [parts list](parts-list.md).

## What was checked, in the model

| Check | Result |
|---|---|
| Collisions over the whole pan and tilt range | None, with the frame and cover |
| Every build step | All 42 steps pass the model's fit and collision rehearsal, with every screw, nut, washer and wire drawn. This found and fixed three problems: a fin in the way of one Pi screw, the servo board's lug in the way of its pins, and the radar fin in the Pi's way. Fit the splitter before the Pi, and the power socket after it |
| Every screw | 46 of the 50 screws clamp plastic between head and nut and fill their nut. The other four, the foot top's, are fixed (see above). The arm screws caught only 1.5 mm of their nuts, so their pockets in the frame are now 3 mm deep |
| Printing | All printed parts support-free, checked with a layer-by-layer script as well as the tool's own check |
| Servo strength | By hand calculation the tilt needs about 0.03 to 0.05 N·m and the pan about 0.04 to 0.07 N·m, against about 0.12 N·m for an MG90S. Conditions from the [servo check](../../docs/reviews/v3-servo-check.md) still apply: smooth moves, the left pivot nut snug not tight, slack cables, 22 AWG power wires |
| Tipping | See the wide base plate above |
| Visor | The printed visor, with the camera and screen fitted, was scanned and matches the model within about 0.15 mm |

These are model checks and estimates, not tests of a real build.

## Check these on the real parts

- The foot top can't be lifted off the tray once its four screws are in.
- The bearing doesn't wobble.
- With the servos unpowered, pan and tilt sweep smoothly by hand.
- The tilt horn stays keyed in the right arm: it sits only about 1 mm deep, and an over-tight left pivot nut can pull it out.
- Cables don't drag over plus and minus 90 degrees of pan.
- The arm nuts stay in their pockets in the roof.
- The speaker holds on its tape, the servo board slides into its grooves, the camera ribbon folds at 45 degrees, and the right-angle USB-C plug fits under the Pi (about 13 mm of room).
- With a multimeter, that the splitter keeps the PC's 5 V apart from the power supply's (see the [splitter notes](../../docs/usb-c-power-data-splitter.md)).

## Known limits

- The frame is not final: the splitter and the servo power socket still have to be measured.
- Leave about 1 cm of slack in the neck cables for full tilt.
- The light cap is 11 mm tall, so the lights glow through it rather than showing as sharp dots. Fit it only after the lights pass `desk-body ring`.
- The ring's signal comes straight from the Pi's 3.3 V pin into a 5 V ring. Most rings accept it; if the lights flicker, add a signal converter on the head's back wall.
- The network socket opening was removed, because Buddy uses Wi-Fi.

## Software

The software for these parts is in `main` (added in pull requests [#43](https://github.com/The-Osprey1/Camera-Buddy/pull/43), [#52](https://github.com/The-Osprey1/Camera-Buddy/pull/52) and [#55](https://github.com/The-Osprey1/Camera-Buddy/pull/55)). It drives the motors on the PCA9685 servo board, the light ring, adds the radar, and makes every servo move ease in and out. Every part stays **off** by default until you build it and turn it on; see the [software guide](../../docs/software-guide.md#version-3-body-motors-light-ring-touch-pad-speaker-and-radar). Driving this 16-light ring straight from pin 19, and the `desk-body ring` test, came in pull request [#58](https://github.com/The-Osprey1/Camera-Buddy/pull/58).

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
- After a fit test print, the visor was redrawn to go on from the front with screws (no camera keeper, no glue), and every part was refined for printing: webs, bevels, nut pockets shaped like nuts, and no floating layers.
- On December 28 the deck and body were replaced by the frame and the slide-on cover, which cut the fasteners from 108 to 92 and lets Buddy be wired with the cover off. Later rounds stiffened the frame, bevelled the back corners, added the optional wide base plate, and polished where the surfaces meet.
- On December 29 a whole-robot check found the foot top problem and made the arm nut pockets deeper.

![Close-ups of the polish round, before and after](images/polish-close-ups-before-and-after.png)

![Front, before and after making it symmetrical](images/front-symmetry-before-after.png)
![Arms and openings, before and after](images/arms-and-openings-before-after.png)
