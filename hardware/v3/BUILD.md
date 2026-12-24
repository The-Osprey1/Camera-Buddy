# Camera Buddy version 3: build guide

> **Status: not built yet.** Nothing for version 3 has been bought, printed or assembled. These steps come from the 3D model, where every step was checked for fit and collisions, but they have not been tried with real parts. Have someone qualified check the design before you build or use it.

This guide is generated from the **Build it** tab of the version 3 model (`model-source/build_it.tab`). The modules themselves (Pi, camera, servo board and so on) are in the [parts list](parts-list.md); below are the extra supplies, tools and the step-by-step assembly.

## Extra supplies

| Item | How many | Note |
|---|---|---|
| Raspberry Pi 15 W USB-C power supply (5.1 V 3 A), for the Pi through the splitter | 1 |  |
| 5 V 3 A wall adapter with a 5.5 x 2.1 mm barrel plug, for the servos and lights | 1 |  |
| Right-angle USB-C to USB-C data cable, 15 to 20 cm, splitter to Pi | 1 |  |
| USB-C data cable from the splitter to your PC | 1 |  |
| STEMMA QT / Qwiic cable, 200 mm, Adafruit 4401 (Qwiic SHIM to the NeoDriver's right socket) | 1 |  |
| STEMMA QT to female sockets cable, 150 mm, Adafruit 4397 (NeoDriver's left socket to the servo board) | 1 |  |
| Pre-crimped 4-pin 2.0 mm (PH) lead for the sound card's speaker socket | 1 |  |
| 2-pin 2.0 mm (PH) socket lead for the speaker's plug | 1 |  |
| Lever wire connectors, 2-way (joins the two speaker leads) | 2 |  |
| Grove to female jumper cable (touch sensor) | 1 |  |
| Grove to male jumper cable (light ring to NeoDriver) | 1 |  |
| Female-to-female jumper wires, 30 cm | 7 | 4 for the screen, 3 for the radar |
| Male-to-female jumper wires, 20 cm | 8 | 3 to lengthen the ring's cable, 3 to lengthen the touch cable, 2 for the NeoDriver's power |
| Spare MG90S servos (copies vary in strength; swap in a spare for any that fails the bench check) | 2 |  |
| 22 AWG stranded hookup wire, red and black, about 15 cm of each | 2 | servo power socket to the servo board's terminal; thin jumpers clamp poorly and can make the servos twitch |
| M3 button-head hex screws, x 6 (bearing to foot) | 4 |  |
| M3 button-head hex screws, x 8 (tray to foot top, servo holder) | 6 |  |
| M3 button-head hex screws, x 10 (bearing studs, body sides) | 7 |  |
| M3 button-head hex screws, x 16 (arm feet) | 4 |  |
| M3 hex nuts | 25 |  |
| M3 large washers, DIN 9021 (on the studs over the deck) | 4 |  |
| Left pivot: M3 x 16 button-head screw, M3 nylon-insert lock nut and M3 wave washer | 1 |  |
| M2.5 button-head hex screws, x 6 (Pi, servo board) | 7 |  |
| M2.5 button-head hex screws, x 10 (speaker) | 4 |  |
| M2.5 hex nuts | 11 |  |
| M2 button-head hex screws, x 6 (both servos' tabs) | 4 |  |
| M2 button-head hex screws, x 8 (NeoDriver) | 2 |  |
| M2 button-head hex screws, x 16 (cap) | 2 |  |
| M2 hex nuts | 8 |  |
| Steel washers for the foot, 24 mm across, about 250 g | 33 |  |
| 128 mm cork or rubber disc for under the foot | 1 |  |
| 1 mm double-sided foam tape (splitter, power socket, sound card, radar, touch sensor, washers) |  |  |
| Superglue (visor, a drop for any loose nut) |  |  |
| PETG filament for the deck and body, PLA for the rest, translucent PLA for the cap |  |  |

## Tools

- Hex keys: 1.3 or 1.5 mm (M2), 1.5 mm (M2.5) and 2 mm (M3 button heads); a long 2 mm key for the foot
- Needle-nose pliers or tweezers for placing nuts
- 5.5 mm nut driver or socket (stud nuts)
- Wire stripper for the 22 AWG wire
- Small flat screwdriver for the screw terminals, small Phillips for the servo horn screws
- 2.2, 2.7 and 3.4 mm drill bits, to clean holes by hand
- Multimeter
- Calipers or a ruler

## Before you start

1. **Measure the bought parts.** Check these against the model before printing the body: servo board holes 55.88 x 19.05 mm apart (matches Adafruit's model); sound card 53 x 23.5 x 14.6 mm; the right-angle USB adapter about 29 mm along its own plug and no more than 15 mm along the card's plug; the extension's socket end no longer than 31 mm and no more than 9 x 16 mm across, and its right-angle plug end no more than 15 mm out of the Pi's port; light ring about 59 mm across with a 42 mm hole; servo power socket adapter about 25 x 15 x 15 mm; bearing plate 1.2 mm thick; servo horn arms 10.5 mm long. If one differs, change the model first.
2. **Print the fit tests first.** Print the visor, the light ring carrier and the tilt servo holder (about 2 hours). The screen and camera should slide into the visor by hand, with the camera's round lens barrel through the small round window, its front flush with the face, and only the lens showing. The ring should drop into its pocket with its plug in the notch, and M2 nuts should press into the holder's hex pockets with your thumb. If nuts fall out, add a drop of superglue to the pocket rim; if they won't go in, scale only that pocket, not the whole print.
3. **Print the other parts.** 0.4 mm nozzle, 0.2 mm layers, no supports; each part is already turned onto its bed side. Deck and body in PETG because they sit over the warm Pi, the cap in translucent PLA, the rest in PLA. 3 walls, 15% gyroid infill, an 8 mm brim on the body and head, bridge cooling on. The body prints upside down on its roof, so the ribs and bosses inside it grow straight up.
4. **Center both servos.** With the servo board on the bench (5 V on its power terminal, bus to the Pi) send both servos to the middle of their travel and leave them there until their horns are on. Strength check for each servo: tape a lolly stick to a horn and hang 160 g (about 29 US quarters in a bag) 5 cm from the shaft. It must lift it from level and hold it for 30 seconds without buzzing hard or getting hot; use a spare for any that can't. If an M2 screw won't pass a servo tab, open the tab hole with a 2.2 mm bit.
5. **Label the wires.** Tag each jumper end with masking tape: the Pi pin number, or SCREEN, RADAR, POWER. There is nothing to solder.

## Assembly

Steps that connect cables are marked *(wiring)*. In the model, each step also shows the parts moving into place.

1. **Set the foot tray down.**
2. **Lay the washers in the tray.** 33 steel washers, 24 mm across: three layers of 11 round the ring. Dry-fit them first. Stick a few short strips of foam tape on the top layer so they can't rattle.
3. **Press nuts into the foot top.** Turn the foot top upside down and press 8 M3 nuts into the hex pockets underneath: 4 in the inner pockets and 4 in the corner pockets.
4. **Set the foot top on the tray.** Right way up, cable notch at the back, its 4 inner holes over the tray's 4 counterbored holes.
5. **Screw the tray on from below.** Hold the two together and turn them over. Four M3 x 8 up through the tray into the nuts, with the 2 mm hex key.
6. **Stick on the desk pad.** The 128 mm cork or rubber disc stops the robot sliding. Punch 7 mm holes over the 4 screw heads if you want to reach them without peeling it.
7. **Turn the foot over.**
8. **Fit four studs to the bearing.** Turn the bearing's plates 45 degrees apart. Push four M3 x 10 button-head screws up through the top plate's corner holes from between the plates, and tighten a nut on each from above. Button heads matter here: their heads have to pass each other between the plates.
9. **Screw the bearing into the foot.** Keep the plates 45 degrees apart, set the bearing in the foot's square seat, and drive four M3 x 6 button-head screws through the bottom plate into the nuts under the seat, with the 2 mm hex key.
10. **Drop a horn into the pedestal.** One of the servo's cross horns, spline socket up, in the 5 mm deep cross-shaped pocket inside the bearing's hole. Once the deck is on, the horn floats above the pocket floor (about 2.5 mm, less if your servo's shaft is longer), so the bearing carries the weight.
11. **Press the deck's nuts in.** Turn the deck upside down and press four M2 nuts into its pockets: two in the slots beside the servo opening (flats against the slot's sides) and two in the hex pockets under the NeoDriver's bosses. Push an M2.5 nut into the side slot near the top of each Pi post, and drop an M3 nut into the slot in each of the three side blocks.
12. **Screw the NeoDriver to the deck.** Sockets facing left and right, terminal block at the back. Two M2 x 8 through its corner holes into the nuts underneath.
13. **Screw the pan servo to the deck.** Servo still centered. Shaft down through the deck's opening, two M2 x 6 through its tabs and the short slots into the nuts underneath (the slots take any MG90S tab spacing from 27.6 to 29.7 mm), left one turn loose so the servo can shift a little. Leave its lead loose for now.
14. **Stick the splitter between its rails.** On 1 mm foam tape, its USB and PWR sockets facing the back. Plug the right-angle USB-C cable into its RPI4 socket.
15. **Stick the servo power socket on its pad.** Strip 6 mm off each end of the two 22 AWG wires and twist the strands tight. Screw one end of each into its terminal first (red to +, black to -), and tug each wire to check it holds. Then stick it on the pad at the left on foam tape, the barrel socket facing out to the left with its face flush with the pad's edge.
16. **Lower the deck onto the studs.** Splitter at the back, studs through the deck's corner holes, stud nuts in the round pockets underneath. Turn the deck (the bearing's top plate turns with it) until the servo's shaft drops into the horn. Put a large washer and a nut on each stud and tighten with the 5.5 mm nut driver. Turn the deck slowly by hand to each side and back to straight ahead, so the servo lines itself up with the bearing, then tighten its two tab screws.
17. **Screw the Pi onto its posts.** *(wiring)* Four M2.5 x 6 into the nuts in the posts. Plug in the USB-C cable from the splitter.
18. **Press the Qwiic SHIM onto the Pi's pins.** *(wiring)* Over pins 1 to 6 (the corner pins at the end away from the USB ports), pushed all the way down, its socket turned inward over the Pi. Plug the 200 mm Qwiic cable in and run it down past the Pi's left edge and under the Pi to the NeoDriver's right socket. The pins still stand above it, so jumpers can go on pin 4 later.
19. **Plug the USB extension into the Pi.** Its right-angle plug into the lower port of the Pi's USB 2 pair (the pair nearest the front), cable pointing up. The socket end stays loose until the body is ready.
20. **Press nuts into the body's roof.** Body upside down: press four M3 nuts into the hex pockets at the ends of the four arm bosses, and slide an M2.5 nut into the side slot of each of the three servo board bosses.
21. **Stick the sound card to the front wall.** Body upside down. Two layers of 1 mm foam tape on the card's label side, keeping clear of the microphone end. Plug the 4-pin speaker lead into its end socket first. Slide it in between the front wall and the two ribs, label side forward, microphone end to the left over the small holes, and press it onto the wall. Push the right-angle USB adapter onto its plug so the adapter's plug points to the back (use whichever of the up and down adapters does that).
22. **Stick the radar behind the front right.** Plug three jumpers onto its header first. Foam tape on the two ribs, antenna side forward, header at the bottom (toward the speaker when the body stands up).
23. **Screw the speaker into the body.** Grille side forward, ears on the four posts behind the grille. Four M2.5 x 10 from the front face, through the posts and ears; hold an M2.5 nut behind each ear with needle-nose pliers and tighten from the front. Do the two upper ears first: their nuts sit only about 1 mm below the sound card and the radar, so grip each nut by its side flats, not its top and bottom.
24. **Screw the servo board under the roof.** Still upside down. Parts side facing you, servo headers toward the front, power terminal toward the back. Three M2.5 x 6 through its corner holes into the nuts in the bosses; the back-left hole, under the left arm's boss, stays empty.
25. **Slide the screen into the visor.** Plug the four screen jumpers onto its pins first. Glass out and pins at the bottom, down the slot from above until it sits on the shallow floor.
26. **Slide the camera in above it.** *(wiring)* Plug the ribbon into the camera first. Lower it between the rails, lens forward, until the board sits on the two feet, then push it forward until the board meets the two stops and the round lens barrel passes through the small window, its front flush with the face. Slide the keeper down the grooves behind it until it stops, tab up.
27. **Glue the visor into the head.** With the screen and camera in it, lower the visor in through the head's open top, then push it forward into the face opening until its face is level with the head's. Glue it from inside along the plate's edge.
28. **Screw the tilt servo to its holder.** On the bench, where you can reach both screws. Press two M2 nuts into the slot-shaped pockets on the holder's outer face, flats against the pocket's sides. Servo still centered: drop its case into the U, tabs against the plate, and fit two M2 x 6 through the tabs into the nuts.
29. **Drop the holder into the head.** Drop an M3 nut into the pocket on top of each of the two floor bosses. Lower the holder in through the open top, slide it right so the servo's shaft pokes out through the right wall, and fit two M3 x 8 straight down through its foot into the nuts.
30. **Fit the tilt horn.** Servo still centered: press a cross horn onto the shaft outside the right wall with its arms square to the head, and fit the horn screw.
31. **Fit the left arm's pivot.** M3 x 16 button-head screw through the arm and the head, a wave washer between them, and the nylon-insert nut inside the head. Tighten the nut only until the head stops flopping sideways, then stop: snug, not tight. A tight pivot can take all of the tilt servo's strength.
32. **Drop the light ring into the carrier.** Plug the Grove-to-male-jumper cable into the socket on its underside first. Lights up, socket down through the notch in the carrier.
33. **Tape the touch sensor in the cap.** Plug the Grove-to-female-jumper cable in first. 1 mm foam tape, pad side up, under the round dish.
34. **Close the head.** Slide an M2 nut into the side slot near the top of each of the two corner columns. Pass every head wire and the ribbon down through the slot in the head's chin. Set the carrier into the head's rim and the cap on top, and fit two M2 x 16 down the two pockets in the cap's top, through both, into the nuts, with the 1.3 or 1.5 mm hex key that fits your screws' heads.
35. **Screw the head onto the body.** Feed the head's wires down through the slot in the body's roof. Screw the left arm's foot to the roof with two M3 x 16 into the nuts under the roof.
36. **Slide the right arm onto the horn.** Head level and servo centered. Slide the arm on so the horn drops into its pocket (the horn screw sits in the arm's 5.5 mm hole), then screw its foot down with two M3 x 16.
37. **Connect everything.** *(wiring)* Hold the body upright just above the deck. Ribbon into the Pi's camera socket (one 90 degree twist above it). Tilt servo onto servo board channel 1 and the pan servo onto channel 0, brown wire to the edge marked GND. Screen jumpers onto the servo board's right-hand 6-pin header: VCC, GND, SDA, SCL to the same names on the screen. The 4397 cable from the NeoDriver's left socket, round the front of the pan servo and up the left side, onto the left-hand header: black GND, red VCC, blue SDA, yellow SCL. Two male-to-female jumpers from channel 15's V+ and GND pins to the NeoDriver's 5 V and GND terminals. Lengthen the ring's cable with three male-to-female jumpers and screw them into the NeoDriver's terminal block, matching its labels; run it down the right side behind the Pi's USB ports. Touch: lengthen its cable with three male-to-female jumpers, then VCC to Pi pin 17, SIG to pin 11, GND to pin 9. Radar: VCC to pin 4, OUT to pin 13, GND to pin 14. The two 22 AWG wires from the servo power socket into the servo board's power terminal, red to +. Speaker plug into the 2-pin lead and join both leads with the lever connectors (red to the 4-pin lead's first two pins, see the sound card's wiki for which pair is left). Push the USB extension's socket end onto the sound card's adapter, standing on edge, and lay it back beside the right end of the servo board; its cable runs over the top of the Pi's USB sockets and down to its plug.
38. **Test before closing.** Plug in both supplies and the PC. Check the screen, camera, both servos, ring, speaker, microphones, radar and touch. Then swing both servos end to end at once with the ring bright and sound playing, and check that the Pi reports no low voltage (vcgencmd get_throttled should say 0x0).
39. **Lower the body onto the deck.** Bend every jumper on the Pi's pin header over flat, right at its plug, so they fit in the recess under the roof. Tuck the slack beside the splitter and under the Pi. The body slides down past the splitter's sockets and the power socket; three M3 x 10 through the sides into the nuts in the deck's blocks.
40. **Plug it in.** The Pi's 5 V 3 A supply goes into the splitter's PWR socket, the PC into its USB socket, and the servo supply's barrel plug into the socket on the left side. Leave a loose loop of at least 15 cm in each of these three cables behind the robot, so they don't pull on the body as it turns; a right-angle barrel plug helps. Trim both servo centers in software and set the screen rotation to 180.
