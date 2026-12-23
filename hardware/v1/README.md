# Camera Buddy version 1: two-part body with an upright head

A compact, two-part 3D-printed desk body for Camera Buddy holding a **Raspberry Pi 4 Model B**, the **Raspberry Pi AI Camera (IMX500)**, and a **0.96-inch 128×64 I²C SSD1306 OLED** on a manually adjustable 0–60° tilt hinge.

![Front and back render of the upright Camera Buddy head](preview/Front-and-back.png)

> **Superseded.** This is the first body design, kept for reference. The current design is [version 3](../v3/README.md). The full engineering review of this head is in [docs/reviews/v1-head-review.md](../../docs/reviews/v1-head-review.md).

> **Design review status: Ready after minor revisions.**
> The two-part layout and support-free upright head are sound, but do **not** print these files unchanged without reviewing the [minor revision checklist](#minor-revision-checklist-before-printing) below and measuring your physical OLED board with calipers first.

## Files in this folder

| Path | What it is | Size / Notes |
| --- | --- | --- |
| [`stl/Base.stl`](stl/Base.stl) | Base deck (`76 × 114 × 82 mm`) holding the Raspberry Pi 4B horizontally (microSD slot forward, USB/Ethernet rear) with two upright tilt-pivot arms. | Oriented flat on its bottom face for printing. |
| [`stl/Head.stl`](stl/Head.stl) | One-piece tilting head (`56 × 28 × 73 mm`) carrying the AI Camera above the OLED with eight integrated standoffs (`6 mm` camera, `3 mm` OLED) and 45° support-free ribs. | Oriented **upright** (bottom edge down, both hinge ears on the bed). |
| [`step/Base.step`](step/Base.step) | Editable CAD solid of the base (ISO STEP, millimeters). | Opens in Fusion, FreeCAD, Onshape, or SolidWorks. |
| [`step/Head.step`](step/Head.step) | Editable CAD solid of the head (ISO STEP, millimeters). | Matches `stl/Head.stl`. |
| [`step/Camera-Buddy.step`](step/Camera-Buddy.step) | Two-part STEP assembly of the base and head positioned at a nominal 38° tilt. | Use for clearance checks and revisions. |
| [`bambu-h3c/Head-H3C.3mf`](bambu-h3c/Head-H3C.3mf) | Bambu Studio project for printing the upright head alone on a Bambu Lab H3C. | Saved with a 6 mm brim — bump to **8 mm** before slicing. |
| [`bambu-h3c/Camera-Buddy-H3C.3mf`](bambu-h3c/Camera-Buddy-H3C.3mf) | Bambu Studio project with both `Base` and `Head` on one build plate. | Recommended to print the Head and Base on separate plates for the first test. |
| [`preview/Front-and-back.png`](preview/Front-and-back.png) | Front and back preview render of the upright head. | Shows standoffs, teardrop screw holes, ribbon window, and rear nut pockets. |

*(Portable open-standard STEP files are included instead of proprietary Fusion `.f3d` archives so anyone can open and revise the design without tool lock-in or local file-path metadata.)*

## Print orientation and recommended settings

- **Baseline settings:** PLA, `0.4 mm` nozzle, `0.20 mm` layer height, **4 wall loops**, **18% gyroid infill**, **supports off**.
- **Base (`stl/Base.stl`):** Prints flat on its bottom face. No brim is needed.
- **Head (`stl/Head.stl`):** Prints **upright on its bottom edge**, with both hinge ears resting on the build plate. This lets all eight standoffs, 45° support ribs, teardrop bores, and cable openings print without slicer supports.
- **Use an 8 mm brim on the Head:** The upright head is `73 mm` tall and stands on two narrow feet (`180 mm²` total first-layer area). The saved `.3mf` projects default to a `6 mm` outer brim with a `0.1 mm` gap — increase this to at least an **8 mm brim** with a `0.0 mm` object gap, turn the **auxiliary cooling fan off** to prevent tall-wall lift, slow outer walls to `60–100 mm/s`, and enable the **Arachne** wall generator for clean thin walls around the standoffs.
- **Print separately first:** Print a small fit-test coupon (or print the Head and Base on separate plates) so a tall-part detachment cannot ruin both pieces at once.

## Minor revision checklist (before printing)

An independent design review rated this revision **ready after minor revisions**. Address these items in the STEP CAD before doing your final full print:

- [ ] **Confirm OLED hole spacing and screw clearance with calipers:** The CAD assumes a `27.5 × 27.8 mm` PCB with **`23.5 × 23.8 mm`** mounting-hole spacing (per the GoldenMorning `GME12864-11` drawing). On that drawing, the mounting holes are only `Ø2.00 mm` and sit `~2.27 mm` from the fragile OLED glass — too tight for standard M2 screw heads and 4-hole FDM tolerance stack-up. Measure your physical 0.96-inch module's PCB size, hole spacing, hole diameter, header pins, and glass clearance first; switch to **M1.6** screws or a shallow front bezel/clip if M2 hardware risks binding or touching the glass.
- [ ] **Hinge preload and creep resistance:** Bare PLA-on-PLA across the current `0.4 mm`-per-side gap loosens over days/weeks under PLA creep (accelerated near a warm Pi 4B), and a stiff hinge can tip or slide the light robot during one-handed aiming. Reduce the axial gap (`~0.15–0.20 mm`/side), add **M4 wave/Belleville spring washers** (or thin silicone/TPU friction washers) to hold steady preload, consider small fillets/gussets at the base upright roots plus physical `0–60°` tilt stops, and stick four silicone rubber feet under the base corners (adds desk grip and lets cool air flow under the Pi).
- [ ] **Hex pocket for the M4 pivot hardware (and tightened M2/M2.5 nut pockets):** The current layout puts M4 pivot bolt heads inside the narrow head cavity where a hex key is awkward to reach. Flip the M4 bolts to insert from the unobstructed **outside** of the base uprights and add a captured **M4 hex pocket** (about `7.25–7.35 mm` across flats) on each inner hinge ear (or capture the bolt head externally). Also tighten the existing M2.5 base nut pockets (`5.55 → ~5.20 mm` across flats) and M2 OLED nut pockets (`4.40 → ~4.18 mm`) so standard nuts cannot spin, and add a `0.20 mm` sacrificial bridge layer or two-step bridge over the base underside M2.5 pockets so the `Ø3.0 mm` vertical bores do not start in mid-air.
- [ ] **Camera rear nut pockets:** Add four rear M2 hex nut pockets (`~4.18 mm` across flats, `1.8 mm` deep) behind the AI Camera mounting holes so the camera nuts stay captured without tweezers during assembly. Also verify that the AI Camera's rear components and CSI connector latch tabs clear the upper standoff ribs cleanly.
- [ ] **Rounded ribbon window edges:** Add a smooth fillet (`R1.5–R3 mm`) along the bottom sill of the center camera-ribbon window so the 15-way CSI ribbon bends smoothly past its blue stiffener without chafing on a sharp 90° plastic corner. Route the excess `~95 mm` slack gently across the `+16.5 mm` sideways offset to the Pi 4B's CSI port, clear of the right M4 pivot.
- [ ] **First-layer head stability (8 mm brim + flat foot):** Use an **8 mm brim** (`0.0 mm` gap) when slicing `Head.stl`, and consider removing the bottom corner foot bevels (`Foot radii`) so the full ear width touches the build plate.

## USB-C power and data splitter dimensions and clearance

Because the Raspberry Pi 4B's USB-C port is the **only** port that can act as a USB keyboard + serial link to the PC, Camera Buddy needs a USB-C power/data splitter so the Pi gets steady **5 V / 3 A** wall power without backfeeding 5 V into the PC (see [docs/pi-not-showing-up.md](../../docs/pi-not-showing-up.md) and the splitter research notes in PR #21, `docs/usb-c-power-data-splitter.md`).

> **Electrical note (fixed 5 V only):** Passive PiKVM-style USB-C splitters use fixed CC resistors and are strictly for a **fixed 5 V supply** (such as the official Raspberry Pi 5 V / 3 A USB-C power supply) — do not feed high-voltage USB-C PD laptop chargers into `PWR`. On generic bare-PCB clones, verify with a multimeter that `PWR` 5 V is disconnected from `USB` (PC) 5 V before plugging into your PC.

### Recommended V1 routing: keep the splitter outside the body (low-profile)

The splitters themselves are small, but straight USB-C plugs sticking out of opposite ends make any inline splitter **~75–85 mm** long end-to-end.

- **Simplest and cleanest for V1:** Keep the splitter **outside** the robot (tucked behind your desk or monitor near the power strip) and run a single **right-angle USB-C cable** out of the Pi 4B's USB-C port to the splitter's `DEVICE` / `RPI4` port.
- This adds zero bulk to the robot body and requires no enclosure remodel — the current base already leaves `≥8.2 mm` of clearance between the upright arm and the Pi's USB-C plug overmold, with `10 mm` deck clearance beneath the side ports.

### Reference splitter envelopes (if mounting internally in a future revision)

| Splitter | Form factor & outer envelope | Port layout & mounting holes | Mechanical notes |
| --- | --- | --- | --- |
| **BliKVM open-source reference** (`blikvm/pikvm-usb-splitter`; matches Geekworm & common bare-PCB clones) | Bare PCB: **`30.0 × 25.0 mm`** (rounded corners), `~5–6 mm` typical height with SMD USB-C receptacles | `PWR` ↔ `USB` receptacle center-to-center pitch on one edge: **`15.0 mm`** · Mounting holes on opposite `RPI4` edge: **`2 × Ø2.75 mm`** (M2.5 clearance) at **`23.0 mm`** center-to-center pitch, with the `RPI4` port centered between them | Best-documented mechanical reference envelope for CAD. Insulate the PCB underside (e.g., Kapton tape) if mounted inside the body. |
| **8086 Consultancy USB-C/PWR Splitter** | Slim bare PCB, under `~10 mm` total height (3× USB-C female; optional 5.5 mm barrel-jack variant) | Standard PiKVM V2 recommended bare-PCB splitter | No official STEP/DXF published; confirm exact board and port centers with calipers before cutting tight enclosure slots. |
| **Waveshare USB-C Power Splitter** (SKU `33502`) | Enclosed CNC aluminum box: **`33.0 × 28.0 × 11.5 mm`** (`13 g`) | `POWER` + `PC` (with LED) on one side, `DEVICE` on the opposite side; explicit 5 V backfeed isolation | Overall outer box size only (no official port-center drawing or STEP); easiest to leave external behind the desk. |

If you choose to mount a bare `30 × 25 mm` splitter inside a future base revision, pair it with a short **flat 90° FPC USB-C ribbon cable** (`5–10 cm`, USB 2.0 data-capable — check bend direction) and leave clearance for the `23.0 mm`-pitch M2.5 standoffs, cable bend radius, and unplugging access.

## Hardware orientation and software reminders

- **Both the camera and OLED sit upside down in the robot head:**
  - The Raspberry Pi AI Camera mounts with its CSI ribbon exiting **downward** through the center window.
  - The 0.96-inch SSD1306 OLED mounts with its 4-pin header exiting **downward** through the bottom notch.
- **Software defaults already match this orientation** in `~/desk-presence/config.toml`:
  - `camera_rotate = 180` (top-level setting)
  - `[display]` → `rotate = 180`
  - If the animated eyes appear to look away from you instead of toward you, set `eyes_mirror = true` under `[display]`.
- **Assembly order tip:** Latch the `200 mm` 15-way CSI ribbon cable into the AI Camera **before** screwing the camera onto the head (the ribbon window restricts latch access once mounted), and connect the OLED jumpers before securing the display.
- **OLED wiring:** Uses Pi I²C bus 1 on physical pins **1** (`3.3 V`), **3** (`GPIO 2 / SDA`), **5** (`GPIO 3 / SCL`), and **6** (`GND`). Keep GPIO 2 and 3 free and confirm your OLED board supports 3.3 V (see [docs/wiring.md](../../docs/wiring.md)).

## Fastener quick reference

*(Verified stack-ups after applying the nut-pocket and outside-in pivot checklist items above; verify lengths against your actual hardware before tightening.)*

| Joint | Fasteners | Notes |
| --- | --- | --- |
| Pi 4B → Base | `4 × M2.5 × 16 mm` screws + `4 × M2.5` hex nuts | Nuts press in from underneath. Do **not** use `18 mm` screws — tips will poke past the bottom of the base. |
| AI Camera → Head | `4 × M2 × 14 mm` screws (`M2 × 12 mm` with rear nut pockets) + `4 × M2` hex nuts | Avoid wide metal front washers near board components. |
| OLED → Head | `4 × M1.6 × 8 mm` + M1.6 nuts *(or verified small-head `M2 × 8 mm`)* | Measure OLED PCB hole diameter and glass clearance with calipers before choosing M2 vs. M1.6. |
| Tilt pivot | `2 × M4 × 20 mm` screws + `4 × M4` flat washers + `2 × M4` wave/friction washers + `2 × M4` nylon-insert locknuts | Insert screws from the outside with nuts captured on the inner hinge ears; add 4 adhesive silicone feet to the base underside. |
