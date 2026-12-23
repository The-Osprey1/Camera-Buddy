# Camera Buddy version 3: are the servos strong enough?

_Dec 23, 2026 · checked against the 3D model; no servo has been tested yet_

## Verdict

The two MG90S servos and the 5 V 3 A supply are strong enough, and the servos are safe to buy, as long as four simple conditions are met. Both axes have about 2 to 6 times the torque they need in normal use. The thin margins come only from things you control: how fast the software moves, how tight the left head pivot is, how stiff the cables are, and two undersized power jumpers.

Torque is given in newton-metres (N·m). 0.1 N·m is about 1 kg·cm, the unit on servo listings. “Realistic” means a typical copy at 70% of the published figure (0.12 N·m), since most MG90S servos sold are not made by Tower Pro.

| Job | Needs, normal use | Needs, worst case | Servo gives (realistic / genuine) | Margin, normal | Verdict |
| --- | --- | --- | --- | --- | --- |
| Pan (turn the body) | 0.02 to 0.06 N·m | 0.11 N·m with stiff short cables and fast moves | 0.12 / 0.18 N·m | 2 to 6 times | Enough, if moves are smoothed and cables are slack |
| Tilt (nod the head) | 0.03 to 0.05 N·m | 0.14 N·m if the left pivot nut is cranked tight | 0.12 / 0.18 N·m | 2.4 to 4 times | Enough, if the pivot is set snug, not tight |
| Power for servos and lights | 2.1 A (light ring capped at half) | 2.6 A (both servos stalled, ring full white) | 3 A adapter | 1.15 to 1.4 times | Enough, but swap the two power jumpers for thicker wire |

The four conditions:

1. **Smooth moves in software.** Ease in and out, and take at least about 0.75 s for a 90 degree turn. Instant jumps make the body overshoot by up to about 12 degrees and can twist the whole robot on a slick desk.
2. **Left head pivot snug, not tight.** Tighten the lock nut only until the head stops flopping sideways. Fully flattening the wave washer can use up the whole tilt servo.
3. **Slack, flexible cables.** Leave a loose loop of at least 15 cm on each of the three cables that leave the turning body, and prefer thin, soft cables and a right-angle barrel plug.
4. **Thicker power links.** Replace the two male-to-male jumper wires between the barrel socket and the servo board’s screw terminal with two short pieces of 22 AWG (or thicker) hookup wire. Still no soldering.

This was checked against the 3D model as of version 1798010069 (Dec 23). Masses, balance and friction are my estimates from the model’s shapes and part weights; servo and light figures are published; nothing here is measured yet. The bench test below turns the key guesses into measurements before you print.

## What an MG90S really delivers

A genuine MG90S gives about 0.18 N·m at 5 V; plan on 0.12 N·m for a typical copy and 0.09 N·m for a poor one.

| Figure | Value | Kind |
| --- | --- | --- |
| Stall torque | 1.8 kg·cm (0.177 N·m) at 4.8 V, 2.0 kg·cm at 6 V | Published ([datasheet](https://www.tinytronics.nl/product_files/000263_Data_Sheet_of_MG90S_Analog_Servo_Motor.pdf)) |
| Speed, no load | 0.12 s per 60 degrees at 4.8 V | Published |
| Stall current | 0.75 A ±10% at 4.8 V | Published |
| Running current, no load | 0.09 A | Published |
| Travel | 180 ±3 degrees over 500 to 2500 µs pulses | Published |
| Dead band | 5 µs (about 0.5 degrees) | Published |
| Copies | Often under half the torque; 10 to 15% of fake gearboxes faulty out of the box | Reported by [Vorpal Robotics](https://vorpalrobotics.com/wiki/index.php/Tower_Pro_MG90S_Vs._Clones) |
| Comfortable working load | About half of stall torque | Rule of thumb |

Above about half of stall torque a hobby servo slows down, draws most of its stall current and warms up. So the margins above compare normal needs with 0.12 N·m stall, which leaves 0.06 N·m of comfortable working torque.

## Pan: turning the body

The pan servo needs about 0.02 to 0.06 N·m with smooth moves, against 0.12 N·m realistic, so it has 2 to 6 times the torque it needs.

What the model shows: everything above the foot turns, about 430 g (estimated). The servo hangs upside down from the deck, and its stock cross horn drops into a 1 mm deep cross pocket on the foot’s post. The 3 inch steel ball bearing carries the weight, so the servo only supplies twisting force. Three cables leave the turning body: two USB-C cables from the back window, about 46 mm from the turning axis, and the servo power barrel plug from the left wall, about 61 mm out.

| Load | Torque | Kind |
| --- | --- | --- |
| Ball bearing rolling friction | about 0.005 N·m | Estimated |
| Horn rubbing on the pocket floor (it rests on it with no gap) | 0 to 0.007 N·m | Estimated from the model |
| Pull of the three cables as the body turns | 0.01 to 0.05 N·m; more if a cable is short or stiff | Estimated, the biggest unknown |
| Speeding up the body (it turns like 0.0007 kg·m²) | 0.008 N·m for 90 degrees in 0.75 s; 0.018 N·m in 0.5 s; full servo torque on an instant jump | Estimated |
| Balance | none, the axis is vertical | From the model |

Two things matter more than raw torque:

- **Overshoot.** On an instant jump the servo runs flat out at about 500 degrees a second. The body then stores enough energy that a realistic servo needs about 12 degrees to stop it, so it swings past the target and wobbles, and the gears take the shock.
- **The whole robot twisting.** At full torque the servo pushes back on the foot with 0.12 to 0.18 N·m. The whole robot (about 760 g) grips a smooth desk with only about 0.08 N·m on bare plastic, 0.13 N·m on a grippier desk, and about 0.25 N·m on four rubber feet. Smoothed moves plus stick-on rubber feet fix both.

Side load on the shaft is low by design, because the horn floats in its pocket and the bearing takes the weight and cable pull. Two fit details can undo that:

- **Height.** In the model the horn sits on the pocket floor with no gap and only 1 mm of grip. The bearing plate thickness is a guess, so the real stack can be off by about 0.5 mm. Too low, and the body’s weight rests on the servo shaft; too high, and the horn holds by only half a millimetre. A 3 mm deep pocket with the horn about 0.5 mm above its floor would remove this risk.
- **Centring.** The bearing can sit up to 0.5 mm off centre in its seat, but the horn can only shift 0.2 mm in its pocket, so it can bind as the body turns. At assembly, leave the servo’s two tab screws loose, turn the body through its full travel by hand so the servo centres itself, then tighten them.

Play: 0.2 mm of clearance each side of the horn arms allows about 1 degree of free turn either way, plus about 1 degree of gear play. The body can wobble about 2 degrees, which is fine for facing a person.

Travel: pan needs the full 180 degrees, which is the servo’s whole published range, with no spare. Many copies reach only 160 to 175 degrees. Measure each servo (bench test step 1), limit the software to about 5 degrees short of where it stops, and accept slightly less than ±90 degrees if needed. Driving into the internal stop stalls the servo at 0.75 A and heats it.

## Tilt: nodding the head

The tilt servo needs about 0.03 to 0.05 N·m when the left pivot is set right, against 0.12 N·m realistic, so it has 2.4 to 4 times the torque it needs. The head is well balanced; the real risk is a pivot nut tightened too hard.

What the model shows: the moving head is about 130 g (estimated), with the camera, screen, light ring, touch sensor, cap and the tilt servo itself. The tilt axis is 30 mm above the head’s floor. The servo on the right drives through its stock horn, keyed into a 1 mm pocket in the right arm. The left side is a plain pivot: an M3 x 16 screw, a wave washer between arm and head, and a nylon-insert lock nut.

| Load | Torque | Kind |
| --- | --- | --- |
| Balance: centre of weight about 4 mm forward of and 6 mm above the axis | 0.01 N·m at most, at any angle | Estimated from the model |
| Camera ribbon and about 12 wires bending through the chin slot | 0.005 to 0.02 N·m | Estimated |
| Speeding up the head with smooth moves | under 0.003 N·m | Estimated |
| Left pivot friction, set snug (about 15 N clamp) | about 0.03 N·m | Estimated |
| Left pivot friction, nut cranked until the wave washer is flat (about 60 N) | about 0.11 N·m | Estimated |

The pivot slides on two faces at once (the washer and the nut or screw head), so its friction grows fast with clamp force: about 0.01 N·m per 5 N of clamp. With the nut cranked down, the total reaches about 0.14 N·m, more than a realistic copy can give. Set it by feel, then check it with bench test step 5.

Side load: the servo shaft carries about half the head’s weight, about 0.65 N, which an MG90S handles easily. A finger push of 5 N on top of the head makes about 0.17 N·m, more than the servo, so it turns the gears backwards. Metal gears survive the odd push, but don’t make a habit of moving the head by hand.

Travel: −10 to +35 degrees is only 45 degrees, well inside the servo’s range. Play in the horn pocket and gears is about ±1 degree, which the camera won’t notice.

## Electrical supply and wiring

The 5 V 3 A adapter covers the worst case of 2.6 A, and 2.1 A with the light ring capped at half brightness. The weak link is the two thin jumper wires that carry all of that current into the servo board.

| Draw on the servo supply | Current | Kind |
| --- | --- | --- |
| Each servo, moving with no load | about 0.09 A | Published |
| Each servo, starting, straining or blocked | 0.75 A ±10% (copies may draw more) | Published |
| Light ring, full white | 20 lights x 3 colours x 16 mA = about 0.96 A, plus 14 mA idle | Published ([Seeed wiki](https://wiki.seeedstudio.com/Grove-LED_ring)) |
| Light ring, capped at half brightness | about 0.5 A | Calculated |
| Worst case: both servos stalled, ring full white | about 2.6 A | Calculated |

The path from wall to servo, step by step:

- **Adapter (3 A):** enough. Cheap adapters sag on sudden current, so the servo board needs its bulk capacitor (470 to 1000 µF). Most assembled boards have one; check the listing photo. If yours has none, a 1000 µF 10 V capacitor can share the screw terminal with the supply wires, still without soldering.
- **Barrel-to-screw-terminal socket:** these are normally rated well above 3 A. Fine.
- **Socket to servo board:** the parts list uses two male-to-male jumper wires here. Jumpers are usually 26 to 28 AWG, and their square pins clamp poorly in screw terminals. A loose contact makes servos twitch or reset when they start. Use two short pieces of 22 AWG or thicker hookup wire instead.
- **Servo board pins, and the light driver’s feed from channel 15:** standard 2.54 mm header pins carry about 1 A or more each, so half-brightness light (0.5 A) is fine.
- **Pi kept on its own supply:** a servo stall can’t brown out the Pi. Good choice.
- **Polarity:** check the adapter is centre-positive before the first plug-in.

## Holding, noise, heat and blocking

One software habit solves most of these: relax each servo about 1 second after it reaches its target, by switching that channel’s pulse off.

- **Jitter:** the servo board makes steady pulses in hardware, so any jitter comes from the servo itself. A 5 µs dead band is about 0.5 degrees.
- **Holding the head:** it is balanced, so the tilt servo holds quietly with almost no current.
- **Holding the body:** the pan servo holds against the cables’ springiness, so it may hum and draw a small steady current.
- **Blocked, or held by hand:** a servo keeps pushing at stall current (0.75 A) until it reaches its target. Copies can overheat within minutes.
- **Relaxed:** a relaxed servo draws almost nothing, makes no noise, and stops pushing against a hand or an obstacle. The gears’ own friction should keep the body from creeping back under the cables’ pull; bench test step 3 checks that.

## What would change the verdict

A poor fake servo is the only thing that could make the MG90S the wrong choice. The other risks are fixed by assembly or software.

- **Poor copies** at under half the published torque (0.09 N·m or less): pan with stiff cables would then be short. Buy from a seller with good reviews, buy 3 or 4 so you have spares, and reject any servo that fails bench test step 2.
- **A tight left pivot:** tilt can go short (see the tilt section).
- **Short or stiff cables:** the cable pull can reach about 0.1 N·m.
- **Instant moves in the code:** overshoot, wobble and a twitching robot.
- **A heavier head:** small effect. Each extra 10 g at the face adds only about 0.003 N·m.
- **The design’s “Try it” simulation** lets each servo push 0.2 N·m, which is more than a realistic copy gives. Its moves are already slow (about 70 to 100 degrees a second), so its result still holds.

If a servo still falls short after these fixes, check the pivot and cables before buying anything. A stronger servo of the same size is the last resort, not the first.

## Bench test

Steps 1 to 3 take about 20 minutes with the servos, the servo board, the 5 V adapter and the Pi, before anything is printed. Steps 4 and 5 come after printing, before the horns go in.

1. **Travel.** Wire one servo to the servo board and the 5 V adapter, using the thicker wire. Step the pulse from 1500 µs out to 500 and to 2500 µs in 50 µs steps, and note where it stops moving. Pan needs at least 180 degrees. Keep the software limits 5 degrees short of the real stops.
2. **Torque.** Tape a lolly stick to a horn and hang 160 g (about 29 US quarters in a small bag) 5 cm from the shaft. That is 0.08 N·m. The servo must lift it from level and hold it for 30 seconds without getting hot or buzzing hard. A servo that fails is a weak copy: use a spare.
3. **Relaxed hold.** With the weight still on, switch the pulse off. If the shaft holds, the body won’t creep back under the cables when relaxed.
4. **Pan drag, after printing.** With the pan horn out and all three cables plugged in, hook a kitchen or luggage scale to a thread around the body’s side and pull it through ±90 degrees. Under about 90 g of pull (0.05 N·m) is good. More means more cable slack or a softer cable.
5. **Pivot setting, after printing.** With the tilt horn out, tighten the left lock nut only until the head stops flopping sideways. A 50 g weight taped to the front of the face, level with the pivot, should make the head nod down slowly. If it takes more than 100 g, loosen the nut a little.

## Side findings for the design

Two model details affect the servos. Neither has been changed, because this was an analysis only.

- **Pan horn pocket:** 1 mm deep, with the horn resting on its floor. A 3 mm pocket with about 0.5 mm under the horn would remove the height risk described in the pan section.
- **Foot cable notch:** it sits at the front of the foot (under the face), while the USB-C cables leave the body’s back window. Check which side the cables are meant to run before printing the foot.

## Sources

- [MG90S datasheet (TinyTronics copy)](https://www.tinytronics.nl/product_files/000263_Data_Sheet_of_MG90S_Analog_Servo_Motor.pdf): torque, speed, stall and running current, travel, dead band
- [Vorpal Robotics: Tower Pro MG90S versus clones](https://vorpalrobotics.com/wiki/index.php/Tower_Pro_MG90S_Vs._Clones): how copies fall short
- [Seeed wiki: Grove RGB LED Ring](https://wiki.seeedstudio.com/Grove-LED_ring): 16 mA per colour per light
- [Camera Buddy V3 3D model](../../hardware/v3/README.md): part shapes, positions and listed part weights
- [Camera Buddy version 3 parts list](../../hardware/v3/parts-list.md): supply, wiring and power links
