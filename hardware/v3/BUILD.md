# Camera Buddy version 3: build guide

> **Status: not built yet.** All the parts arrived on December 27 and printing has started, but nothing has been assembled. These steps come from the 3D model, where every step was checked for fit and collisions, but they have not been tried with real parts. Have someone qualified check the design before you build or use it.

This guide is generated from the **Build it** tab of the version 3 model (`model-source/build_it.tab`). The modules themselves (Pi, camera, servo board and so on) are in the [parts list](parts-list.md); below are the extra supplies, tools and the step-by-step assembly.

## Extra supplies

| Item | How many | Note |
|---|---|---|
| Raspberry Pi 15 W USB-C power supply (5.1 V 3 A), for the Pi through the splitter | 1 |  |
| 5 V 3 A wall adapter with a 5.5 x 2.1 mm barrel plug, for the servos | 1 |  |
| Right-angle USB-C to USB-C data cable, 15 to 20 cm, splitter to Pi | 1 |  |
| USB-C data cable from the splitter to your PC | 1 |  |
| Pre-crimped 4-pin 2.0 mm (PH) lead for the sound card's speaker socket | 1 |  |
| 2-pin 2.0 mm (PH) socket lead for the speaker's plug | 1 |  |
| Female-to-female jumper wires, 30 cm | 17 | 4 from the Pi to the servo board, 4 from the Pi to the screen, 3 for the radar, 3 for the touch sensor, and 3 for the light ring with one end cut off |
| Spare MG90S servos (copies vary in strength; swap in a spare for any that fails the bench check) | 2 |  |
| 22 AWG stranded hookup wire, red and black, about 15 cm of each | 2 | servo power socket to the servo board's terminal; thin jumpers clamp poorly and can make the servos twitch |
| M8 large flat washers for the foot (DIN 9021), 24 mm across and 2 mm thick, about 200 g | 33 |  |
| 128 mm cork or rubber disc for under the foot | 1 |  |
| M3 flat washers, 7 mm across, for the bearing's screws | 8 | many M3 screw kits include them |
| 1 mm double-sided foam tape (splitter, power socket, sound card, radar, touch sensor, washers, light ring and its connectors) |  |  |
| Superglue (visor, a drop for any loose nut) |  |  |
| PETG filament for the deck and body, PLA for the rest, translucent PLA for the cap |  |  |

## Screws, nuts and washers

Every screw, nut and washer is drawn in the model and placed in its own step. In total:

| Item | How many |
|---|---|
| M3 button-head hex screws, x 6 | 8 |
| M3 button-head hex screws, x 8 | 6 |
| M3 button-head hex screws, x 10 | 3 |
| M3 button-head hex screws, x 16 | 5 |
| M3 hex nuts | 21 |
| M3 nylon-insert lock nut (left pivot) | 1 |
| M3 wave washer (left pivot) | 1 |
| M2.5 button-head hex screws, x 6 | 4 |
| M2.5 button-head hex screws, x 10 | 4 |
| M2.5 hex nuts | 8 |
| M2 button-head hex screws, x 6 | 7 |
| M2 button-head hex screws, x 16 | 2 |
| M2 hex nuts | 9 |

## Tools

- Hex keys for button heads: 1.3 mm (M2), 1.5 mm (M2.5) and 2 mm (M3, one of them long, for the foot). Cap heads need 1.5, 2 and 2.5 mm
- Needle-nose pliers or tweezers for placing nuts
- 5.5 mm wrench or pliers (left pivot nut)
- Wire stripper for the 22-gauge wire, the light ring's leads and the three cut jumpers
- Small flat screwdriver for the screw terminals, small Phillips for the servo horn screws
- 2.2, 2.7 and 3.4 mm drill bits, to clean holes by hand
- Multimeter
- Calipers or a ruler

## Before you start

1. **Measure the bearing first.** The model uses 58.5 mm between neighboring screw holes, measured from a photo of this bearing beside a ruler, and 71.1 mm plates. The plates' 4.8 mm holes give each M3 screw some play, so anything from 57.5 to 59.5 mm fits. Check it for real with the printed foot top: push four M3 screws through the plate and into the foot's holes. All four should drop in by hand. If they don't, change Bearing hole spacing in the bearing's file before printing the deck. The bearing's 8 screws must have low, rounded button heads (1.65 mm tall). Tall cylinder-shaped cap heads (3 mm) on both plates hit each other as Buddy turns. Everywhere else, cap heads fit too.
2. **Measure the bought parts.** Check these against the model before printing the body: servo board holes 55.88 x 19.05 mm apart (matches Adafruit's model); sound card 53 x 23.5 x 14.6 mm without its plug; the right-angle USB adapter about 29 mm along its own plug and no more than 15 mm along the card's plug; the extension's socket end no longer than 31 mm and no more than 9 x 16 mm across, and its right-angle plug end no more than 15 mm out of the Pi's port; speaker 70 x 31 x 16 mm with screw holes 24 x 63 mm apart; touch board no bigger than 24 x 24 mm, its pins on the side away from the touch pad; light ring 47 to 49 mm across, about 3.2 mm thick, its leads at least 60 mm long; servo power socket adapter about 25 x 15 x 15 mm; bearing plates about 1.2 mm thick; lever connectors 39.4 x 13.4 x 14.7 mm; servo horn arms 10.5 mm long; splitter board 25 x 30 mm, its USB and PWR sockets together on one 30 mm side, 15 mm apart, and RPI4 in the middle of the other. If one differs, change the model first.
3. **Print the fit tests first.** Bambu Lab H3C, 0.4 mm nozzle, profile 0.20mm Standard, textured plate, supports off, everything in PLA. Print the visor and camera keeper (dark) and the tilt servo holder first. The screen and camera should slide into the visor by hand, with the camera's round lens barrel through the small round window, its front flush with the face, and only the lens showing. M2 nuts should press into the holder's hex pockets with your thumb. If nuts fall out, add a drop of superglue to the pocket rim; if they won't go in, change the pocket size in the model, don't scale the whole print. Also check that your servo horns' arms are 10.5 mm long before printing the right arm.
4. **Print the other parts.** Same printer settings, and each part is already turned onto its bed side. Safe to print once the fit tests pass: the head, both arms, the foot tray, the foot top and the light ring carrier in PLA, and the cap in translucent PLA. Wait with these: the body until the boards, the speaker, the USB pieces and the servo power socket are checked, and the deck until those, the splitter and the bearing's screws in the printed foot top are checked. The body doesn't need the splitter: its back window has room to spare, and the deck takes up any difference. Deck and body are PETG, because they sit over the warm Pi. Walls and infill differ by part and are set in the print file. Turn on a 5 mm outer brim for the head and the body. The body prints upside down on its roof, so the ribs and bosses inside it grow straight up.
5. **Center both servos.** With the servo board on the bench (5 V on its power terminal, bus to the Pi) send both servos to the middle of their travel and leave them there until their horns are on. Strength check for each servo: tape a lolly stick to a horn and hang 160 g (about 29 US quarters in a bag) 5 cm from the shaft. It must lift it from level and hold it for 30 seconds without buzzing hard or getting hot; use a spare for any that can't. If an M2 screw won't pass a servo tab, open the tab hole with a 2.2 mm bit.
6. **Label the wires.** Tag each jumper end with masking tape: the Pi pin number, or SCREEN, RADAR, RING, POWER. There is nothing to solder.

## Assembly

Steps that connect cables are marked *(wiring)*. In the model, each step also shows the parts moving into place.

1. **Set the foot tray down.**
2. **Lay the washers in the tray.** 33 steel washers, 24 mm across: three layers of 11 round the ring. Dry-fit them first. Stick a few short strips of foam tape on the top layer so they can't rattle.
3. **Press nuts into the foot top.** Turn the foot top upside down and press 8 M3 nuts into the hex pockets underneath: 4 in the inner pockets and 4 in the corner pockets.
4. **Set the foot top on the tray.** Right way up, cable notch at the back, its 4 inner holes over the tray's 4 counterbored holes.
5. **Screw the tray on from below.** Hold the two together and turn them over. Four M3 x 8 up through the tray into the nuts, with the 2 mm hex key.
6. **Stick on the desk pad.** The 128 mm cork or rubber disc stops the robot sliding. Punch 7 mm holes over the 4 screw heads if you want to reach them without peeling it.
7. **Turn the foot over.**
8. **Drop a horn into the pedestal.** One of the servo's cross horns, spline socket up, in the 5 mm deep cross-shaped pocket in the middle of the foot. Once the deck is on, the horn floats above the pocket floor (about 2.5 mm, less if your servo's shaft is longer), so the bearing carries the weight.
9. **Press the deck's nuts in.** From above: four M3 nuts into the hex pockets round the middle, each with a tiny drop of superglue on its rim, and an M3 nut into the slot in each of the three side blocks. Push an M2.5 nut into the side slot near the top of each Pi post. From below: two M2 nuts into the slots beside the servo opening, flats against the slot's sides.
10. **Screw the bearing under the deck.** Deck upside down. Turn the bearing's plates 45 degrees apart, so the holes of the plate against the deck are clear of the other plate. Put an M3 washer on each of four M3 x 6 button-head screws (the plate's holes are wide, so the heads need it) and drive them through that plate, up into the nuts, with the 2 mm hex key.
11. **Load the foot's four screws.** Hold the deck right side up. Turn the bearing's lower plate 45 degrees, until two of its holes sit under the two round holes at the deck's left and right. Put a washer on each M3 x 6 button-head screw, then drop one through each round hole, so it hangs in the lower plate with its tip down. Turn the lower plate 90 degrees and drop in the last two, then turn it straight. All four screws are now trapped between the plates. Keep the deck right side up from here. (The animation shows the lower plate on its own, so you can see its screws.)
12. **Screw the pan servo to the deck.** Servo still centered. Shaft down through the deck's opening, two M2 x 6 through its tabs and the short slots into the nuts underneath (the slots take any MG90S tab spacing from 27.6 to 29.7 mm), left one turn loose so the servo can shift a little. Leave its lead loose for now.
13. **Stick the splitter between its rails.** On two layers of 1 mm foam tape, so nothing metal under the board can touch the screw and nut below it. Its RPI4 socket faces the front and the other two face the back: seen from behind, USB is on the left and PWR on the right. Push it against the two stops at the front. Plug the right-angle USB-C cable into its RPI4 socket.
14. **Stick the servo power socket on its pad.** Strip 6 mm off each end of the two 22 AWG wires and twist the strands tight. Screw one end of each into its terminal first (red to +, black to -), and tug each wire to check it holds. Then stick it on the pad at the left on foam tape, the barrel socket facing out to the left with its face flush with the pad's edge.
15. **Lower the deck onto the foot.** Splitter at the back. Guide the servo's shaft into the horn, and set the bearing's lower plate in the foot's square seat. The four loose screws drop into the foot's holes.
16. **Tighten the foot's four screws.** Turn the deck 45 degrees by hand, slowly. Reach down through the deck's two round holes with the 2 mm hex key and tighten the two screws under them. Turn the deck 90 degrees the other way for the last two. Then turn the deck slowly to each side and back to straight ahead, so the servo lines itself up, and tighten its two tab screws.
17. **Screw the Pi onto its posts.** *(wiring)* Four M2.5 x 6 into the nuts in the posts. Plug in the USB-C cable from the splitter.
18. **Plug the USB extension into the Pi.** Its right-angle plug into the lower port of the Pi's USB 2 pair (the pair nearest the front), cable pointing up. The socket end stays loose until the body is ready.
19. **Press nuts into the body's roof.** Body upside down: press four M3 nuts into the hex pockets at the ends of the four arm bosses, and slide an M2 nut into the side slot of each of the three servo board bosses.
20. **Stick the sound card to the front wall.** Body upside down. Three layers of 1 mm foam tape on the card's plain side (the one without the label), keeping clear of the microphone end. Plug the 4-pin speaker lead into the socket on the label side first. Slide it in between the front wall and the two ribs, label side to the back, microphone end to the left, until its long edge rests on the two small pads under the roof, and press it onto the wall. The opening in that end faces the small holes in the body's front corner, so keep tape and wires out of the gap. Push the right-angle USB adapter onto its plug so the adapter's plug points to the back (use whichever of the up and down adapters does that).
21. **Stick the radar behind the front right.** Plug three jumpers onto its header first. Foam tape on the two ribs, antenna side forward, the long edge with the header toward the middle of the body.
22. **Screw the speaker into the body.** Grille side forward, ears on the four posts behind the grille. Four M2.5 x 10 from the front face, through the posts and ears; hold an M2.5 nut behind each ear with needle-nose pliers and tighten from the front. Do the two upper ears first: their nuts sit only 1 to 2 mm below the sound card and the radar, so grip each nut by its side flats, not its top and bottom.
23. **Screw the servo board under the roof.** Still upside down, front toward you. Parts side facing you, servo headers toward the front, power terminal toward the back. Three M2 x 6 through its corner holes into the nuts in the bosses (wider heads would sit on the parts beside them). The end with the six sideways pins goes to the right, over the middle of the body; the end with bare holes goes to the left wall. The back-left hole, under the left arm's boss, stays empty.
24. **Join the speaker's wires.** *(wiring)* Still upside down. Plug the speaker into its 2-pin lead. Strip 10 mm off both leads' loose ends and join them in one lever connector: the 4-pin lead's wires go in one end, the 2-pin lead's in the other, red opposite red. Each wire joins only the one straight across from it. Use the two wires that go to the pins marked VOLP (red side) and VOLN (black side) on the card's label. Tape off the other two, VORP and VORN, each on its own, and never join them to anything. Go by the label, not the lead's colors. Tug each wire, then stick the connector under the roof behind the sound card on foam tape, levers facing you.
25. **Slide the screen into the visor.** Plug the four screen jumpers onto its pins first. Glass out and pins at the bottom, down the slot from above until it sits on the shallow floor.
26. **Slide the camera in above it.** *(wiring)* Plug the ribbon into the camera first. Lower it between the rails, lens forward, until the board sits on the two feet, then push it forward until the board meets the two stops and the round lens barrel passes through the small window, its front flush with the face. Slide the keeper down the grooves behind it until it stops, tab up.
27. **Glue the visor into the head.** With the screen and camera in it, lower the visor in through the head's open top, then push it forward into the face opening until its face is level with the head's. Glue it from inside along the plate's edge.
28. **Screw the tilt servo to its holder.** On the bench, where you can reach both screws. Press two M2 nuts into the slot-shaped pockets on the holder's outer face, flats against the pocket's sides. Servo still centered: drop its case into the U, tabs against the plate, and fit two M2 x 6 through the tabs into the nuts.
29. **Drop the holder into the head.** Drop an M3 nut into the pocket on top of each of the two floor bosses. Lower the holder in through the open top, slide it right so the servo's shaft pokes out through the right wall, and fit two M3 x 8 straight down through its foot into the nuts.
30. **Fit the tilt horn.** Servo still centered: press a cross horn onto the shaft outside the right wall with its arms square to the head, and fit the horn screw.
31. **Fit the left arm's pivot.** M3 x 16 button-head screw through the arm and the head, a wave washer between them, and the nylon-insert nut inside the head. Tighten the nut only until the head stops flopping sideways, then stop: snug, not tight. A tight pivot can take all of the tilt servo's strength.
32. **Tape the touch sensor in the cap.** Push three female-to-female jumpers onto its pins first. 1 mm foam tape on the side with the touch pad, pad against the cap under the round dish, pins pointing down into the head.
33. **Prepare the light ring.** Find the ring's input lead: it is the one soldered at the pads marked DI or DIN on the ring's back. Go by the marks beside the pads (5V, GND, DI), not the wire colors, and label each wire. Cut the plug off that lead, leaving its wires about 5 cm long. Cut the other lead to about 1 cm, each wire a little shorter than the next, and cover the ends with tape so they can't touch. Then lay the ring in the carrier's cup, lights up, input lead through the opening on the left, on three short strips of 1 mm foam tape.
34. **Join the ring's wires.** *(wiring)* Take three female-to-female jumpers and cut the plug off one end of each: their plastic ends are too long for the space. Strip 10 mm off those ends and off the ring's three input wires, and twist the strands tight. Use two lever connectors: ring wires in the top, jumpers in the bottom, 5 V and ground in one connector and signal in the other. Each wire joins only the one straight across from it. Close the levers and tug each wire. Label the jumpers RING 5V, RING GND and RING SIGNAL. Put foam tape between the two connectors and stick them upright on the head's left wall, in front of the pivot. Leave the back wall empty: a small signal converter can go there later if the lights flicker.
35. **Set the carrier in the head.** Slide an M2 nut into the side slot near the top of each of the two corner columns. Pass every head wire and the ribbon down through the slot in the head's chin. Set the carrier into the head's rim and hold it with a piece of tape. The cap stays off until the lights have been tested.
36. **Screw the head onto the body.** Feed the head's wires down through the slot in the body's roof. Screw the left arm's foot to the roof with two M3 x 16 into the nuts under the roof.
37. **Slide the right arm onto the horn.** Head level and servo centered. Slide the arm on so the horn drops into its pocket (the horn screw sits in the arm's 5.5 mm hole), then screw its foot down with two M3 x 16.
38. **Connect everything.** *(wiring)* Hold the body upright just above the deck. Ribbon into the Pi's camera socket (one 90 degree twist above it). Tilt servo onto servo board channel 1 and the pan servo onto channel 0, brown wire to the edge marked GND. Screen straight to the Pi: VCC to pin 17, SDA to pin 15, SCL to pin 16, GND to pin 20. Four jumpers from the Pi to the servo board's six sideways pins: Pi pin 1 to VCC, pin 3 to SDA, pin 5 to SCL, pin 6 to GND. Leave OE and V+ empty, and check VCC twice: V+ carries the servos' 5 V. Touch: VCC to Pi pin 7, SIG (also marked OUT or I/O) to pin 11, GND to pin 9. Radar: VCC to pin 4, OUT to pin 13, GND to pin 14. Light ring: RING SIGNAL to Pi pin 19, RING 5V to the V+ pin and RING GND to the GND pin of servo board channel 15, leaving that channel's signal pin empty. The ring's 5 V must come from the servo board, never from the Pi. The two 22 AWG wires from the servo power socket into the servo board's power terminal, red to +. Push the USB extension's socket end onto the sound card's adapter, standing on edge, and lay it back until it stops just in front of the servo board's jumpers; its cable runs under them, over the top of the Pi's USB sockets and down to its plug.
39. **Test before closing.** Plug in the servo supply first, then the Pi's supply and the PC, so the ring has power before it gets a signal. The Pi needs three settings for this wiring: the lines dtoverlay=i2c6 (screen on pins 15 and 16) and gpio=4=op,dh (power for the touch sensor on pin 7) in /boot/firmware/config.txt, and i2c_bus = 6 under [display] in Buddy's settings file. Check the screen, camera, both servos, speaker, microphones, radar and touch. With the cap still off, run desk-body ring on the Pi to test the light ring, at no more than half brightness: all 16 lights should show the same steady color. If none light, check that you used the input lead. If they flicker or show wrong colors, the Pi's 3.3 V signal is too weak for this ring, and a small converter chip on the head's back wall fixes it. Then swing both servos end to end at once with sound playing, and check that the Pi reports no low voltage (vcgencmd get_throttled should say 0x0).
40. **Fit the cap.** Take the tape off the carrier. Lower the cap on, tucking the touch sensor's jumpers down through the middle of the ring, and fit two M2 x 16 down the two pockets in the cap's top, through the carrier, into the nuts, with the 1.3 or 1.5 mm hex key that fits your screws' heads.
41. **Lower the body onto the deck.** Bend every jumper on the Pi's pin header over flat, right at its plug, so they fit in the recess under the roof. Tuck the slack beside the splitter and under the Pi. The body slides down past the splitter's sockets and the power socket; three M3 x 10 through the sides into the nuts in the deck's blocks.
42. **Plug it in.** From behind, the Pi's 5 V 3 A supply goes into the splitter's right socket (PWR), the PC into its left socket (USB), and the servo supply's barrel plug into the socket on the left side. Leave a loose loop of at least 15 cm in each of these three cables behind the robot, so they don't pull on the body as it turns; a right-angle barrel plug helps. Trim both servo centers in software and set the screen rotation to 180.
