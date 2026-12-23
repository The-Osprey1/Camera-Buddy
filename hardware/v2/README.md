# Camera Buddy version 2: the "Manual Bridge" body (revision R5)

Version 2 rebuilt the body as seven printed parts: a tray that holds the Pi, a ventilated lid, two separate arms that print lying flat, and a head made of a carrier, a face and a rear cap. The head tilts by hand from 0 to 40 degrees on two M3 screws, and every screw now goes into a metal nut instead of cutting threads into plastic.

![Version 2, front view](images/front.png)

**Status:** the fit-and-shims test plate (plate 01) was printed and passed with real nuts and screws. The engineering review rated it "ready after minor revisions" ([review](../../docs/reviews/v2-review.md)). Version 2 is now superseded by [version 3](../v3/README.md), which adds motors, a light ring, sound and a turning body.

## Files

| Folder | What's in it |
|---|---|
| `bambu-h3c/` | Bambu Studio print projects for the Bambu Lab H3C: `01` fit test and hinge shims, `02` tray, lid and arms, `03` the whole head, or `03a` and `03b` to print the head in two smaller plates (print `03` or `03a` + `03b`, not both) |
| `stl/` | One STL per part, for any slicer: `pi-tray`, `ventilated-lid`, `left-arm`, `right-arm`, `head-carrier`, `face`, `rear-cap`, the two hinge shims and three nut test pieces (`m2-hex`, `m2-slot`, `m3-slot`) |
| `step/camera-buddy-v2-printed-parts.step` | The seven structural parts as solids, for editing in any CAD program |
| `images/` | Front, inside and ports views, and the nut test guide |

The original Fusion file isn't included, so the files open in any CAD program and carry no local paths.

## Print settings

PLA, 0.4 mm nozzle, 0.20 mm layers, 4 walls, 18% infill, **no supports**, in the orientation the files are saved in. All three plates sliced in Bambu Studio without warnings or support paths.

## Fit test results (plate 01)

- **M2 nut pockets:** 4.32 mm across flats (the "two mark" size) fits well. It's used throughout R5.
- **M3 hinge nut slots:** 5.76 mm across flats, 2.8 mm thick. Fit well.
- Keep both printed hinge shims (0.6 mm rings) for the joint.

## Hardware

| Joint | Screws and nuts |
|---|---|
| Pi to tray | 4 × M2 × 12, 4 M2 nuts |
| Lid to tray | 4 × M2 × 8, 4 M2 nuts |
| Arms to lid | 4 × M3 × 10, 4 M3 nuts |
| Camera to carrier | 4 × M2 × 12, 4 M2 nuts |
| Screen to carrier | 4 × M2 × 16, 4 M2 nuts |
| Rear cap through carrier to face | 4 × M2 × 16, 4 M2 nuts |
| Head between arms | 2 × M3 × 16, 2 M3 nuts, 2 thin metal washers, 2 printed rings |

20 M2 nuts and 6 M3 nuts in all. Use low-profile screw heads (at most 1.6 mm tall) on the screen, because the face sits only 1.85 mm above its board.

## Assembly (power disconnected)

![Inside view](images/inside.png)

1. Dry-fit the empty covers. Nuts can slide out of their loading slots until a screw catches them, so a short piece of tape over the slot helps. Count the nuts before you power anything: no loose metal inside.
2. Slide the four M3 nuts into the inner sides of the arm feet and screw each arm on from under the empty lid. The pivots lean toward the front grille.
3. Turn the lid over and load its four M2 nuts from the inside.
4. Screw the Pi to the tray (nuts underneath, USB and network ports at the back). Feed the camera ribbon through the camera opening and the screen wires through the front left slot, and connect the screen to the Pi's pins before closing, because the left arm blocks them later. Fit the lid and start all four screws underneath before tightening.
5. Fit the camera on the shorter posts (cable up) and the screen on the longer posts (pins down), with the eight M2 nuts in the rear pockets. Connect the cables before covering the boards. Load the two M3 pivot nuts into the carrier from the front.
6. Lay the face down on something soft, slide in its four M2 nuts, seat the carrier, check the face clears the screen's glass and the screw heads, then screw the rear cap on from behind.
7. Put a printed ring between the head and each arm, start both pivot screws with a washer on the outside, and tighten evenly until the head holds its aim. Tilt it slowly and watch the ribbon loop. The 0 to 40 degree limit is only in the CAD model, so stop if the cable pulls.

## Still to check on a real build

From the [review](../../docs/reviews/v2-review.md):

- **Screen hole spacing.** The posts assume 23.5 × 23.8 mm. Measure your screen with calipers and change the posts if either spacing is off by more than 0.3 mm.
- **Hinge loosening.** Add a thin M3 wave washer under each hinge screw head if the head drifts.
- **Ribbon edge.** Round or sand the sharp top edge where the ribbon bends back.
- **Tipping.** Add rubber feet and hold the base when tilting the head.
- **Heat.** Check the Pi's temperature after 30 minutes of hand tracking; there's room for a heatsink about 10 mm tall.
