# Camera Buddy upright head: engineering design review

_Dec 20, 2026 · review of the version 1 upright head (files in `hardware/v1`)_

## Verdict: B, ready after minor revisions

The head will print without supports, nothing collides anywhere in the 0 to 60 degree range, and every fastener length checks out. Nothing I found prevents assembly, so there is no critical issue. Two things should be settled before you commit filament: a caliper check of the OLED hole pattern, and a decision on how the hinge keeps its clamping force once the PLA relaxes. The rest are small edits that make assembly easier and the joint last longer.

## 1. Executive summary

- **Printability (measured).** In the print orientation, the only downward-facing surfaces flatter than 45 degrees are four short bridges: 6.5 mm over the OLED lead exit, 5.0 mm over the ribbon window, and four 2.5 mm nut-pocket roofs. Slicing in PrusaSlicer confirmed this, and it also raised a “Low bed adhesion” stability warning. The part stands 73 mm tall on a 180 mm² footprint split into two islands, with its center of mass 34.5 mm up.
- **Motion (measured).** I swept the head from -30 to +90 degrees about the pivot against the real base geometry. Nothing intersects, and the smallest gap stays at the designed 0.4 mm between ear and upright. The joint has no end stops, so the ribbon is the only thing that limits rotation.
- **Hinge (calculated).** Gravity puts only about 5 N·mm of torque on the pivot. About 10 N of clamp per side already gives about 55 N·mm of friction, ten times what is needed. A bolt tightened even lightly clamps with hundreds of newtons, so the joint starts too stiff and then loosens as the PLA relaxes. That is the main functional risk. A built-in spring, either a printed flexure or one wave washer per side, fixes it.
- **Electronics fit.** The camera geometry matches the official AI Camera product brief: a 25 × 23.862 mm board with ø2.2 mm holes on a 21 × 12.5 mm pattern, 2.0 mm from the edges. The Raspberry Pi pattern in the base measures 49.0 × 58.0 mm, which matches the official drawing. For the OLED, the Golden Morning drawing confirms a 27.50 × 27.80 mm outline and a 1.20 mm board, but I could not confirm the 23.5 × 23.8 mm hole pattern, and that drawing is a 2014 version 0 document rather than your V3.2 board. The plate holes allow about ±0.35 mm of misalignment, so measure before printing.
- **Assembly.** M2×14 (camera), M2×10 (OLED), M4×20 (pivot) and M2.5×16 (Pi) are all the right lengths. Two steps are awkward. The camera nuts have no pockets, so you hold four tiny nuts behind the plate by hand. And the pivot bolt heads sit inside the ears, so a hex key has to reach in between the ears, about 0.75 mm from the ribbon.
- **Cable.** Routing the ribbon through the pivot axis is the best decision in the design, because the cable barely changes length as the head tilts. The 200 mm cable is about 70 mm longer than the path, and the Pi’s camera connector sits 16.5 mm off the cable’s centerline, so plan a gentle service loop. Round the sharp rear lip of the ribbon window.

## 2. Prioritized issue table

No issue is CRITICAL. The two HIGH items are a missing measurement and a hinge-preload decision, not geometry errors. Coordinates use the CAD frame: X across the head, Y positive toward the rear, Z up, pivot axis at Y = 0, Z = 74.

| ID | Component | Severity | Description | Engineering justification | Potential failure mode | Recommended correction | Dimensional change |
| --- | --- | --- | --- | --- | --- | --- | --- |
| H1 | Tilt hinge | HIGH | Holding force comes only from M4 bolt preload through a stiff, all-PLA stack | Only about 10 N of clamp per side is needed. Any real bolt torque gives hundreds of newtons, and PLA under the washers relaxes by hundredths of a millimeter, which a stiff stack turns into a large loss of force | Joint starts too stiff, then loosens over days. Tilting may also wear the layer-line ridges | Put a spring in the clamp path. Option A, no added parts: an interference boss on each ear so the base uprights flex outward and act as springs. Option B: one M4 wave spring washer per side under the nylon-insert nut | Option A: a 1.6 mm boss, outer diameter 16 mm, on each ear’s outer face around the pivot (X 28.0 to 29.6), giving 1.2 mm interference per side and about 10 to 12 N |
| H2 | OLED mounting | HIGH | The 23.5 × 23.8 mm hole pattern and the 2.0 mm hole diameter are assumptions | The drawing confirms only the 27.50 × 27.80 × 1.20 mm board. The plate holes allow only about ±0.35 mm of misalignment | Screws will not start, or the board bows when forced | Measure the hole centers and diameters with calipers and update DISPLAY\_X, DISPLAY\_Z and DISPLAY\_BORE | Hold 2.65 mm plate holes. If the board holes are under 2.05 mm, ream them carefully to 2.1 mm |
| M1 | Head print | MEDIUM | Tall, narrow part: 73 mm high on 180 mm² split into two 90 mm² islands | Center of mass is 34.5 mm up and 4 mm from the front footprint edge. PrusaSlicer flags low bed adhesion. A 6 mm brim leaves a 2.5 mm gap at the lead-exit slot, so the two islands are never joined | Peels or tips off the plate if the nozzle catches a curled rib edge | 8 mm brim so both brims merge across the slot; clean textured PEI; outer wall speed 100 mm/s above 40 mm print height | Brim 6 → 8 mm |
| M2 | Pivot bolts | MEDIUM | Bolt heads sit inside the ears. A nylon-insert nut forces you to hold the head with a hex key between the ears | The key’s short leg passes about 0.75 mm from the ribbon at the pivot | Fiddly assembly, scraped ribbon, under-tightened joint | Use a hex-head M4×20 bolt in a hex pocket on each ear’s inner face, so you tighten the nut from outside with one tool | 7.3 mm across flats × 2.2 mm deep pocket, flats horizontal (4.2 mm bridge), leaving 3.8 mm of ear |
| M3 | Ribbon window | MEDIUM | Sharp 90 degree edges at the rear face, with the lower lip only 1.7 mm below the pivot axis | Under cable tension or at high tilt the flexible cable bends over this edge | Ribbon creases or wears through at the lip | Round or chamfer the rear edges, starting with the lower lip | 1.5 mm radius or 1.5 mm × 45 degree chamfer on the rear window edges |
| M4 | Camera nuts | MEDIUM | The OLED has hex nut pockets but the camera does not | Four 4 mm M2 nuts must be held by hand behind the plate, two of them right above the ribbon window | Dropped nuts, a crooked camera, slow assembly | Add the same pockets used for the OLED | 4.4 mm across flats × 1.8 mm deep at (±10.5, 94.0) and (±10.5, 106.5). That leaves 1.8 mm of wall above the window |
| M5 | Whole assembly | MEDIUM | Head overhangs the deck front edge by up to 18 mm | About 2.6 N pressed down on the lens tips the robot forward. Tilting it downward against 55 N·mm of friction needs about 2.0 N there | The robot nods forward during adjustment | Pinch the head with two fingers to turn it instead of pushing; add rubber feet. When you next reprint the base, extend the deck forward | Optional: deck front edge Y -10 → -25 |
| M6 | Ribbon routing | MEDIUM | The 200 mm cable is about 70 mm longer than its path, and the Pi connector sits 16.5 mm off the cable’s centerline | A flat flexible cable cannot bend sideways in its own plane, so the offset has to be taken up by a twist | Sharp fold, cable resting on the processor, cable pulling on the camera connector | Leave a gentle service loop over the USB end of the Pi, add a gradual twist, and do not crease it | Optional printed clip on the back of the plate, about 3 mm above the window |
| L1 | Print settings | LOW | Seam placement is set to Aligned | The seam can land on a standoff’s seating face or on the ear friction face | 0.1 to 0.2 mm bumps that tilt a board or make the friction feel rough | Seam position Back, or paint the seam onto the plate’s side edges | None |
| L2 | OLED screws | LOW | Screw heads sit beside the display glass | With hole centers 2.27 mm from the glass edge, a ø3.8 mm head clears it by only about 0.37 mm | Head presses on or chips the glass | Use M2 button-head or socket-head screws (ø3.5 to 3.8 mm) with no washer and only snug them | None |
| L3 | Base uprights | LOW | Sharp inside corner where each upright meets the deck | Stress concentrates at the root, and that joint is loaded across the layers | Upright snaps off if the robot is knocked over | Add a fillet when the base is next reprinted | 2 to 3 mm fillet on both X faces of each upright root |
| L4 | Tilt hinge | LOW | No angular end stops | Friction alone sets the limits | Head over-rotates and pulls or kinks the ribbon | Optional printed stop lugs on the ears | Stops at about -5 and 65 degrees |
| L5 | OLED software | LOW | The header points down, so the module is mounted upside down compared with how it is usually held | Screen content would appear upside down | Upside-down image | Rotate 180 degrees in software, for example rotate=2 in the luma.oled library | None |
| L6 | M2 joints | LOW | Screw clamp pressure on the PLA posts | A torqued M2 screw puts 12 to 24 MPa on a 4.4 mm post, enough for PLA to creep | Screws loosen over months | Tighten only until snug (about 0.1 N·m) and re-check after the first week | None |

## 3. Dimensional verification

I measured the CAD column by sectioning the STEP and STL meshes, not from the design notes. Where the source column says “not confirmed”, treat that row as a caliper item.

| Feature | Current CAD (measured) | Verified requirement and source | Recommended | Basis |
| --- | --- | --- | --- | --- |
| Pi 4B hole pattern | 49.0 × 58.0 mm | 49 × 58 mm, ø2.7 mm holes, 3.5 mm from edges ([Pi mechanical drawing](https://datasheets.raspberrypi.com/rpi4/raspberry-pi-4-mechanical-drawing.pdf); ø2.7 also in [DigiKey guide](https://forum.digikey.com/t/how-to-mount-your-raspberry-pi-4-b/44759); same pattern on the [Pi 5 drawing](https://static.rapidonline.com/pdf/75-1308.pdf)) | Keep | Measured + sourced |
| Pi screw bore (vertical) | ø3.00 mm | M2.5 clearance | Keep (prints about ø2.85) | Measured |
| Pi standoff | ø5.8 mm × 10 mm tall | Stays inside the pad around each hole | Keep | Measured |
| Pi nut pocket (underside) | 5.55 mm across flats × 3.2 mm deep | M2.5 nut is 5.0 across flats × 2.0 mm | Keep. 5.3 mm would stop the nut rattling | Measured |
| Pi screw length | not specified | 1.6 board + 10 + 5.2 deck − 3.2 pocket + 2.0 nut = 15.6 mm | M2.5×16 (M2.5×18 sticks 1.2 mm out under the base) | Calculated |
| AI Camera board | 25.0 × 23.862 mm | 25 × 24 mm nominal; drawing gives 23.862 ([AI Camera product brief](https://static.rapidonline.com/pdf/77-9998_v1.pdf)) | Keep | Sourced |
| Camera hole pattern | 21.0 × 12.5 mm, top pair 2.0 mm below the top edge | ø2.2 mm holes, 2.0 mm edge offsets, 12.5 mm pitch, same outline and holes as Camera Module 3 (product brief) | Keep | Sourced. The brief’s figure numbers are unlabeled, so this is my reading of them |
| Camera plate hole | 2.50 mm wide, teardrop 3.02 mm tall | M2 screw 1.86 to 1.98 mm | Keep 2.5 mm | Measured |
| Camera standoff | 6.0 mm | Back connector 2.75 mm tall (product brief figure) | Keep. The space also forms the ribbon’s bend | Measured + sourced |
| Camera connector relief | Lower rib inner halves removed Z 84 to 92.9 | Connector about 19.6 × 5.7 mm at the lower edge | Keep. 1.45 mm vertical clearance to the post bottoms | Measured |
| Camera board thickness | 1.0 mm (reference model) | Brief figure shows “1” | Measure | Not confirmed |
| Camera screw | M2×14 | 1.0 + 6 + 4 plate + 1.6 nut = 12.6 mm → 1.4 mm past the nut | Keep M2×14 (M2×12 is too short) | Calculated |
| OLED board outline | 27.5 × 27.8 × 1.2 mm | 27.50 × 27.80 mm, 1.20 mm board, 3.50 mm maximum module thickness ([GME12864-11 drawing](https://goldenmorninglcd.com/wp-content/uploads/2024/05/GME12864-11.pdf)) | Keep | Sourced. The drawing is version 0 from 2014, not V3.2 |
| OLED hole pattern | 23.5 × 23.8 mm | Not readable in the text of the drawing | Measure (center to center, both axes) | Not confirmed |
| OLED board hole diameter | 2.0 mm (reference model) | Not confirmed | Measure. M2 needs at least 2.05 mm | Not confirmed |
| OLED plate hole | 2.65 mm wide, teardrop 3.20 mm tall | Allows about ±0.35 mm of pattern error | Keep | Measured |
| OLED standoff | 3.0 mm | Header spacer is typically 2.5 mm; back parts about 1.5 mm or less | Keep if the spacer measures 2.5 mm or less | Assumed |
| OLED nut pocket | 4.4 mm across flats × 1.8 mm deep | M2 nut 4.0 mm across flats × 1.6 mm | Keep | Measured |
| OLED screw | M2×10 | 1.2 + 3 + 4 − 1.8 + 1.6 = 8.0 mm → screw ends 1.8 mm behind the plate | Keep M2×10 (M2×8 does not fully engage) | Calculated |
| Pivot bores (head and base) | 4.50 mm wide, teardrop to Z 77.18 | M4 medium clearance is 4.5 mm (ISO 273) | Keep | Measured |
| Axial hinge gap | 0.40 mm per side (smallest gap found by the motion sweep) | Not a requirement | Change to a 1.2 mm interference boss (issue H1) or keep the gap and add a wave washer | Measured |
| Pivot bolt | M4×20 | 0.8 washer + 6 + 0.4 + 6 + 0.8 washer + 5.0 nut = 19.0 mm → 1.0 to 1.4 mm (about 2 threads) past the nylon insert | Keep | Calculated |
| Ribbon window | 21.0 mm wide, Z 72.3 to 90.0 | 15-way, 1 mm pitch cable is about 16 mm wide (product brief lists 15 × 1 mm cable) | Keep, but round the rear edges (M3) | Measured |
| Lead-exit window | 14.5 mm wide, open at the bottom edge, up to Z 52 | Four jumper housings, about 10.2 to 10.4 mm wide | Keep | Measured |
| Head footprint | 180 mm² in two islands | Not a requirement | Brim 8 mm | Measured |

## 4. Support-free printability

The head prints support-free as oriented. The only real risk is the part letting go of the plate, not overhangs.

**Overhangs and bridges (measured on the mesh, confirmed by slicing).** I tested every downward-facing triangle against the 45 degree rule. The ribs under the eight posts, the teardrop roofs, the ear undersides and the window chamfers all sit at exactly 45 degrees. The only flatter surfaces are:

| Feature | Height (model Z) | Span | Assessment |
| --- | --- | --- | --- |
| OLED lead-exit roof | 52.0 mm | 6.5 mm × 4 mm deep | Easy bridge |
| Ribbon window roof | 90.0 mm | 5.0 mm × 4 mm deep | Easy bridge |
| Four OLED nut-pocket roofs | 47.8 and 71.6 mm | 2.54 mm × 1.8 mm deep | Trivial |

**Slicer check (PrusaSlicer, settings matched to yours: 0.4 mm nozzle, 0.20 mm layers, 4 walls, 18% gyroid, no supports, 6 mm brim).** I could not run Bambu Studio here, so details such as wall ordering will differ slightly. Result: 365 layers and 19.6 cm³ (about 24 g). Bridge infill appears only at those roofs and at internal layers above sparse infill. There are four short overhang-perimeter runs, at print heights 8.0, 12.2, 31.8 and 50.2 mm. PrusaSlicer’s stability check reported “Low bed adhesion”.

**First layer and stability.** Each island is an L shape: a 17.85 mm length of the 4 mm plate plus a 3.1 × 6 mm ear foot, 90 mm² each. The foot bevels pull the first layer 2.9 mm in from the hinge faces, which is a nice touch: elephant’s foot cannot reach a mating face. Without adhesion, a sideways force of only about 0.01 N at the top would tip the part, so it relies entirely on the plate bond. If the H3C, like other Bambu H-series printers, moves the head in X and Y and the bed only in Z (I did not verify this), inertia is not the problem. The risk is the nozzle catching a curled 45 degree rib edge. Stiffness is not a concern: a 0.1 N nozzle drag bends the plate about 0.015 mm. An 8 mm brim joins the two islands across the 14.5 mm slot and roughly doubles the peel resistance.

**Layer adhesion and direction-dependent strength.** Every significant load runs along the layers. Hinge clamping compresses the ears across their thickness, which lies in the layer plane. The M2 screws clamp horizontally, also in the layer plane. The only loads across layers are bending of the whole head when someone grabs it. The weakest section, at Z 85 just above the ears, would need about 95 N at the top edge to break, while the joint slips at about 1.5 to 3 N.

**Stress concentrations.** The 45 degree ribs, the R5 foot blends and the R14 top corners are all good. The sharp corners worth softening are the rear edges of the ribbon window (a cable-wear issue more than a strength one) and the upright roots on the base (L3).

**Horizontal holes.** All holes in the head run horizontally, and the teardrop roofs are the right call. Across the hole, accuracy is about ±0.1 mm. Vertically, layer stepping and roof sag matter, which the teardrop absorbs. Expect the 2.5 mm holes to measure 2.35 to 2.45 mm across, still clear for M2. Leave X-Y hole compensation at 0.

**Hex pockets.** Their flats run horizontally, so each roof is a 2.54 mm bridge only 1.8 mm deep, which is reliable. Nuts may drop out of pockets on a vertical face: a small strip of tape holds them during assembly.

**Warping and distortion.** With PLA on textured PEI and a footprint only 4 mm deep, warping is negligible. Watch for slight curl at the rib ends 0 to 2 mm above the bed (the lower OLED ribs end 0.4 mm above the plate).

**Orientation alternatives.** Laying the head flat is impossible because the posts stick out of the front and the ears out of the back. Printing it on its side edge gives a huge first layer (about 900 mm²) and round pivot holes. However, the upper ear would then be a 18 × 42 mm flat ceiling, and every post’s side would become a 6 mm overhang, so it needs supports. Upside down, the R14 top corners leave a tiny footprint. Upright is the right choice.

**Walls and infill.** Four 0.42 mm walls on each side of a 4 mm plate leave almost no room for infill, so the plate and posts are effectively solid. Sparse infill only appears inside the ears (print heights 12 to 32 mm). Your settings are fine. Dropping to 3 walls saves little. Do slow the outer wall below its 200 mm/s profile value on the upper half, which reduces ringing on the camera posts.

## Supporting calculations: hinge, stability, cable

These are estimates. Assumptions are labeled, and the conclusions hold even if the assumed values are off by a factor of two.

**Head mass and gravity torque (estimated).** The printed head is 19.78 cm³ (measured), about 22.5 g at 92% effective density. Assumed masses: AI Camera 7 g, OLED 3 g, eight M2 screws and nuts 4.4 g, the four jumper housings it carries 2 g. Total about 39 g, center of mass 13.3 mm forward of and 2 mm above the pivot. Gravity torque is 5.1 N·mm at 0 degrees, 3.6 N·mm at 38 and 1.9 N·mm at 60. The head is front-heavy at every angle, so it always tends to nod forward.

**Friction torque needed (calculated).** Assume a friction coefficient of 0.3 for PLA on PLA and on steel washers. Each side has two sliding faces: the ear against the upright (an annulus from radius 2.25 to 8 mm, effective radius about 5.7 mm) and the washer face (effective radius about 3.5 mm).

| Clamp force per side | Friction torque (both sides) | Margin over gravity |
| --- | --- | --- |
| 10 N | about 55 N·mm | 11× |
| 20 N | about 110 N·mm | 22× |
| 100 N | about 550 N·mm | too stiff to adjust comfortably |

A target of 50 to 80 N·mm holds the head firmly and still turns with 1.5 to 2 N at the top edge. That takes only 10 to 15 N per side.

**Why bolt preload alone drifts (calculated).** An M4 nut turned until it feels “just snug” (about 0.3 N·m) clamps with roughly 300 to 400 N, which bears on the PLA under the washer at 6 to 8 MPa. The clamped stack (two 6 mm PLA plates) is stiff, on the order of 30,000 N/mm. PLA relaxing by only 0.01 mm therefore sheds about 300 N, so the joint swings from too stiff to loose. The cure is a soft spring in the load path, so that a little creep changes the force only a little.

**The uprights as springs (calculated).** Each base upright is a cantilever 68.8 mm long, 6 mm thick and 16 to 20 mm wide. Taking a printed-PLA stiffness of about 3,000 MPa gives a spring rate of 8 to 10 N/mm at the pivot. Closing today’s 0.4 mm gap takes only 3 to 4 N and stresses the root to just 2.3 MPa. A 1.2 mm interference (issue H1, option A) gives 10 to 12 N per side, exactly in the target range. Root bending stress is about 7 MPa, roughly 15% of PLA’s strength across layers. Expect some creep over months, but because the spring travel (1.2 mm) is far larger than the creep, force drops gradually rather than collapsing. Print tolerance of ±0.15 mm on the boss changes the force by about ±13%.

**Keeping the nut from walking (reasoning).** When you tilt the head, either the thread or a washer face must slip. With a plain nut, the thread slips first (about 0.5 × F N·mm against about 1.0 × F N·mm at the washer), so each tilt tightens one side and loosens the other. Keep the nylon-insert nuts: their built-in thread friction (roughly 100 N·mm or more) is far higher than any washer friction here.

**Hardware size.** Bearing stress from the head’s weight on the M4 shanks is under 0.01 MPa. M3 would be strong enough, but M4 gives a larger friction face and is easier to handle. Keep M4.

**Tipping (estimated).** Assumed masses: base printed at about 42 g, Pi 4B 46 g, head 39 g. The overall center of mass sits about 38 mm behind the deck’s front edge, giving a restoring moment of about 47 N·mm. A downward push of 2.6 N on the lens front (18 mm ahead of the edge) or 3.4 N on the camera board face tips the robot. Turning the head downward against 55 N·mm of friction needs about 2 N at the lens. That 1.3× margin is thin, hence issue M5. Plugged-in cables add stability, and backward tipping is not a risk.

**Cable forces (estimated).** The ribbon is so thin that its bending resistance is negligible, well under 0.1 N·mm. Four Dupont wires hanging about 20 mm below the head add roughly 1 to 2 N·mm. Neither will move a joint set to 50 N·mm or more. Only a direct pull on the cable will.

**Ribbon geometry through the tilt (measured and calculated).** The modeled bend (3 mm straight, then a 7.5 mm radius) clears the window: 1.8 mm above its floor and 0.5 to 1.0 mm at the plate faces. Behind the plate the cable crosses the pivot axis itself, so tilting rotates it about a line lying on the cable. Length change is close to zero, and the bend occurs in free air behind the axis. At 0 degrees the cable leaves horizontally and must turn about 41 degrees downward toward the Pi connector. At 60 degrees it leaves 60 degrees downward and turns back about 19 degrees. Both are gentle if the free span is 30 mm or more. The path from camera to Pi measures about 125 to 135 mm, against the 200 mm cable in the brief. Rule of thumb for flat flexible cables: no creases, at least 3 mm bend radius where the cable is fixed, and 5 to 10 mm where it flexes repeatedly.

**Jumper slack (calculated).** The lead exit sits 29 mm below the pivot. Between 0 and 60 degrees it moves 25 mm forward and 14.5 mm up, lengthening the straight-line distance to the GPIO pins from about 32 mm to about 61 mm. Leave at least 40 mm of slack. 10 to 15 cm jumpers are plenty.

## 5. Recommended hardware list

All metric, A2 stainless or black-oxide steel. Lengths are verified against the stack-ups in section 3.

| Qty | Part | Standard | Use | Note |
| --- | --- | --- | --- | --- |
| 4 | M2 × 14 socket-head cap screw (head ø3.8 mm) | ISO 4762 | Camera to head | Button head (ISO 7380) also fits |
| 4 | M2 × 10 button-head screw (head ø3.5 mm) | ISO 7380 | OLED to head | Smallest head next to the glass; socket head is acceptable. No pan heads or washers |
| 8 | M2 hex nut, 4.0 mm across flats × 1.6 mm | ISO 4032 | Camera and OLED |  |
| 2 | M4 × 20 bolt | ISO 4017 hex head if you add the hex pocket from issue M2; otherwise ISO 7380 button head as modeled | Pivot |  |
| 2 | M4 nylon-insert lock nut | DIN 985 | Pivot | Required: plain nuts will walk with every tilt |
| 2 to 4 | M4 flat washer, 9 mm outside diameter × 0.8 mm | ISO 7089 | Pivot | 2 if the bolt head sits in a pocket, 4 as modeled |
| 2 | M4 wave spring washer (optional) | DIN 137 B | Pivot | Only if you skip the interference boss (H1 option B) |
| 4 | M2.5 × 16 screw | ISO 4762 or ISO 7380 | Pi to base | Not M2.5×18 (pokes out under the base) |
| 4 | M2.5 hex nut, 5.0 mm across flats | ISO 4032 | Pi to base |  |
| 4 | Female-to-female jumper, 10 to 15 cm |  | OLED to GPIO pins 1, 3, 5, 9 | Pin 1 = 3.3 V, pin 3 = data (SDA), pin 5 = clock (SCL), pin 9 = ground |
| 1 | AI Camera standard-to-standard ribbon, 200 mm (supplied) |  | Camera to Pi |  |
| 4 | Self-adhesive rubber feet, about 8 mm (optional) |  | Base underside | Helps with tipping and sliding during adjustment |

Not needed: spacers, heat-set inserts or thread-locking compound. The integrated posts and pockets replace them.

## 6. Assembly sequence

Written for the current files; where a recommended change alters a step, the step says so. Tools: 1.5 mm hex key (M2 socket heads) or 1.3 mm (M2 button heads), 2.0 mm hex key (M2.5), 2.5 mm hex key and a 7 mm wrench (M4), tweezers or needle-nose pliers, tape.

1. **Clean the prints.** Remove the brim, especially along the ear feet. Check the ear outer faces and the post seating faces for seam bumps and scrape them flat. Test-fit one M2 screw in a camera hole and an OLED hole, an M2 nut in an OLED pocket, and an M4 bolt through both pivot bores.
2. **Mount the Pi on the base.** Press the four M2.5 nuts into the underside pockets, with tape if they fall out. Set the Pi on the posts with the microSD end toward the front notch and fit four M2.5×16 screws. Tighten only until snug.
3. **Connect the ribbon to the camera, off the head.** Open the camera’s connector latch, insert the supplied cable with its stiffened end fully seated, and close the latch. Its latch sits in the 6 mm gap behind the board once mounted and is hard to reach afterwards.
4. **Thread the ribbon.** From the front, pass the cable’s free (Pi) end through the ribbon window. The 21 × 17.7 mm window easily passes the 16 mm stiffened end. Let the cable fall downward out of the camera connector, then curve rearward into the window. Do not fold it.
5. **Mount the camera.** Place the camera on its four 6 mm posts with the connector at the bottom. Fit four M2×14 from the front. Behind the plate, hold each M2 nut with pliers or a fingertip and snug the screw (with camera nut pockets added, press the nuts in first and it is one-handed). Do not overtighten: the posts are PLA.
6. **Fit the OLED.** Press four M2 nuts into the rear pockets and tape over them. Plug the four jumpers onto the header pins first; the lead-exit window is open at the bottom, so the housings drop straight in. Set the OLED on its 3 mm posts with the header at the bottom, then fit four M2×10 from the front, snug only. Check that the screw heads do not touch the glass.
7. **Place the head.** Set the head between the uprights first (with the interference boss, spread the uprights gently by about 1.5 mm each) and line up the bores. The bolts cannot go in beforehand, because their protruding ends would hit the uprights.
8. **Insert the pivot bolts.** From the space between the ears, angle each M4×20 (with a washer, as modeled) in and push it outward through the ear and the upright. The 44 mm gap between the ears is enough for a 22.6 mm bolt. Keep the ribbon pushed toward the front. With the hex-pocket change, seat each hex head in its pocket instead.
9. **Fit washers and nylon-insert nuts outside.** As modeled: hold the bolt head with the 2.5 mm key from inside, between the ears, and turn the nut with the 7 mm wrench until the head holds its angle and still turns with a two-finger pinch. With the hex pocket: one wrench, no key. With the boss: stop when the nut touches the washer, then go a quarter turn more. Turn both sides equally.
10. **Connect the ribbon to the Pi.** Lift the camera connector latch on the Pi (between the micro HDMI and audio jack), insert the cable with its contacts facing the micro HDMI ports, and close the latch. Lay the extra length in one gentle loop over the USB end of the board, not over the processor, with a gradual twist to cover the 16.5 mm sideways offset.
11. **Connect the OLED jumpers** to GPIO pins 1, 3, 5 and 9, keeping about 40 mm of slack below the head.
12. **Sweep the tilt.** Move slowly from 0 to 60 degrees while watching the window lip, the loop and the jumpers. Nothing should pull tight or rub. Then set the working angle (about 35 to 45 degrees for a face 1 to 2 feet away).
13. **Re-check after a week.** Re-snug the M2 screws and, if you use plain bolt preload, the pivot nuts.

**Maintenance.** The microSD card comes out from below through the front notch without removing anything. The GPIO header and every Pi port stay open. To take the camera off, remove its four screws, then unplug the ribbon at the Pi and pull it back through the window. Nothing becomes inaccessible.

## 7. Five highest-value improvements

Ranked by impact for the effort. All five are edits to the head only, so the base stays as printed.

| Rank | Improvement | Impact | Difficulty | Why it ranks here |
| --- | --- | --- | --- | --- |
| 1 | Spring preload from the uprights: a 1.6 mm × ø16 mm boss on each ear’s outer face (issue H1, option A) | High | Low: two short extrusions | Turns the hinge into a set-and-forget friction joint with no added parts. The bosses also give a defined friction ring at the pivot instead of scattered contact down the ear faces. |
| 2 | Hex pocket for an M4 hex-head bolt on each ear’s inner face (M2) | High for assembly | Low | Removes the inside hex key and the risk of scraping the ribbon. Adjusting becomes a one-wrench job from the outside. |
| 3 | Camera nut pockets (M4) | Medium | Very low: copy the OLED feature | Makes all eight M2 joints work the same way, one-handed. |
| 4 | 1.5 mm radii on the rear edges of the ribbon window (M3) | Medium for cable life | Very low | The only sharp edge the cable can reach. Printable on the upward-facing lower lip. |
| 5 | Print settings: 8 mm brim, seam position Back, slower outer wall on the upper half (M1, L1) | Medium for first-print success | None: slicer settings | Addresses the slicer’s stability warning and keeps seams off the mating faces. |

Worth considering next, but not for this prototype: extending the deck forward by 15 mm when the base is reprinted (fixes the tipping margin), printed end stops at about -5 and 65 degrees, and a small ribbon clip just above the window. Compactness: the head could lose about 5 mm of height (4.5 mm of margin above the camera, 3.6 mm below the OLED), but the 13 mm between camera and OLED is the ribbon’s bend space and should stay. The face layout, with the OLED below the camera and rounded top corners, already reads as friendly. Narrowing the head below 56 mm would only crowd the bolt heads, so I would not.

## 8. First-prototype validation plan

Three small coupons answer the open questions for about 15 g of PLA and under an hour of printing, before the full head. Cut each from the head in Bambu Studio (cut tool, or a negative part to trim) so the geometry is exactly the production geometry.

| Step | Coupon or test | How to make it | Pass criteria | Answers |
| --- | --- | --- | --- | --- |
| 0 | Calipers on the OLED | No print | Hole centers within 0.3 mm of 23.5 × 23.8; holes at least 2.05 mm; header spacer 2.5 mm or less | H2 |
| 1 | Hole and post gauge | The head trimmed to the band from Z 40 to 60 (lower OLED posts and pockets) plus Z 88 to 110 (camera posts), printed upright, about 20 min | M2 screws pass freely; nuts press in and do not spin; both boards seat flat on all four posts; screw heads clear the OLED glass | H2, M4, L2 |
| 2 | First 15 mm of the head | Cut at print height 15 mm, with the brim you intend to use, about 10 min | No corner lift, clean 6.5 mm bridge at the lead exit, no elephant’s foot on the ear feet | M1 |
| 3 | Hinge coupon | The two ears cut at Z 60 to 84 plus a 4 mm strip of plate between them, and the base cut at deck level plus uprights (or reuse the printed base) | Holds a 40 g weight 13 mm ahead of the pivot at 0 and 45 degrees; turns with a two-finger pinch; same feel after 48 h parked at 45 degrees | H1 |
| 4 | Full head and dry assembly | Full print | Assembly per section 6 with no forcing; ribbon passes the full 0 to 60 degree sweep without rubbing the window lip | M2, M3, M6 |
| 5 | One-week soak | Robot on the desk in normal use | Head angle drifts less than 2 degrees; no screws loosen; Pi stays below throttling temperature (check with vcgencmd measure\_temp) | H1, L6 |

Record each coupon’s measured hole sizes. A 2.5 mm hole that prints at 2.35 mm tells you the real shrink of your printer and filament, so the next revision can be sized from data.

## 9. Open questions and caliper measurements

Each item names the conclusion it could change.

1. **OLED hole centers, both axes, and hole diameter.** Decides H2. Measure edge to edge of opposite holes and subtract one hole diameter.
2. **OLED header: which side the black spacer is on, and how tall.** If the spacer is on the back and taller than 3.0 mm, the OLED posts must grow. Also confirms the pins point rearward into the lead-exit window, as modeled.
3. **OLED glass position relative to the holes.** Confirms the 0.37 mm screw-head clearance in L2.
4. **AI Camera board thickness and the height of the tallest part on its back.** The model assumes 1.0 mm and 2.75 mm. Anything above 5 mm on the back would contact the plate face.
5. **Ribbon contact orientation at each end, and actual cable length.** Decides whether the path needs a 180 degree twist and how long the service loop is.
6. **Mass of the assembled head on a kitchen scale.** My 39 g is an estimate, and the gravity-torque and tipping figures scale with it.
7. **Real friction feel from coupon 3.** My 0.3 friction coefficient is a textbook value. Printed layer ridges can make it 0.2 to 0.5.
8. **Pi 4B board thickness.** I could not confirm it from the drawing text. It only affects the screw stack, and M2.5×16 works for 1.4 to 1.6 mm.
9. **Whether the H3C moves its bed in X or Y.** If it does, the print-stability risk in M1 rises and an 8 mm brim becomes mandatory.

## 10. Would I print it as it stands?

Yes, as a fit-check prototype, once the OLED holes measure within 0.3 mm of 23.5 × 23.8. The head is about an hour and 25 g of PLA. The geometry is clean, support-free and collision-free, and the fastener lengths are right, so a print teaches more than another round of CAD.

I would not treat this version as the final one. The hinge, as designed, holds by bolt preload alone, which will feel too tight on day one and loose a week later. Assembling it means reaching a hex key in beside the ribbon. Both fixes, the interference bosses and the bolt-head pockets, are small edits to the head only. I would make them, plus the camera nut pockets and the window radii, in the second print, guided by what coupon 3 shows about the friction.

## Files inspected, methods and sources

**Inspected (read-only copies; nothing in your folder was changed and nothing was sent to a printer):**

- Side/Head.stl and Side/Head.step: sectioned at 20+ heights, overhang analysis on every triangle, hole sizes measured.
- Side/Camera-Buddy.step: both solids. The base solid is identical to Print/Base.stl and CAD/Base.step (47,999.8 mm³, same bounds). The head is posed at 38 degrees.
- Print/Base.stl: Pi pattern, bores, nut pockets, uprights and pivot bores measured.
- Side/Head-H3C.3mf and Camera-Buddy-H3C.3mf: print settings read (Bambu Lab H3C profile, 0.20 mm, 4 walls, 18% gyroid, supports off, 6 mm outer brim, elephant’s foot compensation 0.15 mm, seam Aligned, textured PEI).
- Fusion-source.txt from Camera-Buddy-Review.zip: every dimension cross-checked against the meshes, which agree.
- Front-and-back.png: matches the geometry.

**Not inspected:** Camera-Buddy-Upright.f3d. It is a Fusion archive, and opening it would have meant running Fusion on your files. Its reference electronics are known only through the source script. I did not run Bambu Studio, so the toolpaths come from PrusaSlicer.

**Methods:** Python with trimesh and manifold3d for sections, overhangs and the motion sweep (head rotated in 10 degree steps from -30 to +90 against the base, checking intersection volume and minimum gap); OpenCascade for the STEP files; PrusaSlicer for toolpaths.

**Sources:**

- [Raspberry Pi AI Camera product brief (distributor copy)](https://static.rapidonline.com/pdf/77-9998_v1.pdf): 25 × 24 × 11.9 mm, 4.74 mm focal length, 66 × 52.3 degree field of view, 200 mm cable, drawing figures. The drawing’s figures are unlabeled in the text, so the hole mapping is my reading.
- [Raspberry Pi AI Camera product page](https://raspberrypi.com/products/ai-camera/)
- [Raspberry Pi 4 mechanical drawing](https://datasheets.raspberrypi.com/rpi4/raspberry-pi-4-mechanical-drawing.pdf): no readable text came through, so the pattern is confirmed by the [Pi 5 drawing](https://static.rapidonline.com/pdf/75-1308.pdf) (same 85 × 56 board and 58 × 49 pattern, ø2.7 holes, 3.5 mm offsets) and the [DigiKey mounting guide](https://forum.digikey.com/t/how-to-mount-your-raspberry-pi-4-b/44759).
- [Golden Morning GME12864-11 specification](https://goldenmorninglcd.com/wp-content/uploads/2024/05/GME12864-11.pdf): 27.50 × 27.80 × 3.50 mm module, 1.20 mm board, 2.54 mm pitch, pin order GND, VDD, SCK, SDA. Version 0, 2014. Only the text was readable, not the drawing graphic.
- The Amazon listing could not be read (the site blocks automated reading), so the V3.2 board marking comes from your description.

**Does the GME drawing match your board?** Partly. Same family name, same outline and pin order, so the outline is safe to use. Your board says “GME12864-11-12-13 V3.2”, a shared board for three variants that is several revisions newer than the drawing, and I could not see the drawing’s hole positions. Treat the hole pattern as unconfirmed until measured.
