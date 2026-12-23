# Camera Buddy V2: engineering design review

_Dec 21, 2026 · review of the version 2 body, revision R5 (files in `hardware/v2`)_

**Verdict: B, ready after minor revisions.** V2 is a clear improvement on version 1, and nothing here needs a redesign. Build from revision R5, not the saved V2 file: R5 is the same robot with better nut pockets. Before printing the head, measure the screen’s hole spacing.

## 1. Which file to print

Two designs are open in Fusion. The saved **Camera Buddy V2** matches the earlier R4 print folder. **Camera Buddy - Manual Bridge R5** is a newer, unsaved document, and its exported files are the ones in `hardware/v2`.

A face-by-face comparison found differences only around the fasteners:

| Area | V2 (R4) | R5 |
| --- | --- | --- |
| Lid to tray, and rear cap to face | 8 M2 screws cut threads directly into plastic | 8 M2 screws go into metal nuts |
| M2 nut pockets | 4.08 mm across flats | 4.32 mm, with a flared entrance |
| Hinge nut slots | 5.60 mm across flats | 5.76 mm |
| Lid corner pillars | Standard | Reinforced |

Plastic threads wear with each reopening, and this robot will be reopened. Every finding below applies to both revisions unless noted. The tilt and slicing checks were run on R5 parts.

## 2. Were the version 1 problems fixed?

| Version 1 point | Result in V2 | Evidence |
| --- | --- | --- |
| Screen hole pattern | **Still open** | Posts are still at the assumed 23.5 × 23.8 mm |
| Hinge tension | **Much better, not finished** | Balanced head and a separate screw per side, but nothing springy keeps the clamp tight |
| Pockets for bolt heads and nuts | **Fixed** | Hinge nuts are held in slots and screws turn from outside; camera and screen nuts have pockets |
| Ribbon window edges | **Still open** | The ribbon now leaves through the top, over a square, sharp edge |
| Print stability | **Fixed** | The arms are separate and print lying flat |
| Tilt end stops | **Still open** | The 0 to 40° limit exists only in Fusion |

## 3. What to change, in order

| Priority | Issue | Fix |
| --- | --- | --- |
| High | The screen may not fit its posts. The 2.4 mm post holes leave only about 0.2 mm of play around an M2 screw. | Measure the real screen’s hole centers with calipers. Change the posts if either spacing is off by more than 0.3 mm. |
| Medium | The hinge can loosen. The nut turns with the head, so repeated tilting can work the screw loose, and plastic relaxes under load. | Add one thin M3 wave washer under each hinge screw head. The screw reaches 1.6 mm past the nut, so there is room. |
| Medium | The ribbon flexes over a sharp edge each time the head tilts. | Round the top front edge of the head carrier, where the ribbon bends back, by 1.5 mm. Lightly round the other opening edges. |
| Medium | The robot is light and narrow, so it can tip or slide. | Add four rubber feet, and hold the base when tilting the head. |
| Low | Some M2 screw heads will touch the mask. The space over the screen screws is 1.85 mm. | Use heads no taller than 1.6 mm. Standard socket heads are 2.0 mm and will not fit. |
| Low | The head can spin past 40° and pull the ribbon. | Add a small stop on one arm, or mark the limit. |

A nylon-insert lock nut is not a drop-in fix for the hinge. It is about 4 mm thick, the slot is 2.8 mm, and only 1.7 mm of plastic remains behind the slot.

## 4. Hinge and balance

The plastic head’s center of mass sits within 1 mm of the hinge axis. With the camera and screen added, gravity turns the head with only about 1 N·mm by estimate, against about 5 N·mm in version 1. Light friction will hold it. The ribbon and screen wires will probably push harder than gravity does.

I estimate the whole robot at 175 g. At lens height, about 0.7 N forward, 0.6 N sideways or 1.1 N backward would tip it. That is roughly the weight of a small apple.

The head clears the lid from 30° down to 90° up. Beside the arms the gap is a constant 0.6 mm, which the printed rings fill.

## 5. USB-C power and data splitter

**The splitter’s cable fits without a design change.** The splitter is a separate board that connects to the Pi with a USB-C cable, according to [PiShop](https://www.pishop.us/product/usb-c-pwr-splitter-without-barrel-jack/) and [The Pi Hut](https://thepihut.com/collections/raspberry-pi-store/products/usb-c-data-power-splitter). It does not plug straight onto the Pi or need to go inside the case.

- The side opening runs from 15 to 73 mm behind the front face and is about 19 mm tall.
- The Pi’s USB-C port is centered 23 mm behind the front face. A 12.4 mm wide plug leaves about 2 mm at the nearest edge.
- The port sits 6 mm inside the wall, so avoid plugs with oversized bodies.
- The plug leaves from the right side as you face Buddy. A right-angle plug keeps the cable from tugging it over.
- Neither shop lists the splitter’s size. Keep it behind Buddy on a short cable, and measure it before designing a holder.

## 6. Beside or under the screen

The 0 to 40° upward tilt suits both positions. I assumed your eyes are 420 mm above the desk and 650 mm from the lens.

- **Tilt:** start at about 20 to 25°. That covers your face at 27° up and your shoulders at about 13°.
- **Width:** the camera sees about 425 mm to each side at that distance. Both shoulders fit if Buddy points at you.
- **Beside the screen:** turn the whole base toward you, since the head only tilts.
- **Under the screen:** allow about 130 mm of height. The head is up to 111 mm tall and the ribbon loops above it.

The camera cable faces up and the screen pins face down. Check picture orientation at first power-on; the current software rotates both by 180°.

## 7. Printing and heat

All seven parts sliced in PrusaSlicer with supports off and no warnings, at 0.2 mm layers, four walls and 18% infill. The long bridges it reported cover internal infill, not open air. The arms print flat, so bending loads run along the layers, which is the strong direction.

The lid has roof, front and rear vents, but no fan. There is 17.6 mm between the Pi’s main chip and the roof, enough for a heatsink about 10 mm tall. I recommend one because hand tracking runs on that chip. Check temperature after 30 minutes of normal use.

## 8. Build order

1. Measure the screen’s hole centers and its screw heads.
2. Print R5 plate 01 and test the nuts and screws.
3. Correct the screen posts if needed, and round the ribbon edge.
4. Print plate 02, then fit the Pi and the USB-C cable before closing the lid.
5. Print plate 03 and assemble the head.
6. Tilt the head 50 times with the power off. It should still hold its aim, with no crease in the ribbon.

## 9. What this review could not confirm

- The real screen’s hole spacing, and how the nuts fit in printed plastic.
- The ribbon’s true path. The model shows only its ends.
- Hinge friction, robot weight and temperature. These are estimates until a prototype exists.
- Slicing in Bambu Studio on your printer profile. I used PrusaSlicer.

## 10. Would I print it?

Yes. I would print the R5 test plate now, and the full robot once the screen measurement matches.
