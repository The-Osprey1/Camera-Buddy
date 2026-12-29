# Camera Buddy hardware

Buddy's body has gone through three versions. Each folder has the print files, CAD files, pictures and a guide.

| Version | What it is | Status | Folder |
|---|---|---|---|
| **3** | Turning, nodding desk robot: pan and tilt servos, light ring, touch pad, speaker and microphones, radar, weighted foot on a bearing, body made of a frame and a slide-on cover. 12 printed parts | **Current design.** Parts arrived Dec 27 and printing has started; the frame waits for two part measurements. Not assembled yet. Fit checked in the 3D model only | [`v3/`](v3/README.md) |
| **2** | "Manual Bridge" body, revision R5: seven printed parts, separate arms, head tilts 0 to 40 degrees by hand on M3 screws, all screws into metal nuts | Nut fit test plate printed and passed; superseded by version 3 | [`v2/`](v2/README.md) |
| **1** | Two-part body: a base holding the Pi flat, and an upright one-piece head with the camera above the screen, tilting 0 to 60 degrees by hand on M4 screws | Reviewed, superseded by version 2 | [`v1/`](v1/README.md) |

Earlier concepts (a monitor-top clip, a desk stand, and the "Arc" and "Cove" body sketches) are described in the [project history](../docs/history.md).

## Common to every version

- **Printer:** designed for a Bambu Lab H3C with a 0.4 mm nozzle and 0.20 mm layers. Every printed part is meant to print without supports.
- **Electronics:** Raspberry Pi 4 Model B, Raspberry Pi AI Camera (Sony IMX500) and a 0.96 inch 128 × 64 SSD1306 I2C screen.
- **Power:** a USB-C power and data splitter, so the Pi has its own 5 V 3 A supply and the PC gets only the data line. See [the splitter notes](../docs/usb-c-power-data-splitter.md).
- **Camera and screen are mounted upside down** in the printed bodies. The software turns both pictures over by default (`camera_rotate = 180` and `[display] rotate = 180`).

Have someone qualified check any design before you print or use it.
