# USB-C power and data splitter research (for review)

Research notes on splitting **5 V/3 A power** and **USB 2.0 OTG data** on Camera Buddy's Raspberry Pi 4B, gathered for review by the owner, Codex (3D enclosure CAD), and Claude (V1 integration).

Date: 2026-12-21. Prices and stock fluctuate — confirm on the vendor page before ordering.

## Why a splitter is needed on the Pi 4B

- Only the Pi 4B's **USB-C port** connects to the `dwc2` OTG/peripheral controller (USB keyboard + serial link to the PC).
- The four **USB-A ports** are host-only (behind the VL805 hub) and cannot act as a USB keyboard/serial gadget to a PC.
- Plugging the Pi 4B's USB-C port directly into a PC with a dedicated wall supply risks **5 V backfeeding**; powering from a PC USB port alone can under-voltage the Pi (see [pi-not-showing-up.md](pi-not-showing-up.md)).
- Powering via **GPIO 5 V (pin 2/4) + GND (pin 6)** with a 5 V-blocked USB-C data cable is technically possible, but bypasses the Pi's input protection and puts 5 V beside the OLED's 3.3 V header pin — not recommended for V1.

## Side-by-side comparison (non-Amazon + Amazon)

| Option | Vendors / Links | Typical price | Form factor & dimensions | 5 V backfeed isolation | Mechanical / CAD docs |
| --- | --- | --- | --- | --- | --- |
| **Waveshare USB-C Power Splitter** (SKU `33502`) | [Waveshare direct](https://www.waveshare.com/usb-c-power-splitter.htm) · [Amazon `B0GCHHSXPW`](https://www.amazon.com/waveshare-Splitter-Supports-Independent-Indicator/dp/B0GCHHSXPW) | \$5.99 direct · \$12.99 Amazon (13 g) | CNC aluminum box, 3× USB-C female (`POWER` + `PC` w/ LED on one side, `DEVICE` opposite). **33.0 × 28.0 × 11.5 mm** | **Explicit:** `PC` is `"without power supply"`, prevents reverse backfeeding | Outline graphic shows overall `33.0 × 28.0 × 11.5 mm` only — **no port-center offsets, PDF, or STEP**. Waveshare wiki page `/wiki/USB-C_Power_Splitter` returned 404 (*"under urgent production"*). |
| **8086 Consultancy USB-C/PWR Splitter** (no barrel / barrel jack) | [8086.net](https://www.8086.net/products#80860016) · [PiShop.us](https://www.pishop.us/product/usb-c-pwr-splitter/) · [Tindie](https://www.tindie.com/products/8086net/usb-cpwr-splitter) · [The Pi Hut](https://thepihut.com/) (also PiShop.ca / Lectronz) | ~\$2.30–\$3.00 (Tindie/Lectronz) · \$3.95 no-barrel / \$4.95 barrel (PiShop.us) · £3.00 (The Pi Hut) | Bare slim PCB, 3× USB-C female (or + 5.5 mm DC barrel jack). Under ~10 mm total height | **Yes** (standard PiKVM V2 recommended splitter) | No official STEP/DXF/KiCad published. Community snap-fit cases: [Printables #742632](https://www.printables.com/model/742632-usb-cpwr-splitter-case) (no-barrel), [Printables #71952](https://www.printables.com/model/71952-usb-c-splitter-case). |
| **8086 Consultancy USB-C Dual Supply Splitter (5V)** | [Lectronz](https://www.lectronz.com/) (also The Pi Hut) | ~\$9.01–\$9.05 | Low-profile PCB designed to mount beneath a Pi 4/5 (includes M2.5 standoffs/nuts/screws). 2× USB-C `PWR IN`, 1× USB-C `PWR OUT/DATA`, 1× **Micro-USB** data port | Yes (ideal-diode failover for dual 5 V supplies + separate USB 2.0 data) | No official mm outline listed on storefront; larger/more complex than needed for V1 (overkill unless dual-supply failover is wanted). |
| **Official PiKVM USB Power/Data Splitter** | [PiKVM buy page](https://pikvm.org/buy/#pikvm-usb-power-data-splitter) · [Shop.HiPi.io](https://shop.hipi.io/) · [Welectron](https://www.welectron.com/) | \$14.95 (HiPi.io) · €22.90 (Welectron) | Compact 3-port module (PiKVM reference hardware) | **Explicit:** isolates 5 V from host PC, shared GND, D+/D− USB 2.0 | Check vendor kit/spec page if ordered. |
| **Geekworm USB-C OTG Data & 5V Power Splitter** | [Geekworm](https://geekworm.com/) (also PiKVM community) | \$7.00 | Bare PCB, 3× USB-C female (`PWR`, `USB`, `RPI4`), rated up to 3 A. **30 × 25 mm** | **Explicit:** host `USB` 5 V VBUS isolated; shared GND (no galvanic isolation) | Matches the open-source BliKVM layout below (verify mounting holes if designing a rigid mount). |
| **GODIYMODULES Type-C Splitter** | [Amazon `B0DNS52HXZ`](https://www.amazon.com/GODIYMODULES-Interface-Splitter-Suitable-Raspberry/dp/B0DNS52HXZ) | \$9.88 (4.5/5, 41 ratings) | Bare matte-black PCB (`RPI4` + 2 mounting holes opposite `USB`/`PWR`). **30 × 25 mm**, **Ø 2.75 mm** holes | **Not stated in listing text** — visually matches BliKVM layout, so verify `PWR` ↔ `USB` 5 V continuity with a multimeter before use | No dimensioned drawing or PDF on listing. |
| **BliKVM open-source USB/PWR Splitter** | [`blikvm/pikvm-usb-splitter`](https://github.com/blikvm/pikvm-usb-splitter) | Reference design | Bare PCB, 3× USB-C female. **30 × 25 mm**, **15 mm** port pitch, **2× Ø 2.75 mm** holes at **23 mm** pitch | **Explicit pin table:** `5V` only `RPI4` ↔ `PWR`; `D+/D−` only `RPI4` ↔ `USB`; shared `GND` | **Real mechanical drawing** (`USB-Splitter.assets/image-20220107154909710.png`): exact numbers below. |
| **ElektorLabs open-source USB Power/Data Splitter** | [`ElektorLabs/200523-Raspberry_Pi_4_with_PiKVM`](https://github.com/ElektorLabs/200523-Raspberry_Pi_4_with_PiKVM) | DIY PCB | Bare PCB (larger: **25.53 × 43.94 mm** from KiCad `Edge.Cuts`) | Open-source KiCad schematic | **Includes full KiCad project, BOM, and `USB_Power_Data_Splitter.step`** (`USB Power Splitter/3DFiles/`). |
| **PiKVM Variant #2: Cable splitter + USB Power Blocker** | Official [`docs/v2.md`](https://github.com/pikvm/pikvm/blob/master/docs/v2.md) references: USB Y-splitter (`B08C5FWQND`) + USB Power Blocker (`B092MLT2J3`) + USB-A-to-C cable | Varies | Inline cables (no PCB box) | Power blocker removes 5 V on the PC-side USB-A end | No CAD drawing needed (sits outside the robot body). |
| **PiKVM Variant #3: DIY soldered Y-cable** | [`docs/v2.md`](https://github.com/pikvm/pikvm/blob/master/docs/v2.md) | Cables only | ~6 mm heat-shrunk splice (lowest profile possible) | Cut `5V` (red/VBUS) wire on the PC leg; keep `GND`, `D+`, `D−` | Watch for non-standard wire colors on no-name cables; verify with a multimeter. |

*Note on DigiKey/Mouser/Seeed:* Searches there mainly surfaced **PoE-to-USB-C 5 V splitters** (Ethernet power/data, not USB OTG gadget data) and basic component-level USB-C breakouts for custom PCBs.

## Verified mechanical dimensions (`blikvm/pikvm-usb-splitter` drawing)

Measured from the published drawing (`USB-Splitter.assets/image-20220107154909710.png`, unit: mm):

- **Board outline:** `30.0 × 25.0 mm` (rounded corners)
- **`PWR` ↔ `USB` receptacle center-to-center pitch (left edge):** `15.0 mm`
- **Mounting holes (`RPI4` edge, right side):** `2 × Ø 2.75 mm` (M2.5 clearance), `23.0 mm` center-to-center
- **`RPI4` receptacle:** centered on the right edge between the two mounting holes
- **Height:** bare PCB + standard SMD USB-C receptacles (~5–6 mm typical; measure exact unit with calipers before locking tight enclosure slots)

### Electrical note (5 V only — important)

From `blikvm/pikvm-usb-splitter`'s pin/resistor table:

| Pin | `RPI4` | `USB` (PC) | `PWR` (5 V PSU) |
| --- | --- | --- | --- |
| `5V` (VBUS) | Connected | **Disconnected** | Connected |
| `D+` / `D−` | Connected | Connected | Disconnected |
| `CC1` / `CC2` | `10 kΩ` to `5V` | `5.1 kΩ` to `GND` | `5.1 kΩ` to `GND` |
| `GND` | Connected | Connected | Connected |

- Because of the fixed `CC` pull-up/pull-down resistors, these passive splitters operate **outside full USB-C PD spec** and are strictly for a **fixed 5 V supply** (such as the official Raspberry Pi 5 V/3 A USB-C PSU) — do **not** feed arbitrary high-voltage PD chargers or laptops into `PWR`, and note there is **no galvanic ground isolation**.
- **USB 2.0 only** (480 Mbps — plenty for HID keyboard + serial helper link).
- Before plugging any bare-PCB splitter (especially third-party clones) into a PC, check continuity with a multimeter: `PWR` 5 V **must not** have continuity to `USB` 5 V; `GND` and `D+`/`D−` between `RPI4` and `USB` should pass cleanly.

## Making it low-profile (biggest bulk issue)

The splitters themselves are small — **straight USB-C plugs protruding from opposite faces** are what make them feel bulky (~75–85 mm end-to-end).

1. **Recommended for V1 (zero bulk in Camera Buddy's body):** Place the splitter **outside** the robot behind the desk/monitor next to the power strip. Run a single **right-angle USB-C cable** out the back of Camera Buddy to the splitter's `DEVICE`/`RPI4` port. This also avoids remodeling the 3D print around any splitter housing.
2. **If mounting inside Camera Buddy:** Use a **bare-PCB splitter** (`30 × 25 mm`, e.g. 8086 Consultancy, Geekworm, or verified BliKVM-layout clone, insulated on the underside with Kapton/tape) paired with a short **flat 90° FPC USB-C ribbon cable** (5–10 cm, USB 2.0 data-capable — check bend orientation: up/down vs. left/right).
3. **Smallest possible (no box):** Custom soldered Y-cable (PiKVM Variant #3) with the PC-side 5 V wire cut.

## Wireless V2 note (out of scope for V1)

- **Wi-Fi only:** Works for helper telemetry (`INPUT`, `DIM`, gestures, scorecard), **cannot** cleanly type a Windows lock-screen PIN from a user-session helper, and conflicts with Camera Buddy's offline-Pi rule.
- **Pi 4B built-in Bluetooth HID:** Technically possible offline, but Linux BlueZ HID reconnect after Windows sleep/reboot is fragile and needs lock-screen testing.
- **Cleanest cable-free V2:** Dedicated USB dongle on the PC (e.g., **Raspberry Pi Pico W** or **ESP32-S3**) presenting a wired USB keyboard + serial port while talking locally over BLE to a wall-powered Camera Buddy.

## Open questions for other agents

- **Codex (Fusion 360 CAD):** Confirm whether the splitter should stay **external** behind the desk (one right-angle USB-C slot in the body) or sit **internally** (if internal, leave clearance for a `30 × 25 mm` PCB + M2.5 holes at `23 mm` pitch + FPC bend radius, and verify connector centers with calipers before finalizing).
- **Claude (Pi / V1 plan):** Once the splitter arrives, run `desk-check` and confirm `cat /sys/class/udc/*/state` reports `configured` and `vcgencmd get_throttled` reports `0x0`, then proceed with the practice week and V1 checklist in [v1-release.md](v1-release.md).
