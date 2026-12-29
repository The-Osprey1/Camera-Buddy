# Version 3 model source

These are the source files of the version 3 model, as of model version `1798508789-dbe6` (December 29, 2026: the frame and slide-on cover, the wide base plate, the corrected foot top, and the polish round). The STL and 3MF files in the folder above were exported from this version.

The model is written in **Partdown**, the text-based CAD language of Claude's 3D Builds tool: plain text, in millimetres, with Z up. You can read every size and the reason for each feature in these files, even without the tool.

| File | What it is |
|---|---|
| `main.asm` | The assembly: which parts there are, how they're held together, and the two moving joints (`pan`, −90 to 90 degrees, and `tilt`, −10 to 35 degrees) |
| `*.part` (printed) | `foot_tray`, `foot` (foot top), `base_plate`, `core` (the frame), `shell` (the cover), `arm_left`, `arm_right`, `head`, `tilt_saddle`, `visor`, `ring_carrier`, `halo` |
| `*.part` (bought) | Simplified stand-ins for the bought parts, sized from the makers' drawings and photos of the real parts: `raspi`, `camera`, `oled`, `pan_servo`, `tilt_servo`, `pan_horn`, `tilt_horn`, `servo_board`, `light_ring`, `ring_levers` and `speaker_lever` (lever connectors), `screw`, `nut`, `lock_nut`, `washer`, `flat_washer`, `horn_screw`, `touch`, `radar`, `sound_card`, `speaker`, `splitter`, `power_socket`, `usb_run` (the USB extension), `turntable`, `bearing_top`, `ballast` (the steel washers) |
| `build_it.tab` | The Build it tab: supplies, tools, preparation and the 42 assembly steps with wire routes. [`BUILD.md`](../BUILD.md) is generated from it |
| `try_it.tab` | The Try it tab: a short simulation of Buddy on a desk |
| `design.json` | The design's name and settings |

Each printed part's main sizes are named parameters near the top of its file, and the comments starting with `// why:` explain the design choices.

The live model, with a 3D view, Try it and the interactive build steps, is at <https://claude.ai/artifact/YGr6dDrTosm9nY83YzB7By>. It may have moved on since this copy. The older model, with the deck and body, is at <https://claude.ai/artifact/BvGY52Rp4EbEJo5c3RdFtF>, and its sources are in this repository's history.

To change the design, edit the files in a 3D Builds design and export new STL and 3MF files from it. Copy the changed source files back here with the exports, so the two stay in step.
