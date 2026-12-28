# Version 3 model source

These are the source files of the version 3 model, as of model version `1798429199-32d8` (December 28, 2026: taller light cap, real USB adapter fit, the free-shipping parts set, the 16-light ring, the HSTECH bearing, every fastener drawn the GODIYMODULES splitter, and sizes from the arrived parts). The STL, 3MF and STEP files in the folder above were exported from exactly this version.

The model is written in **Partdown**, the text-based CAD language of Claude's 3D Builds tool: plain text, in millimetres, with Z up. You can read every size and the reason for each feature in these files, even without the tool.

| File | What it is |
|---|---|
| `main.asm` | The assembly: which parts there are, how they're held together, and the two moving joints (`pan`, −90 to 90 degrees, and `tilt`, −10 to 35 degrees) |
| `*.part` (printed) | `foot_tray`, `foot`, `deck`, `body`, `arm_left`, `arm_right`, `head`, `tilt_saddle`, `visor`, `keeper`, `ring_carrier`, `halo` |
| `*.part` (bought) | Simplified stand-ins for the bought parts, sized from the makers' drawings: `raspi`, `camera`, `oled`, `pan_servo`, `tilt_servo`, `pan_horn`, `tilt_horn`, `servo_board`, `light_ring`, `ring_levers` and `speaker_lever` (lever connectors), `screw`, `nut`, `lock_nut`, `washer`, `flat_washer`, `horn_screw`, `touch`, `radar`, `sound_card`, `speaker`, `splitter`, `power_socket`, `usb_link`, `usb_plug_end`, `turntable`, `bearing_top`, `ballast` (the steel washers) |
| `build_it.tab` | The Build it tab: supplies, tools, preparation and the 42 assembly steps with wire routes. [`BUILD.md`](../BUILD.md) is generated from it |
| `try_it.tab` | The Try it tab: a short simulation of Buddy on a desk |
| `design.json` | The design's name and settings |

Each printed part's main sizes are named parameters near the top of its file (for example `param h: length = 66 "Body height"` in `body.part`), and the comments starting with `// why:` explain the design choices.

The live model, with a 3D view, Try it and the interactive build steps, is at <https://claude.ai/artifact/BvGY52Rp4EbEJo5c3RdFtF>. It may have moved on since this copy.

To change the design, edit the files in a 3D Builds design and export new STL, 3MF and STEP files from it. Copy the changed source files back here with the exports, so the two stay in step.
