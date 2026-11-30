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
* True volts or Screen display (see below).
* CSV export (every sample), PNG export of the current view, and a header inspector (hex dump with decoded fields).

## Download / build

Build `OSCRawViewer.exe`, a single standalone file that runs on Windows 7 to 11 without Python:

1. Install **Python 3.8 64-bit** (3.8.10 is the last version that supports Windows 7), with "tcl/tk" enabled.
2. Double-click **build_exe.bat**. The first build needs internet to download the packages in `requirements-win7.txt`.
3. The exe is created at `dist\OSCRawViewer.exe`.

The workflow in `.github/workflows/build.yml` also builds the exe on GitHub at every push (see the
*Actions* tab ▸ run ▸ *Artifacts*). Pushing a tag such as `v1.0` attaches the exe to a release.

To run from source instead: `pip install numpy matplotlib`, then `python osc_raw_viewer.py` (or `Run.bat`).

## Usage

| Action | How |
|---|---|
| Open a capture | Open… / Ctrl+O, drop a `.RAW` onto the exe, or "Open with" |
| Previous / next capture | PgUp / PgDn |
| Zoom into a zone | Zoom tool (Z): drag a box. A thin box zooms time only, a narrow tall box zooms volts only |
| Zoom back / fit | Right-click or Backspace / Home or double-click |
| Zoom with the wheel | Wheel: time, Shift+wheel: volts |
| Move the view | Pan tool (P) drag, middle-drag, overview strip, Left / Right |
| Time cursors | T, then drag T1 / T2 |
| Voltage cursors | V, then drag V1 / V2. Choose CH1 / CH2 in the side panel |
| Cursors into view / off | C / Esc |
| Move a trace up / down | Drag its ▶ marker on the left edge, or Ctrl+drag on the trace. Double-click the marker or press R to reset |
| Show / hide channels | 1 / 2 |
| True volts / screen position | S |
| Hide file list | F |
| Export | Ctrl+E (CSV), Ctrl+S (PNG) |
| All shortcuts | F1 |

**True volts vs Screen.** *True volts* removes the vertical position set on the meter, so every trace is drawn at
its real voltage around the centre line. *Screen* keeps that position, so the traces sit exactly where they were
on the meter's screen, with each channel's 0 V at its coloured marker. Measurements, cursors and the CSV export
give the same real voltages in both modes.

Command line, without a window:
`OSCRawViewer.exe CAP00001.RAW --csv --png [--screen] [--fs Hz] [--tdiv ms]`

## RAW file format

Little endian. All parameters are read from the 160-byte header.

| Offset | Type | Content |
|---|---|---|
| 0x00 | char[7] | `OSCRAW1` |
| 0x0c | u32 | total samples stored (all channels) |
| 0x10 | u32 | samples per channel |
| 0x28 | u32 | sample rate per channel, Hz |
| 0x32 | u8 | enabled channels: bit0 = CH1, bit1 = CH2 |
| 0x34 / 0x5c | block | CH1 / CH2 settings (below) |
| 0x84 | u32 | trigger sample index (0 = none) |
| 0x88 | u32 | time/div, ns |
| 0xa0 | i8[] | samples, two channels interleaved (CH1 even, CH2 odd) |

Channel block: +0x00 u32 hardware mV/div · +0x04 u32 probe factor · +0x0c f64 volts per ADC count ·
+0x14 f64 vertical position (ADC counts) · +0x1e u8 coupling (0 = DC, 1 = AC).

Voltage at the probe tip = (sample − position) × volts-per-count × probe.
