# OpenOSC RAW Viewer v1.0

Windows desktop viewer for the RAW waveform captures saved by the OpenOSC firmware
for ZOYI ZT-703S / ZT-706S multimeter-oscilloscopes.

Freeware by Nikonist. Version 1.0, 2026-11-30.

<img src="osc_raw_viewer.png" width="96" alt="OpenOSC RAW Viewer icon">

## Features

* Scope-style display of CH1, CH2 or both. Each channel has its own volts scale, and the ground and trigger markers are shown.
* The window fits the screen and remembers its size.
* The file list shows every capture in the folder. Step through them with PgUp / PgDn.
* **Zoom:** drag a box over any zone (a thin box zooms time only), with zoom-back history and Fit.
  The mouse wheel zooms, and the overview strip shows the whole capture.
* **Cursors:** time cursors (T1/T2: Δt, 1/Δt, values on both channels) and/or voltage cursors
  (V1/V2: ΔV, on CH1 or CH2). Drag the lines to move them.
* **Automatic measurements:** Vpp, max, min, mean, RMS, frequency, period and duty cycle, over the view or
  between the time cursors.
* Move each trace up or down on its own by dragging its coloured marker (or Ctrl+drag on the trace).
* **MATH trace:** CH1 + CH2, CH1 − CH2, CH2 − CH1, CH1 × CH2, CH1 ÷ CH2 or CH2 ÷ CH1 (green by default), with its own
  scale (starts at the channels' V/div like a scope, stepped or Fit), its own position (▼ ▲ or drag M▶),
  its own volts scale (far right), measurements, cursors and CSV column.
* **Colours:** each trace (CH1, CH2, MATH) can use any of 16 colours, and the graticule can be **dark** or **white**.
  The white graticule allows black traces (and no white). Each graticule remembers its own colours.
* True volts or Screen display (see below).
* Capture info: sample rate, time/div, record length, **record buffer** size, trigger state, header version.
* **All settings are saved** on close and come back at the next start (colours, graticule, channels, trace
  positions, MATH, cursors, mode, window, last capture).
* CSV export (every sample), PNG export of the current view, and a header inspector (hex dump with decoded fields).

## Download / build

Build `OpenOSC RAW Viewer v1.0.exe`, a single standalone file that runs on Windows 7 to 11 without Python:

1. Install **Python 3.8 64-bit** (3.8.10 is the last version that supports Windows 7), with "tcl/tk" enabled.
2. Double-click **build_exe.bat**. The first build needs internet to download the packages in `requirements-win7.txt`.
3. The exe is created at `dist\OpenOSC RAW Viewer v1.0.exe`.

The workflow in `.github/workflows/build.yml` also builds the exe on GitHub at every push (see the
*Actions* tab ▸ run ▸ *Artifacts*). Pushing a tag such as `v1.0` attaches the exe to a release.

To run from source instead: `pip install numpy matplotlib`, then `python osc_raw_viewer.py` (or `Run.bat`).

## Usage

| Action | How |
|---|---|
| Open a capture | Open… / Ctrl+O, drop a `.RAW` onto the exe, or "Open with" |
| Previous / next capture | PgUp / PgDn |
| Zoom into a zone | Left-drag a box. A thin box zooms time only, a narrow tall box zooms volts only. Dragging never moves the graticule |
| Zoom back / fit | Right-click or Backspace / Home or double-click |
| Zoom with the wheel | Wheel: time. At the whole capture, wheel down keeps zooming out in volts (to see traces that go off the screen). Shift+wheel: volts only, Ctrl+wheel: time only |
| Move along time | Middle-drag, overview strip, Left / Right |
| Time cursors | T, then drag T1 / T2 |
| Voltage cursors | V, then drag V1 / V2. Choose CH1 / CH2 in the side panel |
| Cursors into view / off | C / Esc |
| Move a trace up / down | Drag its ▶ marker left of the plot, Ctrl+drag on the trace, or ▼ ▲ in the side panel. Double-click the marker to reset it. Press R or the ⟲ Reset button to go back to the capture as loaded (positions, zoom and MATH scale) |
| MATH on / off | M. Choose the operation in the side panel (MATH section) or View ▸ MATH |
| MATH scale | *Math* (own V/div with ◀ / ▶ and Fit, volts scale on the right) or *Channels* (from the channels' V/div: same V/div for + and −, CH1×CH2 V/div for ×, their ratio for ÷). MATH always moves on its own |
| Move MATH up / down | ▼ / ▲ (0 = reset) in the MATH section, or drag the M▶ marker |
| Colours / graticule | 🎨 Colours button or K / G (dark ↔ white) |
| Show / hide channels | 1 / 2 |
| True volts / screen position | S |
| Hide file list | F |
| Export | Ctrl+E (CSV), Ctrl+S (PNG) |
| All shortcuts | F1 |

**True volts vs Screen.** *True volts* removes the vertical position set on the meter, so every trace is drawn at
its real voltage around the centre line. *Screen* keeps that position, so the traces sit exactly where they were
on the meter's screen, with each channel's 0 V at its coloured marker. Measurements, cursors and the CSV export
give the same real voltages in both modes.

**MATH units.** + and − give volts, × gives V², and ÷ gives a ratio with no unit. For ÷, samples where the
divisor is near 0 V (under 10 % of its normal amplitude) are left out, so the trace shows gaps instead of huge spikes. MATH needs a capture with
both CH1 and CH2.

Command line, without a window:
`"OpenOSC RAW Viewer v1.0.exe" CAP00001.RAW --csv --png [--screen] [--white] [--math add|sub12|sub21|mul|div12|div21] [--fs Hz] [--tdiv ms]`

## RAW file format

Format `OSCRAW1`, as written by the OpenOSC firmware (`src/data/raw_capture.cpp`). Little endian, 160-byte header,
then the samples.

| Offset | Type | Content |
|---|---|---|
| 0x00 | char[8] | `OSCRAW1` |
| 0x08 | u16 | header size (160) |
| 0x0a | u16 | header version (1 to 4) |
| 0x0c | u32 | payload bytes (all channels) |
| 0x10 | u32 | samples per channel |
| 0x14 | u32 | record buffer size, points |
| 0x18 / 0x1c | u32 | buffer origin / sequence |
| 0x20 | u64 | timestamp, µs |
| 0x28 / 0x2c | u32 | sample rate = numerator / denominator, Sa/s per channel |
| 0x30 | u8 | sample layout |
| 0x31 | u8 | flags: bit0 timing verified, bit1 triggered, bit2 rolling |
| 0x32 | u8 | enabled channels: bit0 = CH1, bit1 = CH2 |
| 0x34 / 0x5c | 40 bytes | CH1 / CH2 settings (below) |
| 0x84 | u32 | trigger sample index |
| 0x88 | u64 | time/div, ns |
| 0x90 | f32 | interleave offset (version 4) |
| 0x98 / 0x9c | u32 | payload CRC32 / header CRC32 |
| 0xa0 | i8[] | samples, CH1 and CH2 interleaved |

Channel block: +0x00 u32 mV/div · +0x04 / +0x08 u32 probe ratio (numerator / denominator) ·
+0x0c f64 volts per ADC code · +0x14 f64 zero code · +0x1c u16 calibration CRC · +0x1e u8 coupling (0 = DC, 1 = AC) ·
+0x1f u8 calibrated · +0x20 u16 screen position (0 to 160, 80 = centre, 20 per division; version 3 and later).

Voltage at the probe tip = (sample − zero code) × volts per code × probe ratio.

The trigger voltage level is not stored in RAW files, so the viewer cannot draw it. The trigger point in time
(trigger index) is stored and shown.
