# Camera Buddy version 3: final parts list

_Dec 23, 2026 · written while designing version 3; the parts arrived on December 27_

> **Update, Dec 29:** the body is now a frame and a slide-on cover (see the [version 3 overview](README.md)). The sound card takes the straight USB extension on its plug, so the right-angle USB adapter is no longer needed. You'll also want foam tape for the speaker, and the screws are listed in the [build guide](BUILD.md).

> **Update, Dec 23 (later):** the model now uses a free-shipping parts set for the first build. The NeoDriver and Qwiic SHIM (rows 11 and 15, and the bus cables in row 12) are left out. The Grove ring (row 16) is replaced by a 16-light WS2812B ring, 48 mm across, with its signal straight from Pi pin 19 and its power from servo board channel 15, joined with three lever connectors. The servo board connects straight to the Pi's pins 1, 3, 5 and 6 with female-to-female jumpers. The speaker is CQRobot's 70 x 31 x 16 mm enclosed speaker in place of the Adafruit 3351, and the touch sensor is a TTP223 board. The bearing (row 6) is now an HSTECH 3 inch bearing: measure its screw spacing before printing, because the model's 57 mm is a placeholder. The lever connectors are DIANN SPL-2. The screen is no longer on the same bus as the servo board: it has its own bus 6 on Pi pins 15, 16, 17 and 20, and the touch board takes its power from pin 7. The [build guide](BUILD.md) has the current supplies and jumper counts. The rest of this list is as first written.

This replaces every earlier parts suggestion. It was chosen from Buddy’s goals: lock and unlock the PC reliably by recognizing you, a face that turns toward you, reactions to touch with light and sound, and parts you can buy and fit with little or no soldering. The fit was checked against the version 3 body model: it fits with the body about 14 mm taller (Buddy about 177 mm tall with the 11 mm light cap).

## Already owned

Raspberry Pi 4 8 GB, Raspberry Pi AI Camera, 0.96 inch screen (SSD1306).

## Parts to buy

Prices marked \~ are typical Amazon prices that couldn’t be checked when this list was written.

| # | Part | Job | Why this one | Price | Where to buy | Solder? | Need |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | GODIYMODULES USB-C power and data splitter (30 x 25 mm, Amazon B0DNS52HXZ; replaces the Geekworm board first picked) | Feeds power to the Pi while the PC gets only data | Three USB-C sockets; the deck is drawn around it. Check with a multimeter that the PC's 5 V stays apart from the supply's | about $10 | Amazon | No | Essential |
| 2 | Raspberry Pi 15 W USB-C power supply (5.1 V 3 A) | Powers the Pi through the splitter | The official supply, so no low-power warnings | \~$8 | Raspberry Pi resellers, Amazon | No | Essential |
| 3 | MG90S metal-gear micro servos: 2 to fit, plus 2 spares (copies vary in strength) | Turn the body (pan) and nod the head (tilt) | Small, strong enough, metal gears, sold everywhere | \~$20 for 4 | Amazon | No | Essential |
| 4 | PCA9685 16-channel servo board, sold assembled (Adafruit 815 layout, 62.5 x 25.4 mm) | Drives both servos over the shared two-wire bus | Narrow enough to fit, servos plug straight in, and it takes its own power | \~$7 | Amazon (pick a listing whose photos show headers already soldered) | No | Essential |
| 5 | 5 V 3 A wall adapter with barrel plug, plus a barrel-to-screw-terminal socket | Separate power for the servos and lights | A servo stalling can’t brown out the Pi | \~$10 | Amazon | No (screwdriver) | Essential |
| 6 | Triangle Manufacturing 3C lazy susan bearing (3 inch square, 5/16 inch thick, 33.3 mm center hole) | Turntable under the body | The foot’s post passes through its 33.3 mm hole; generic 3 inch bearings often have a smaller hole | $2.99 | Woodcraft, Zoro | No | Essential |
| 7 | Waveshare USB TO AUDIO sound card (53 x 23.5 x 14.6 mm stick, fixed USB-A plug) | Microphones and speaker driver | One board: two mics plus a 2.6 W amplifier, no driver needed | $7.99 | Waveshare, Amazon | No | Essential |
| 8 | Adafruit 3351 Mono Enclosed Speaker, 3 W 4 ohm (70 x 30 x 17 mm, JST PH 2-pin plug) | Beeps and sounds | Matches the card’s 4 ohm design load, and has a plug | $3.95 | Adafruit | No | Essential |
| 9 | Pre-crimped 4-pin JST PH 2.0 lead, 2-pin JST PH socket lead, two lever wire connectors | Joins the speaker’s 2-pin plug to one channel of the card’s 4-pin socket | No soldering or crimping | \~$6 | Amazon | No | Essential |
| 10 | Right-angle USB-A adapter + short USB-A extension with a right-angle end (the adapter about 29 mm long, no more than 15 mm along the card's plug; the extension's socket end no longer than 31 mm and no more than 9 x 16 mm across; its right-angle Pi plug no more than 15 mm out of the port) | Connects the sound card inside the body | Only 15 mm of room beside the Pi’s ports | \~$8 | Amazon | No | Essential |
| 11 | SparkFun Qwiic SHIM | Plug-in socket for the shared two-wire bus | Clips onto the Pi’s pins, no soldering | $1.95 | SparkFun, Pi Hut | No | Essential |
| 12 | Plug-in bus cables: 200 mm STEMMA QT cable (Adafruit 4401) from the SHIM to the NeoDriver, and STEMMA QT to female sockets (Adafruit 4397, 150 mm) on to the servo board | Wiring | Plug-in everywhere | \~$5 | Adafruit, SparkFun | No | Essential |
| 13 | Seeed Grove touch sensor (TTP223-B) + Grove-to-female-jumper cable | Head pat | Works through thin plastic, Grove plug | \~$5 | Seeed, Amazon | No | Essential |
| 14 | Mixed jumper wire pack: 7 female-to-female 30 cm (screen 4, radar 3), 8 male-to-female 20 cm (ring 3 and touch 3 to extend their Grove cables through the neck, NeoDriver power 2), plus about 15 cm each of red and black 22 AWG stranded hookup wire for the servo power socket to the servo board terminal (thin jumpers clamp poorly in screw terminals) | Screen (from the servo board’s pass-through bus pins), radar, neck extensions and power links |  | \~$7 | Amazon | No | Essential |
| 15 | Adafruit NeoDriver | Drives the light ring over the bus with a clean 5 V signal | Removes the level shifter board | $7.50 | Adafruit | No | Nice to have |
| 16 | Seeed Grove RGB LED Ring (20 lights, about 59 mm across) + Grove-to-male-jumper cable | Light halo under the cap | Comes with a plug, so no soldering | about $15 | Seeed, Pi Hut | No | Nice to have |
| 17 | LD2410C 24 GHz radar presence sensor (22 x 16 mm) | Knows you’re still seated when the camera can’t see you | Fewer wrong locks; header comes pre-soldered | \~$7 | Amazon, Pi Hut | No | Nice to have |

### Build supplies

| Item | Use | Price | You may already have it |
| --- | --- | --- | --- |
| Button-head screw and nut kit with M2, M2.5 and M3 sizes (lengths 6 to 12 mm), plus M3 nylon-insert lock nuts | Pi, boards, body panels, arms, turntable, head pivot | \~$15 | Maybe |
| Steel washers, about 250 g in total | Weight in the foot so Buddy doesn’t tip when the body turns | \~$6 | Maybe |
| Double-sided foam tape | Holding the small boards and sensors | \~$6 | Likely |
| PLA filament, about 300 g | Printed body, head, foot and cap (on the Bambu printer) | \~$20 a roll | Likely |

**Totals (approximate):** essential parts about **$107**, nice-to-have parts about **$30**, so about **$137** for all parts. Build supplies add up to about **$47** if you have none of them. **No soldering anywhere.**

## How it connects

- **Two-wire bus (one chain of plug-in cables):** SHIM, then NeoDriver (address 0x60), then servo board (0x40), then screen (0x3C). No address clashes.
- **USB:** the sound card goes in a Pi USB-A port through the right-angle pieces. The PC link stays on the Pi’s USB-C through the splitter.
- **Pins:** touch on GPIO17, radar output on one free GPIO, and both get 5 V or 3.3 V and ground from the header. The Pi’s timing pins and GPIO10 are no longer used.
- **Power:** the Pi gets the 3 A USB-C supply through the splitter. Servos and lights get the separate 5 V 3 A adapter into the servo board’s screw terminal, and the light driver takes its 5 V from a spare servo channel’s power pins. The grounds join through the bus cable.
- **Power at peak:** the Pi side runs at about 2.5 A worst case, with the camera busy and the speaker loud, inside its 3 A. The servo side runs at about 2.4 A worst case, with both servos straining and the ring full white, inside its 3 A. Software caps the ring at half brightness.

## Runners-up

- **Waveshare SC09 smart servos:** they report their position and run quieter, but need a USB adapter and Waveshare’s own library. Worth trying in a later version.
- **Seeed ReSpeaker Lite:** a better microphone board, but 86 x 35 mm, which is too big.
- **Seeed Grove servo driver:** 60 x 40 mm, too wide.
- **Adafruit 815 servo board** and **Adafruit I2S amplifier and microphone:** good boards, but their headers need soldering.
- **ReSpeaker 2-Mics Pi HAT:** covers the whole header, and its driver has to be built from source.
- **Adafruit 16-light ring:** the fallback if the Grove ring doesn’t fit. It needs three wires soldered.
- **Waveshare Pan-Tilt HAT:** a complete kit, but the wrong shape for Buddy’s turning body.
- **AMG8833 heat sensor ($44.95):** a later add-on to make the photo check harder to fool.

## Still unverified

- Prices marked \~ (Amazon couldn’t be checked when this list was written).
- Whether a given PCA9685 listing ships with headers soldered: check the photos.
- The Grove ring’s size (about 59 mm across, 42 mm hole) was measured from a photo.
- Which pins of the sound card’s 4-pin speaker socket belong to one channel. Waveshare shows this only in a wiring picture. The lever connectors make it a 10-second swap if the first pair is silent.
- The Triangle 3C’s 33.3 mm center hole is from the design; the seller pages list only size and thickness.
- Servo strength varies between copies: test each with the bench check in the [servo check](../../docs/reviews/v3-servo-check.md) (lift 160 g at 5 cm) and keep the spares for any that fail.

## Sources

[Waveshare USB TO AUDIO](https://www.waveshare.com/product/usb-to-audio.htm) and [its size drawing](https://www.waveshare.com/img/devkit/accBoard/USB-TO-AUDIO/USB-TO-AUDIO-details-size.jpg) · [Electrokit listing (size, amp rating)](https://www.electrokit.com/en/soundcard-usb-for-raspberry-pi-and-jetson-nano) · [Adafruit PCA9685 guide](https://learn.adafruit.com/16-channel-pwm-servo-driver) · [Adafruit NeoDriver](https://www.adafruit.com/products/5766) · [SparkFun Qwiic SHIM](https://www.sparkfun.com/sparkfun-qwiic-shim-for-raspberry-pi.html) · [Grove RGB LED Ring](https://thepihut.com/collections/led-rings/products/grove-rgb-led-ring-20x-ws2813-mini) · [LD2410C](https://thepihut.com/products/ld2410c-24ghz-human-presence-sensor) · [Waveshare SC09 servo](https://www.waveshare.com/product/robotics/sc09-servo.htm) · [ReSpeaker Lite](https://wiki.seeedstudio.com/reSpeaker_usb_v3/)

[GODIYMODULES USB-C splitter](https://www.amazon.com/dp/B0DNS52HXZ) · [Triangle 3C bearing, Woodcraft](https://www.woodcraft.com/products/triangle-mfg-flat-square-lazy-susan-3-5-16-thick-capacity-200-lbs) · [Adafruit 3351 speaker](https://www.adafruit.com/product/3351) · [Waveshare USB TO AUDIO wiki](https://www.waveshare.com/wiki/USB_TO_AUDIO)
