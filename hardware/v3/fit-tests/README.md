# Camera Buddy V3 fit test pieces

> **Out of date (December 29):** these pieces were made before the redesign. The bearing seat test was made for the earlier Triangle 3C bearing (the model now uses an HSTECH 3 inch bearing, holes 58.5 mm apart), the servo seat and servo board tests were for the old deck and body (the frame replaced them), and the visor and camera keeper here are the old ones: the current visor is screwed on from the front and has no keeper. The nut and hole test is still useful. Try the real bearing on the printed foot top instead of the bearing seat test.

_Dec 23, 2026_

Print these six small pieces once the parts arrive, before any big part. Together they take about 40 g of PLA and under 2 hours, and they test every fit that a big print depends on. The files are in this folder: `fit-test-pieces.3mf` holds the first four pieces, and `visor.3mf` and `keeper.3mf` are the real parts.

## The six pieces

Measure the bought part first with calipers, then try it in the print. If a measurement differs from the model’s figure, or a fit is too tight or too loose, change the model before printing the big part it belongs to.

| Piece and file | Checks | Measure first | Passes when |
| --- | --- | --- | --- |
| Bearing seat and horn test (fit-test-pieces.3mf) | The foot’s bearing seat, its 4 screw holes, and the pan horn pocket | Bearing: 76.2 mm square, holes 65.1 mm apart, 33.3 mm centre hole, bottom plate 1.2 mm thick. Horn arms: 21 mm end to end, 5 mm wide | The bearing drops flat into the seat, all 4 M3 screws pass, the post passes the centre hole without rubbing, and the horn drops into the cross with a little play but no slip |
| Servo seat test (fit-test-pieces.3mf) | The deck’s pan servo opening, tab holes and M2 nut pockets | MG90S case 12.2 x 22.8 mm; tab holes 29.7 mm apart | The servo drops through with a little play, and an M2 x 6 goes through each tab into its nut |
| Nut and hole test (fit-test-pieces.3mf) | Left to right: M2 nut pocket, M2.5 nut slot, M3 nut pocket, round stud nut pocket, each over its screw hole | Nothing; just use the kit’s nuts | Each nut presses in with a fingertip or a light tap, stays in when turned over, and each screw passes its hole |
| Servo board hole test (fit-test-pieces.3mf) | The body’s 4 servo board bosses | Board holes 55.9 x 19.05 mm apart (Adafruit 815 layout; copies can differ) | All 4 board holes sit over the bosses and an M2.5 screw passes each |
| Visor (visor.3mf, the real part) | The 6.35 mm lens window, the camera stops and the screen slot | Camera: the round lens barrel should be about 5.75 mm across and stand about 3.1 mm proud of the square housing (Raspberry Pi’s drawing) | The board meets the two stops, the lens barrel sits centred in the window with its front flush with the face, and the screen slides down its slot |
| Camera keeper (keeper.3mf, the real part) | Holding the camera board against its stops | Nothing extra | The camera can’t wobble once the keeper is in |

Print them all flat side down in PLA with no supports, as the files lay them out. The visor and keeper are the real parts, so if they pass, keep them for the build.

![The fit test pieces laid out on the print bed](fit-test-pieces.png)
