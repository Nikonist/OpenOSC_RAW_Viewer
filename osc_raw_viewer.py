#!/usr/bin/env python3
# OpenOSC RAW Viewer v1.0 - desktop viewer for OpenOSC RAW captures (ZOYI ZT-703S / ZT-706S)
# Made by Nikonist - 2026-11-30 - version v1.0
# Freeware
#
# File format (little endian), everything is read from the 160-byte header:
#   0x00  'OSCRAW1'          magic
#   0x0c  u32                total samples stored (all channels)
#   0x10  u32                samples per channel
#   0x28  u32                per-channel sample rate, Hz
#   0x32  u8                 enabled channels: bit0 = CH1, bit1 = CH2
#   0x34 / 0x5c              channel block CH1 / CH2:
#         +0x00 u32  hardware mV/div       +0x04 u32  probe factor
#         +0x0c f64  volts per ADC count   +0x14 f64  vertical position (ADC counts, + = up)
#         +0x1e u8   coupling 0 = DC, 1 = AC
#   0x84  u32                trigger sample index (0 = none)
#   0x88  u32                time/div in ns
#   0xa0  body               signed 8-bit samples, two channels interleaved (CH1 even, CH2 odd)
#
# GUI:       "OpenOSC RAW Viewer v1.0.exe" [file.RAW]   (or drop a .RAW onto the exe)
# Headless:  "OpenOSC RAW Viewer v1.0.exe" file.RAW --csv | --png [--screen] [--white] [--math OP]

import sys, os, struct, json, math, argparse
import numpy as np

APP_NAME = 'OpenOSC RAW Viewer'
APP_VERSION = '1.0'
APP_AUTHOR = 'Nikonist'
APP_TITLE = '%s v%s' % (APP_NAME, APP_VERSION)      # 'OpenOSC RAW Viewer v1.0'
HEADER_SIZE = 160

# ---------------------------------------------------------------- colours / theme
BG = '#14161b'          # window
PANEL = '#1b1e25'       # side panels
PANEL_2 = '#22262f'     # hover / inputs
BORDER = '#2c313b'
FG = '#dfe3ea'
MUTED = '#8a93a3'
ACCENT = '#f2d21b'
PLOT_BG = '#08090c'
GRID = '#2b3038'
CH_COLORS = ['#f2d21b', '#29c5e6']      # CH1 yellow, CH2 cyan (scope convention)
TRIG_COLOR = '#ff8a3d'
CURSOR_COLORS = ['#ffffff', '#c58cff']  # cursor A, cursor B

# 16 colours per graticule: no black on the dark graticule, no white on the white one
PALETTE_COMMON = ['#f2d21b', '#faad14', '#ff7a1a', '#f5222d', '#ff85c0', '#eb2f96', '#9254de', '#1677ff',
                  '#29c5e6', '#13c2c2', '#52c41a', '#a0d911', '#237804', '#8b5a2b', '#8c8c8c']
PALETTE = {'dark': PALETTE_COMMON + ['#ffffff'], 'white': PALETTE_COMMON + ['#000000']}
DEFAULT_COLORS = {'dark': ['#f2d21b', '#29c5e6', '#52c41a'],      # CH1, CH2, MATH (green)
                  'white': ['#ff7a1a', '#1677ff', '#237804']}
THEMES = {
    'dark': dict(fig=BG, plot=PLOT_BG, grid=GRID, axis='#4a525e', spine=BORDER, text=FG, muted=MUTED,
                 tcur=['#ffffff', '#c58cff'], zoom=ACCENT, ovsel='#ffffff', ovframe=ACCENT, span='#ffffff',
                 trig='#ff8a3d'),
    'white': dict(fig='#ffffff', plot='#ffffff', grid='#c4cad3', axis='#7d8590', spine='#9aa1ab', text='#1d2129',
                  muted='#5c6370', tcur=['#1d2129', '#7a3fd1'], zoom='#1677ff', ovsel='#000000',
                  ovframe='#1677ff', span='#000000', trig='#e8590c'),
}


def luminance(c):
    r, g, b = (int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(c):
    """Black or white, whichever reads better on colour c."""
    return '#000000' if luminance(c) > 0.45 else '#ffffff'


def valid_colors(lst, theme):
    if isinstance(lst, list) and len(lst) == 3 and all(c in PALETTE[theme] for c in lst):
        return list(lst)
    return list(DEFAULT_COLORS[theme])


# ---------------------------------------------------------------- formatting helpers
_PREFIX = {-12: 'p', -9: 'n', -6: 'µ', -3: 'm', 0: '', 3: 'k', 6: 'M', 9: 'G'}


RATIO = 'ratio'          # unit of MATH ÷ (no unit, shown as a plain number)


def eng(x, unit='', digits=4, strip=True):
    """Engineering notation: 0.00125 -> '1.25 m' + unit."""
    if x is None or not np.isfinite(x):
        return '—'
    if unit == RATIO:                            # MATH ÷: plain number, no 'm' / 'k' prefix
        return ('%.*g' % (digits, x)) if x != 0 else '0'
    if x == 0:
        return '0 ' + unit
    e = int(math.floor(math.log10(abs(x)) / 3)) * 3
    e = max(-12, min(9, e))
    m = x / 10 ** e
    dec = max(0, digits - 1 - int(math.floor(math.log10(abs(m)))))
    s = '%.*f' % (dec, m)
    if strip and '.' in s:
        s = s.rstrip('0').rstrip('.')
    return '%s %s%s' % (s, _PREFIX[e], unit)


def resource_path(name):
    base = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


# ---------------------------------------------------------------- file parsing
class Channel:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Capture:
    pass


LAYOUTS = {0: 'Linear', 1: 'FourBanks', 2: 'InterleavedCh1', 3: 'FourByteBanks'}


def load_raw(path, fs_override=None, tdiv_override=None):
    """Read an OSCRAW1 capture. Layout as written by OpenOSC src/data/raw_capture.cpp (header versions 1-4)."""
    with open(path, 'rb') as f:
        raw = f.read()
    if raw[:7] != b'OSCRAW1':
        raise ValueError('Not an OSCRAW1 file:\n' + path)
    if len(raw) < HEADER_SIZE:
        raise ValueError('File too short (%d bytes), header is %d bytes' % (len(raw), HEADER_SIZE))
    u16 = lambda o: struct.unpack_from('<H', raw, o)[0]
    u32 = lambda o: struct.unpack_from('<I', raw, o)[0]
    u64 = lambda o: struct.unpack_from('<Q', raw, o)[0]
    f64 = lambda o: struct.unpack_from('<d', raw, o)[0]

    warnings = []
    version = u16(10)
    total, per = u32(12), u32(16)
    if per == 0:
        per = total
    nch = max(1, round(total / per)) if per else 1
    body = raw[HEADER_SIZE:HEADER_SIZE + total]
    if len(body) < total:
        warnings.append('file truncated: %d of %d sample bytes present' % (len(body), total))
    data = np.frombuffer(body, dtype=np.int8)               # signed ADC codes

    num, den = u32(40), u32(44)
    fs = float(fs_override or (num / den if den else num))  # samples per second, a fraction
    if fs <= 0:
        fs = 1.0
        warnings.append('sample rate missing in header (use --fs)')
    tdiv_ms = float(tdiv_override or u64(136) / 1e6)        # time/div, ns in the file
    trig = u32(132)
    flags = raw[49]

    mask = raw[50] & 3
    active = [k for k in (0, 1) if mask >> k & 1]
    if len(active) != nch:
        active = list(range(nch))

    chans = []
    for j, k in enumerate(active):
        p = 52 + 40 * k
        mvdiv = u32(p)
        pn, pd = u32(p + 4), u32(p + 8)
        probe = (pn / pd) if (pn and pd) else float(pn or 1)
        d = (data[j::nch] if nch > 1 else data).astype(np.float64)
        vpc = f64(p + 12) * probe                          # volts per code at the probe tip
        zero = f64(p + 20)                                 # zero code
        calibrated = raw[p + 31] == 1
        pos = u16(p + 32) if version >= 3 else 80          # screen line 0..160 of the analog zero, 80 = centre
        vdiv = mvdiv / 1000.0 * probe
        if not vdiv > 0:
            vdiv = max(1e-3, 32 * abs(vpc))
            warnings.append('CH%d V/div missing in header' % (k + 1))
        if version >= 1 and not calibrated:
            warnings.append('CH%d was not calibrated: voltages are approximate' % (k + 1))
        if version >= 3 and calibrated:
            screen_div = (min(max(pos, 0), 160) - 80) / 20.0   # 160 lines = 8 divisions
        else:
            screen_div = zero * vpc / vdiv                  # older files: the zero code carries the position
        chans.append(Channel(
            index=k, name='CH%d' % (k + 1), label='CH%d' % (k + 1), unit='V', color=CH_COLORS[k],
            counts=d, vdiv=vdiv, probe=probe, vpc=vpc, off=zero, calibrated=calibrated, position=pos,
            screen_div=screen_div, ac=raw[p + 30] == 1, code=mvdiv,
            volts=(d - zero) * vpc))                       # (code - zero) x volts/code x probe

    N = min([per] + [len(c.counts) for c in chans]) if chans else 0
    if N < 2:
        raise ValueError('No samples in file')
    for c in chans:
        c.counts, c.volts = c.counts[:N], c.volts[:N]

    cap = Capture()
    cap.path, cap.raw_header, cap.file_size = path, raw[:HEADER_SIZE], len(raw)
    cap.version, cap.layout = version, LAYOUTS.get(raw[48], str(raw[48]))
    cap.total, cap.per, cap.nch, cap.mask = total, per, nch, mask
    cap.ring, cap.origin, cap.sequence, cap.timestamp_us = u32(20), u32(24), u32(28), u64(32)
    cap.triggered, cap.rolling, cap.timing_ok = bool(flags & 2), bool(flags & 4), bool(flags & 1)
    cap.fs, cap.trig, cap.N, cap.chans, cap.warnings = fs, trig, N, chans, warnings
    cap.ref = trig if 0 < trig < N else N // 2               # time zero = trigger point
    cap.t = (np.arange(N) - cap.ref) / fs                    # seconds
    cap.duration = N / fs
    if not tdiv_ms > 0:
        tdiv_ms = cap.duration * 1e3 / 10
    cap.tdiv = tdiv_ms / 1e3                                 # seconds per division
    return cap


def header_fields(cap):
    """(offset, size, name, value) of the header fields, for the header inspector."""
    raw = cap.raw_header
    u16 = lambda o: struct.unpack_from('<H', raw, o)[0]
    u32 = lambda o: struct.unpack_from('<I', raw, o)[0]
    u64 = lambda o: struct.unpack_from('<Q', raw, o)[0]
    f64 = lambda o: struct.unpack_from('<d', raw, o)[0]
    rows = [(0, 8, 'magic', raw[:7].decode('latin1')),
            (8, 2, 'header bytes', u16(8)),
            (10, 2, 'version', u16(10)),
            (12, 4, 'payload bytes', u32(12)),
            (16, 4, 'samples / channel', u32(16)),
            (20, 4, 'ring buffer (points)', u32(20)),
            (24, 4, 'origin', u32(24)),
            (28, 4, 'sequence', u32(28)),
            (32, 8, 'timestamp (us)', u64(32)),
            (40, 4, 'sample rate numerator', u32(40)),
            (44, 4, 'sample rate denominator', u32(44)),
            (48, 1, 'layout', LAYOUTS.get(raw[48], raw[48])),
            (49, 1, 'flags', 'timing ok=%d triggered=%d rolling=%d' % (raw[49] & 1, raw[49] >> 1 & 1, raw[49] >> 2 & 1)),
            (50, 1, 'channel mask', '0x%02x' % raw[50])]
    for k in (0, 1):
        p = 52 + 40 * k
        n = 'CH%d ' % (k + 1)
        rows += [(p, 4, n + 'mV/div', u32(p)),
                 (p + 4, 4, n + 'probe numerator', u32(p + 4)),
                 (p + 8, 4, n + 'probe denominator', u32(p + 8)),
                 (p + 12, 8, n + 'volts per code', '%.9g' % f64(p + 12)),
                 (p + 20, 8, n + 'zero code', '%.6g' % f64(p + 20)),
                 (p + 28, 2, n + 'calibration CRC', '0x%04x' % u16(p + 28)),
                 (p + 30, 1, n + 'coupling', 'AC' if raw[p + 30] == 1 else 'DC'),
                 (p + 31, 1, n + 'calibrated', raw[p + 31]),
                 (p + 32, 2, n + 'screen position (0-160)', u16(p + 32))]
    rows += [(132, 4, 'trigger index', u32(132)),
             (136, 8, 'time/div (ns)', u64(136))]
    if u16(10) >= 4:
        rows += [(144, 4, 'interleave offset', '%.4g' % struct.unpack_from('<f', raw, 144)[0]),
                 (148, 1, 'interleave corrected', raw[148])]
    rows += [(152, 4, 'payload CRC32', '0x%08x' % u32(152)),
             (156, 4, 'header CRC32', '0x%08x' % u32(156))]
    return rows


# ---------------------------------------------------------------- measurements
def measure(v, fs, vpc):
    """Scope-style automatic measurements on a voltage array."""
    out = dict(vpp=None, vmax=None, vmin=None, mean=None, rms=None, freq=None, period=None, duty=None)
    fin = np.isfinite(v)
    gaps = False
    if not fin.all():                            # MATH division: samples where the divisor is ~0 are gaps
        gaps = (~fin).mean() > 0.01
        v = v[fin]
    if len(v) < 2:
        return out
    vmax, vmin = float(v.max()), float(v.min())
    out.update(vmax=vmax, vmin=vmin, vpp=vmax - vmin, mean=float(v.mean()),
               rms=float(np.sqrt(np.mean(v * v))))
    vpp = vmax - vmin
    if gaps or vpp < 4 * abs(vpc):                       # a few ADC counts of noise: no reliable period
        return out
    mid, hyst = (vmax + vmin) / 2, 0.1 * vpp
    s = np.where(v > mid + hyst, 1, np.where(v < mid - hyst, -1, 0))
    nz = np.flatnonzero(s)
    if len(nz) < 2:
        return out
    sv = s[nz]
    edges = np.flatnonzero((sv[:-1] < 0) & (sv[1:] > 0))[:200000]
    rises = []
    for e in edges:
        a, b = nz[e], nz[e + 1]
        k = a + int(np.argmax(v[a:b + 1] >= mid))
        if k > 0 and v[k] != v[k - 1]:
            rises.append(k - 1 + (mid - v[k - 1]) / (v[k] - v[k - 1]))   # sub-sample crossing
        else:
            rises.append(float(k))
    if len(rises) >= 2:
        period = (rises[-1] - rises[0]) / (len(rises) - 1) / fs
        if period > 0:
            seg = v[int(math.ceil(rises[0])):int(rises[-1])]
            out.update(period=period, freq=1 / period,
                       duty=float(np.mean(seg > mid)) if len(seg) else None)
    return out


# ---------------------------------------------------------------- MATH channel
MATH_OPS = [('off', 'Off'), ('add', 'CH1 + CH2'), ('sub12', 'CH1 − CH2'), ('sub21', 'CH2 − CH1'),
            ('mul', 'CH1 × CH2'), ('div12', 'CH1 ÷ CH2'), ('div21', 'CH2 ÷ CH1')]
MATH_LABEL = dict(MATH_OPS)
VDIV_STEPS = [m * 10.0 ** e for e in range(-6, 7) for m in (1, 2, 5)]


def auto_vdiv(y):
    """Smallest 1-2-5 volts/div that keeps the signal inside about +/-3.6 divisions."""
    fin = np.abs(y[np.isfinite(y)])
    peak = float(np.percentile(fin, 99.5)) if len(fin) else 0.0     # a few stray points don't set the scale
    target = peak / 3.6
    for s in VDIV_STEPS:
        if s >= target and s > 0:
            return s
    return VDIV_STEPS[-1]


def nice_vdiv(x):
    """Smallest 1-2-5 step >= x."""
    for s in VDIV_STEPS:
        if s >= x * 0.999:
            return s
    return VDIV_STEPS[-1]


def default_math_vdiv(a, b, op, y):
    """Scale like a scope: from the source channels' volts/div, not zoomed onto the result.
    (Zooming onto CH1 - CH2 of two similar signals magnified the small residue into 'noise'.)"""
    if op in ('add', 'sub12', 'sub21'):
        v = nice_vdiv(max(a.vdiv, b.vdiv))
    elif op == 'mul':
        v = nice_vdiv(a.vdiv * b.vdiv)
    else:
        return auto_vdiv(y)
    peak = np.nanmax(np.abs(y)) if np.isfinite(y).any() else 0.0
    for _ in range(len(VDIV_STEPS)):          # never start with the trace off the screen
        if peak <= 3.9 * v or v >= VDIV_STEPS[-1]:
            break
        v = step_vdiv(v, 1)
    return v


def step_vdiv(v, d):
    """Next 1-2-5 step up (d=+1) or down (d=-1)."""
    i = min(range(len(VDIV_STEPS)), key=lambda j: abs(math.log10(VDIV_STEPS[j]) - math.log10(v)))
    return VDIV_STEPS[max(0, min(len(VDIV_STEPS) - 1, i + d))]


def build_math(cap, op):
    """MATH trace from CH1 and CH2 true voltages, or None."""
    a = next((c for c in cap.chans if c.index == 0), None)
    b = next((c for c in cap.chans if c.index == 1), None)
    if op not in MATH_LABEL or op == 'off' or a is None or b is None:
        return None
    va, vb = a.volts, b.volts
    unit = 'V'
    with np.errstate(divide='ignore', invalid='ignore', over='ignore'):
        if op == 'add':
            y = va + vb
        elif op == 'sub12':
            y = va - vb
        elif op == 'sub21':
            y = vb - va
        elif op == 'mul':
            y, unit = va * vb, 'V²'
        else:
            num, den, dch = (va, vb, b) if op == 'div12' else (vb, va, a)
            # divisor near 0 V: noise / ~0 gives huge meaningless spikes, so leave a gap there.
            # 'near 0' = under 8 ADC codes or under 10 % of the divisor's normal amplitude
            aden = np.abs(den[np.isfinite(den)])
            amp = float(np.percentile(aden, 99)) if len(aden) else 0.0
            thr = max(8 * abs(dch.vpc), 0.1 * amp)
            y = np.where(np.abs(den) > thr, num / den, np.nan)
            unit = RATIO
    fin = y[np.isfinite(y)]
    ptp = float(fin.max() - fin.min()) if len(fin) else 0.0
    return Channel(index=2, name='MATH', label=MATH_LABEL[op], op=op, unit=unit, volts=y, screen_div=0.0,
                   counts=None, off=0.0, vpc=max(ptp / 200, 1e-12), probe=1, ac=False,
                   vdiv=default_math_vdiv(a, b, op, y), color=DEFAULT_COLORS['dark'][2])


# ---------------------------------------------------------------- plot
def envelope(t, y, i0, i1, width):
    """Min/max envelope so that long captures draw fast and without aliasing (NaN gaps are ignored)."""
    n = i1 - i0
    if n <= 4 * width:
        return t[i0:i1], y[i0:i1]
    per = -(-n // width)                       # ceil: the buckets cover the whole range
    nb = n // per
    m = nb * per
    seg = y[i0:i0 + m].reshape(nb, per)
    yy = np.column_stack([np.fmin.reduce(seg, axis=1), np.fmax.reduce(seg, axis=1)]).ravel()
    return np.repeat(t[i0:i0 + m:per], 2), yy


class ScopePlot:
    """Scope-style waveform display on a matplotlib Figure (used by the GUI and for headless PNG).
    Trace slots: 0 = CH1, 1 = CH2, 2 = MATH."""
    NDIV_Y = 4          # divisions above / below centre
    GRAB_PX = 8         # how close (pixels) the mouse must be to grab a cursor line
    MARK_W = 40         # extra room (pixels) left of the plot for the 0 markers
    MARK_STEP = 18      # side-by-side spacing of markers at the same level
    MARK = ['1', '2', 'M']

    def __init__(self, fig, overview=True, theme='dark', colors=None):
        from matplotlib import ticker, transforms
        from matplotlib.patches import Rectangle
        self.ticker, self.transforms = ticker, transforms
        self.fig = fig
        self.cap = None
        self.math = None
        self.theme = theme if theme in THEMES else 'dark'
        self.colors = valid_colors(colors, self.theme)
        self.screen_mode = False
        self.visible = [True, True, True]
        self.tool = 'zoom'                       # left-drag always draws a zoom box
        self.math_shared = False                 # True: MATH drawn on the channels' scale
        self.tcur_on, self.tcur = False, [0.0, 0.0]          # time cursors (seconds)
        self.vcur_on, self.vcur = False, [0.0, 0.0]          # voltage cursors (values of the source trace)
        self.vcur_src = 0
        self.user_off = [0.0, 0.0, 0.0]          # per-trace vertical shift set with the mouse (div)
        self._gx = [0.0, 0.0, 0.0]               # x (axes fraction) of the ground markers
        self.history = []
        self.show_overview = overview
        self.canvas = None
        self.on_change = self.on_hover = self.on_pointer = None
        self._drag = None
        self._pointer = None
        self._ov_dirty = True

        self.ax = ax = fig.add_axes([0.08, 0.2, 0.84, 0.72])
        ax.tick_params(labelsize=9, length=0, pad=6)
        ax.tick_params(axis='y', labelleft=False)           # the grid stays fixed; the volts scales
        ax.set_ylim(-self.NDIV_Y, self.NDIV_Y)              # below slide with their trace
        ax.yaxis.set_major_locator(ticker.MaxNLocator(nbins=10, steps=[1, 2, 5, 10]))
        self.lsec = ax.secondary_yaxis('left')
        self.lsec.tick_params(labelsize=9, length=0, pad=20)  # markers sit between labels and plot
        self.sec = ax.secondary_yaxis('right')
        self.sec.tick_params(labelsize=9, length=0, pad=6)
        self.ter = ax.secondary_yaxis(1.08)                 # third scale (MATH with CH1 + CH2)
        self.ter.tick_params(labelsize=9, length=0, pad=6)
        for a in (self.lsec, self.sec, self.ter):
            a.yaxis.set_major_locator(ticker.FixedLocator([]))
            for s in a.spines.values():
                s.set_visible(False)

        self.hline = ax.axhline(0, lw=0.8, zorder=1)
        self.vline = ax.axvline(0, lw=0.8, zorder=1)
        self.lines = [ax.plot([], [], lw=1.0, zorder=3)[0] for _ in range(3)]
        bl = transforms.blended_transform_factory(ax.transAxes, ax.transData)   # x axes, y data
        bt = transforms.blended_transform_factory(ax.transData, ax.transAxes)   # x data, y axes
        self.gnd = [ax.plot([0], [0], marker='>', ms=14, transform=bl, clip_on=False,
                            zorder=5, ls='none')[0] for _ in range(3)]
        self.gnd_txt = [ax.text(0, 0, self.MARK[i], transform=bl, fontsize=8, fontweight='bold',
                                ha='right', va='center', zorder=6, clip_on=False) for i in range(3)]
        self.trig_mark = ax.plot([0], [1], marker='v', ms=10, transform=bt,
                                 clip_on=False, zorder=6, ls='none')[0]

        # time cursors (vertical) and voltage cursors (horizontal)
        self.tc_lines = [ax.axvline(0, lw=1.0, ls=(0, (5, 3)), zorder=7, visible=False) for _ in range(2)]
        self.tc_txt = [ax.text(0, 0.985, n, transform=bt, fontsize=8, fontweight='bold', ha='center', va='top',
                               zorder=8, visible=False, clip_on=True, bbox=dict(boxstyle='round,pad=0.25', ec='none'))
                       for n in ('T1', 'T2')]
        self.vc_lines = [ax.axhline(0, lw=1.0, ls=(0, (5, 3)), zorder=7, visible=False) for _ in range(2)]
        self.vc_txt = [ax.text(0.995, 0, n, transform=bl, fontsize=8, fontweight='bold', ha='right', va='center',
                               zorder=8, visible=False, clip_on=True, bbox=dict(boxstyle='round,pad=0.25', ec='none'))
                       for n in ('V1', 'V2')]
        self.cur_span = None
        self.readout = ax.text(0.008, 0.93, '', transform=ax.transAxes, fontsize=9, family='monospace', va='top',
                               zorder=9, visible=False, linespacing=1.5,
                               bbox=dict(boxstyle='round,pad=0.4', alpha=0.9))
        self.zbox = Rectangle((0, 0), 0, 0, alpha=0.12, lw=1.0, ls='--', zorder=10, visible=False)
        ax.add_patch(self.zbox)
        self.ch_txt = [ax.text(0.008 + 0.21 * i, 0.02, '', transform=ax.transAxes, fontsize=9, family='monospace',
                               fontweight='bold', va='bottom', zorder=8,
                               bbox=dict(boxstyle='round,pad=0.35', ec='none', alpha=0.85)) for i in range(3)]
        self.tb_txt = ax.text(0.992, 0.02, '', transform=ax.transAxes, fontsize=9, family='monospace', ha='right',
                              va='bottom', zorder=8, bbox=dict(boxstyle='round,pad=0.35', ec='none', alpha=0.85))
        self.title = fig.text(0.08, 0.97, '', fontsize=10, fontweight='bold', va='center')
        self.subtitle = fig.text(0.92, 0.97, '', fontsize=9, va='center', ha='right')
        self.empty = ax.text(0.5, 0.5, 'Open a .RAW capture  (Ctrl+O)', transform=ax.transAxes,
                             fontsize=13, ha='center', va='center')

        # overview strip (whole capture, current view highlighted)
        self.ov = ov = fig.add_axes([0.08, 0.02, 0.84, 0.08])
        ov.set_xticks([])
        ov.set_yticks([])
        ov.set_ylim(-self.NDIV_Y, self.NDIV_Y)
        self.ov_lines = [ov.plot([], [], lw=0.6)[0] for _ in range(3)]
        ob = transforms.blended_transform_factory(ov.transData, ov.transAxes)
        self.ov_rect = Rectangle((0, 0), 1, 1, transform=ob, alpha=0.10, ec='none', zorder=5)
        self.ov_frame = Rectangle((0, 0), 1, 1, transform=ob, fill=False, lw=1.2, zorder=6)
        ov.add_patch(self.ov_rect)
        ov.add_patch(self.ov_frame)

        ax.set_xlim(-5, 5)
        ax.xaxis.set_major_locator(ticker.MultipleLocator(1))
        for a in (ax.xaxis, ax.yaxis, self.lsec.yaxis, self.sec.yaxis, self.ter.yaxis):
            a.set_major_formatter(ticker.NullFormatter())
        self.ter.set_visible(False)
        for g in self.gnd + self.gnd_txt + [self.trig_mark]:
            g.set_visible(False)
        self.apply_theme()
        self.layout()

    # -- colours
    def apply_theme(self):
        th = THEMES[self.theme]
        self.fig.set_facecolor(th['fig'])
        for a in (self.ax, self.ov):
            a.set_facecolor(th['plot'])
            for s in a.spines.values():
                s.set_color(th['spine'])
        self.ax.grid(True, color=th['grid'], lw=0.7, ls=(0, (1, 2.5)))
        self.ax.tick_params(axis='x', colors=th['muted'])
        self.hline.set_color(th['axis'])
        self.vline.set_color(th['axis'])
        self.trig_mark.set_color(th['trig'])
        for k in range(2):
            c = th['tcur'][k]
            self.tc_lines[k].set_color(c)
            self.tc_txt[k].set_color(contrast(c))
            self.tc_txt[k].get_bbox_patch().set_facecolor(c)
        self.zbox.set_facecolor(th['zoom'])
        self.zbox.set_edgecolor(th['zoom'])
        self.readout.set_color(th['text'])
        self.readout.get_bbox_patch().set_facecolor(th['plot'])
        self.readout.get_bbox_patch().set_edgecolor(th['spine'])
        for t in self.ch_txt + [self.tb_txt]:
            t.get_bbox_patch().set_facecolor(th['plot'])
        self.tb_txt.set_color(th['text'])
        self.title.set_color(th['text'])
        self.subtitle.set_color(th['muted'])
        self.empty.set_color(th['muted'])
        self.ov_rect.set_facecolor(th['ovsel'])
        self.ov_frame.set_edgecolor(th['ovframe'])
        self.apply_colors()

    def apply_colors(self):
        for k in range(3):
            c = self.colors[k]
            self.lines[k].set_color(c)
            self.ov_lines[k].set_color(c)
            self.gnd[k].set_color(c)
            self.gnd_txt[k].set_color(contrast(c))
            self.ch_txt[k].set_color(c)

    def set_theme(self, theme, colors):
        self.theme = theme if theme in THEMES else 'dark'
        self.colors = valid_colors(colors, self.theme)
        self.apply_theme()
        self._redraw()

    def set_colors(self, colors):
        self.colors = valid_colors(colors, self.theme)
        self.apply_colors()
        self._redraw()

    def _redraw(self):
        if self.cap:
            self.refresh()
        elif self.canvas is not None:
            self.canvas.draw_idle()

    # -- layout in pixels so margins stay constant whatever the window size
    def layout(self):
        W, H = self.fig.get_size_inches() * self.fig.dpi
        if W < 300 or H < 200:
            return
        L, T = 74 + self.MARK_W, 34
        R = 140 if self._axis_chans()[2] is not None else 80
        self._layout_r = R
        ovh = 44 if self.show_overview else 0
        mb = (10 + ovh + 30) if ovh else 30
        self.ax.set_position([L / W, mb / H, (W - L - R) / W, max(0.1, (H - T - mb) / H)])
        self.ov.set_position([L / W, 10 / H, (W - L - R) / W, max(0.01, ovh / H)])
        self.ov.set_visible(bool(ovh) and self.cap is not None)
        self.title.set_position((L / W, 1 - 17 / H))
        self.subtitle.set_position((1 - R / W, 1 - 17 / H))
        aw = max(50.0, W - L - R)
        self.ter.set_location(1 + 62 / aw)

    # -- channel helpers
    def channels(self):
        if not self.cap:
            return []
        return list(self.cap.chans) + ([self.math] if self.math is not None else [])

    def _chan(self, k):
        for c in self.channels():
            if c.index == k:
                return c
        return None

    def color(self, k):
        return self.colors[k]

    def shown(self):
        return [c for c in self.channels() if self.visible[c.index]]

    def _axis_chans(self):
        """Trace whose volts scale is on the left, right and far-right axis."""
        s = self.shown()
        if self.math_ref() is not None:                 # MATH reads on its channel's scale
            s = [c for c in s if c.index != 2]
        return tuple(s[i] if len(s) > i else None for i in range(3))

    def _markers(self):
        """Traces that have their own 0 marker on the left."""
        return self.shown()

    def set_math_shared(self, on):
        self.math_shared = bool(on)
        self._ov_dirty = True
        self.layout()
        self.refresh()

    def _base_div(self, c):
        return c.screen_div if self.screen_mode else 0.0

    def math_ref(self):
        """Channel whose V/div MATH follows in 'Channels' scale (its position stays its own), or None."""
        m = self.math
        if not self.math_shared or m is None or not self.visible[2]:
            return None
        if m.op in ('add', 'sub12', 'sub21'):
            for k in (0, 1):
                if self.visible[k] and self._chan(k) is not None:
                    return self._chan(k)
        return self._chan(0)

    def math_shared_vdiv(self):
        """MATH scale from the channels: + and −: the channel's V/div; ×: CH1 V/div × CH2 V/div;
        ÷: CH1 V/div ÷ CH2 V/div (or the reverse), as a scope does. None in 'Math' scale."""
        if self.math_ref() is None:
            return None
        a, b, op = self._chan(0), self._chan(1), self.math.op
        if op == 'mul':
            return a.vdiv * b.vdiv
        if op == 'div12':
            return a.vdiv / b.vdiv
        if op == 'div21':
            return b.vdiv / a.vdiv
        return self.math_ref().vdiv

    def vd(self, c):
        """Units per division used to draw trace c."""
        v = self.math_shared_vdiv() if c.index == 2 else None
        return v if v else c.vdiv

    def _gnd_div(self, c):
        """Where 0 of trace c is drawn, in divisions."""
        return self._base_div(c) + self.user_off[c.index]

    def v2div(self, c, v):
        return v / self.vd(c) + self._gnd_div(c)

    def div2v(self, c, d):
        return (d - self._gnd_div(c)) * self.vd(c)

    def _vlabel(self, side, d):
        c = self._axis_chans()[side]
        if c is None:
            return ''
        vd = self.vd(c)
        v = round(self.div2v(c, d) / vd * 1000) / 1000 * vd     # no 999.99 mV from float error
        return eng(0.0 if abs(v) < vd * 1e-6 else v, c.unit, 3)

    def ydata(self, c):
        return c.volts / self.vd(c) + self._gnd_div(c)

    def vsrc(self):
        c = self._chan(self.vcur_src)
        return c if c is not None else (self.cap.chans[0] if self.cap else None)

    def set_user_offset(self, k, div):
        c = self._chan(k)
        if c is None:
            return
        base = self._base_div(c)            # snap to 0.1 div so the volts scale keeps round values
        y0, y1 = self.ax.get_ylim()         # and keep the 0 marker inside the view (always grabbable)
        div = float(np.clip(round((div + base) * 10) / 10, np.ceil(y0 * 10) / 10, np.floor(y1 * 10) / 10)) - base
        self.user_off[k] = float(np.clip(div, -50, 50))
        self._ov_dirty = True
        self.refresh()

    def reset_positions(self):
        self.user_off = [0.0, 0.0, 0.0]
        self._ov_dirty = True
        self.refresh()

    def reset_all(self):
        """Back to the capture as loaded: traces in place, whole capture, normal screen, MATH scale."""
        self.user_off = [0.0, 0.0, 0.0]
        if self.math is not None and self.cap is not None:
            self.math = build_math(self.cap, self.math.op)
        self.history = []
        self._ov_dirty = True
        self.fit(record=False)

    # -- MATH
    def set_math(self, op, vdiv=None):
        """op from MATH_OPS ('off' removes the trace). vdiv None = automatic scale."""
        old = self.vsrc()
        self.math = build_math(self.cap, op) if self.cap else None
        if self.math is not None and vdiv:
            self.math.vdiv = vdiv
        if self.vcur_src == 2 and self.math is None and old is not None:
            self.vcur_src = self.cap.chans[0].index if self.cap else 0
        self._ov_dirty = True
        if self.cap:
            self.refresh()

    def set_math_vdiv(self, vdiv):
        if self.math is not None:
            self.math.vdiv = vdiv                       # voltage cursors keep their values
            self._ov_dirty = True
            self.refresh()

    # -- state changes
    def set_capture(self, cap, math_op='off'):
        t = self.ticker
        self.cap = cap
        self.history = []
        self.math = build_math(cap, math_op)
        if self._chan(self.vcur_src) is None:
            self.vcur_src = cap.chans[0].index
        self._ov_dirty = True
        self.empty.set_visible(False)
        self.lsec.yaxis.set_major_formatter(t.FuncFormatter(lambda d, p: self._vlabel(0, d)))
        self.sec.yaxis.set_major_formatter(t.FuncFormatter(lambda d, p: self._vlabel(1, d)))
        self.ter.yaxis.set_major_formatter(t.FuncFormatter(lambda d, p: self._vlabel(2, d)))
        self.ax.xaxis.set_major_formatter(t.EngFormatter(unit='s', places=None, sep=' '))
        self.title.set_text(os.path.basename(cap.path))
        self.subtitle.set_text('%s samples/ch  ·  %s  ·  trigger %s' % (
            '{:,}'.format(cap.N), eng(cap.duration, 's'),
            ('@ %d' % cap.trig) if cap.trig else 'none (t0 = centre)'))
        self.ov.set_xlim(*self.full_range())
        self.layout()
        self.ax.set_xlim(*self.full_range())
        self.ax.set_ylim(-self.NDIV_Y, self.NDIV_Y)
        if self.tcur_on:
            self._place_tcur()
        if self.vcur_on:
            self._place_vcur()
        self.refresh()

    def set_screen_mode(self, on):
        self.screen_mode = bool(on)
        self._ov_dirty = True
        self.refresh()

    def set_channel_visible(self, k, on):
        self.visible[k] = bool(on)
        self._ov_dirty = True
        self.refresh()

    def set_overview(self, on):
        self.show_overview = bool(on)
        self.layout()
        self.refresh()

    def set_tool(self, tool):
        self.tool = tool
        self._set_pointer(tool)

    # -- cursors
    def _place_tcur(self):
        x0, x1 = self.ax.get_xlim()
        if not (x0 <= self.tcur[0] <= x1 and x0 <= self.tcur[1] <= x1) or self.tcur[0] == self.tcur[1]:
            self.tcur = [x0 + (x1 - x0) / 3, x0 + 2 * (x1 - x0) / 3]

    def _place_vcur(self):
        c = self.vsrc()
        if c is None:
            return
        y0, y1 = self.ax.get_ylim()
        d = [self.v2div(c, v) for v in self.vcur]
        if not (y0 <= d[0] <= y1 and y0 <= d[1] <= y1) or d[0] == d[1]:
            self.vcur = [self.div2v(c, y0 + (y1 - y0) * 0.7), self.div2v(c, y0 + (y1 - y0) * 0.3)]

    def set_time_cursors(self, on):
        self.tcur_on = bool(on) and self.cap is not None
        if self.tcur_on:
            self._place_tcur()
        self.refresh(lines=False)

    def set_volt_cursors(self, on):
        self.vcur_on = bool(on) and self.cap is not None
        if self.vcur_on:
            self._place_vcur()
        self.refresh(lines=False)

    def set_volt_source(self, k):
        """Change the trace the voltage cursors measure; lines keep their place on screen."""
        old = self.vsrc()
        self.vcur_src = k
        new = self.vsrc()
        if old is not None and new is not None and old is not new:
            self.vcur = [self.div2v(new, self.v2div(old, v)) for v in self.vcur]
        self.refresh(lines=False)

    def cursors_to_view(self):
        if self.tcur_on:
            self.tcur = [0.0, 0.0]
            self._place_tcur()
        if self.vcur_on:
            self.vcur = [0.0, 0.0]
            self._place_vcur()
        self.refresh(lines=False)

    # -- view
    def full_range(self):
        return float(self.cap.t[0]), float(self.cap.t[-1])

    def _view(self):
        return tuple(self.ax.get_xlim()), tuple(self.ax.get_ylim())

    def push_history(self):
        v = self._view()
        if not self.history or self.history[-1] != v:
            self.history.append(v)
            del self.history[:-50]

    def zoom_back(self):
        if not self.cap:
            return
        if self.history:
            (x0, x1), (y0, y1) = self.history.pop()
            self.ax.set_xlim(x0, x1)
            self.ax.set_ylim(y0, y1)
            self.refresh()
        else:
            self.fit(record=False)

    def fit(self, redraw=True, record=True):
        if not self.cap:
            return
        if record:
            self.push_history()
        self.ax.set_xlim(*self.full_range())
        self.ax.set_ylim(-self.NDIV_Y, self.NDIV_Y)
        if redraw:
            self.refresh()

    def _clamp_x(self, x0, x1):
        a, b = self.full_range()
        span = min(x1 - x0, b - a)
        span = max(span, 8 / self.cap.fs)                 # never closer than 8 samples
        x0 = min(max(x0, a), b - span)
        return x0, x0 + span

    def zoom_x(self, factor, center=None):
        if not self.cap:
            return
        x0, x1 = self.ax.get_xlim()
        c = (x0 + x1) / 2 if center is None else center
        self.ax.set_xlim(*self._clamp_x(c - (c - x0) * factor, c + (x1 - c) * factor))
        self.refresh()

    def zoom_y(self, factor, center=0.0):
        y0, y1 = self.ax.get_ylim()
        n0, n1 = center - (center - y0) * factor, center + (y1 - center) * factor
        if 0.05 < n1 - n0 < 200:
            self.ax.set_ylim(n0, n1)
            self.refresh()

    def zoom_to(self, xa, xb, ya=None, yb=None):
        """Zoom to a time range (and optionally a division range)."""
        if not self.cap:
            return
        self.push_history()
        self.ax.set_xlim(*self._clamp_x(min(xa, xb), max(xa, xb)))
        if ya is not None and abs(yb - ya) > 0.02:
            self.ax.set_ylim(min(ya, yb), max(ya, yb))
        self.refresh()

    def pan_x(self, frac):
        if not self.cap:
            return
        x0, x1 = self.ax.get_xlim()
        d = (x1 - x0) * frac
        self.ax.set_xlim(*self._clamp_x(x0 + d, x1 + d))
        self.refresh()

    def center_at(self, t):
        x0, x1 = self.ax.get_xlim()
        h = (x1 - x0) / 2
        self.ax.set_xlim(*self._clamp_x(t - h, t + h))
        self.refresh()

    def index_at(self, t):
        return int(np.clip(round(t * self.cap.fs + self.cap.ref), 0, self.cap.N - 1))

    def visible_range(self):
        x0, x1 = self.ax.get_xlim()
        return self.index_at(x0), self.index_at(x1) + 1

    def measure_range(self):
        if self.tcur_on:
            i0, i1 = sorted((self.index_at(self.tcur[0]), self.index_at(self.tcur[1])))
            return i0, i1 + 1, 'between T1 and T2'
        i0, i1 = self.visible_range()
        return i0, i1, 'visible window' if (i0, i1) != (0, self.cap.N) else 'whole capture'

    def cursor_text(self):
        rows = []
        if self.tcur_on:
            t1, t2 = self.tcur
            dt = t2 - t1
            rows.append('T1 %-10s T2 %-10s Δt %-10s 1/Δt %s' % (
                eng(t1, 's'), eng(t2, 's'), eng(dt, 's'), eng(1 / abs(dt), 'Hz') if dt else '—'))
        if self.vcur_on:
            c = self.vsrc()
            if c is not None:
                v1, v2 = self.vcur
                rows.append('V1 %-10s V2 %-10s Δ %-11s (%s)' % (
                    eng(v1, c.unit), eng(v2, c.unit), eng(v2 - v1, c.unit), c.name))
        return '\n'.join(rows)

    # -- drawing
    def refresh(self, lines=True):
        cap = self.cap
        if cap is None:
            return
        ax = self.ax
        th = THEMES[self.theme]
        x0, x1 = ax.get_xlim()
        y0, y1 = ax.get_ylim()
        nd = (x1 - x0) / cap.tdiv
        if 1.5 <= nd <= 30:
            ax.xaxis.set_major_locator(self.ticker.MultipleLocator(cap.tdiv))
        else:
            ax.xaxis.set_major_locator(self.ticker.MaxNLocator(nbins=10, steps=[1, 2, 2.5, 5, 10]))

        if lines:
            i0, i1 = self.visible_range()
            i0, i1 = max(0, i0 - 2), min(cap.N, i1 + 2)
            width = max(200, int(ax.bbox.width))
            for k, line in enumerate(self.lines):
                c = self._chan(k)
                if c is None or not self.visible[k]:
                    line.set_visible(False)
                    continue
                line.set_data(*envelope(cap.t, self.ydata(c), i0, i1, width))
                line.set_marker('o' if (i1 - i0) < width / 6 else 'None')
                line.set_markersize(2.5)
                line.set_visible(True)

        # overview
        self.ov.set_visible(self.show_overview)
        if self.show_overview:
            if self._ov_dirty:
                w = max(300, int(self.ov.bbox.width))
                lo, hi = -self.NDIV_Y, self.NDIV_Y
                for k, line in enumerate(self.ov_lines):
                    c = self._chan(k)
                    on = c is not None and self.visible[k]
                    line.set_visible(on)
                    if on:
                        xs, ys = envelope(cap.t, self.ydata(c), 0, cap.N, w)
                        line.set_data(xs, ys)
                        if np.isfinite(ys).any():         # whole traces, even the parts off the screen
                            lo, hi = min(lo, float(np.nanmin(ys))), max(hi, float(np.nanmax(ys)))
                m = 0.05 * (hi - lo)
                self.ov.set_ylim(max(lo, -60) - m, min(hi, 60) + m)
                self._ov_dirty = False
            for r in (self.ov_rect, self.ov_frame):
                r.set_x(x0)
                r.set_width(x1 - x0)

        # ground markers (staggered when they sit on the same level) and trace labels
        shown = self.shown()
        marked = [c.index for c in self._markers()]
        aw, ah = max(1.0, ax.bbox.width), max(1.0, ax.bbox.height)
        thr = 16.0 * (y1 - y0) / ah                     # markers closer than 16 px vertically ...
        step = self.MARK_STEP / aw                      # ... are put side by side, further left
        x_first = -9.0 / aw                             # first marker: tip touching the plot edge
        gx, placed = [x_first] * 3, []
        for c in self._markers():
            g, x = float(np.clip(self._gnd_div(c), y0, y1)), x_first
            while any(abs(g - pg) < thr and abs(x - pxx) < 1e-9 for pg, pxx in placed):
                x -= step
            placed.append((g, x))
            gx[c.index] = x
        self._gx = gx
        cols = 1 + int(round((x_first - min(gx[c.index] for c in self._markers())) / step)) if shown else 1
        self.lsec.tick_params(axis='y', pad=4 + 16 + self.MARK_STEP * (cols - 1))   # just left of markers
        for k in range(3):
            c = self._chan(k)
            on = c is not None and self.visible[k]
            self.gnd[k].set_visible(on and k in marked)
            self.gnd_txt[k].set_visible(on and k in marked)
            self.ch_txt[k].set_visible(on)
            if on:
                g = float(np.clip(self._gnd_div(c), y0, y1))
                self.gnd[k].set_data([gx[k]], [g])
                self.gnd_txt[k].set_position((gx[k] - 0.0005, g))
                r = self.math_ref() if k == 2 else None
                if r is not None:
                    self.ch_txt[k].set_text('MATH %s  %s/div (channels)' % (
                        c.label, eng(self.math_shared_vdiv(), c.unit, 3).strip()))
                elif k == 2:
                    self.ch_txt[k].set_text('MATH %s  %s/div' % (c.label, eng(c.vdiv, c.unit, 3).strip()))
                else:
                    self.ch_txt[k].set_text('%s %s/div %s%s' % (
                        c.name, eng(c.vdiv, 'V', 3), 'AC' if c.ac else 'DC',
                        ('  x%g' % c.probe) if c.probe != 1 else ''))
        for i, c in enumerate(shown):
            self.ch_txt[c.index].set_x(0.008 + 0.21 * i)

        left, right, third = self._axis_chans()
        # each volts scale: round values placed from its trace's 0 V, so it slides with the trace
        span = y1 - y0
        step = next((s_ for s_ in (1, 2, 5, 10, 20, 50) if span / s_ <= 10.5), 100)
        for axis, c in ((self.lsec, left), (self.sec, right), (self.ter, third)):
            if c is None:
                axis.yaxis.set_major_locator(self.ticker.FixedLocator([]))
                continue
            g = self._gnd_div(c)
            n0, n1 = int(np.ceil((y0 - g) / step - 1e-9)), int(np.floor((y1 - g) / step + 1e-9))
            axis.yaxis.set_major_locator(self.ticker.FixedLocator([g + n * step for n in range(n0, n1 + 1)]))
        self.lsec.tick_params(axis='y', colors=self.colors[left.index] if left else th['muted'])
        self.sec.tick_params(axis='y', colors=self.colors[right.index] if right else th['muted'])
        self.sec.set_visible(right is not None)
        if (third is not None) != (getattr(self, '_layout_r', 80) == 140):
            self.layout()
        self.ter.set_visible(third is not None)
        if third is not None:
            self.ter.tick_params(axis='y', colors=self.colors[third.index])
        self.trig_mark.set_visible(bool(cap.trig) and x0 <= 0 <= x1)
        self.tb_txt.set_text('%s/div   %sSa/s' % (eng(cap.tdiv, 's', 3), eng(cap.fs, '', 3)))

        # time cursors
        for k in range(2):
            t = self.tcur[k]
            self.tc_lines[k].set_visible(self.tcur_on)
            self.tc_txt[k].set_visible(self.tcur_on and x0 <= t <= x1)
            self.tc_lines[k].set_xdata([t, t])
            self.tc_txt[k].set_x(t)
        if self.cur_span is not None:
            self.cur_span.remove()
            self.cur_span = None
        if self.tcur_on:
            a, b = sorted(self.tcur)
            self.cur_span = ax.axvspan(a, b, color=th['span'], alpha=0.05, lw=0, zorder=0)
        # voltage cursors
        c = self.vsrc()
        for k in range(2):
            on = self.vcur_on and c is not None
            self.vc_lines[k].set_visible(on)
            if on:
                d = self.v2div(c, self.vcur[k])
                col = self.colors[c.index]
                self.vc_lines[k].set_ydata([d, d])
                self.vc_lines[k].set_color(col)
                self.vc_txt[k].set_y(d)
                self.vc_txt[k].set_color(contrast(col))
                self.vc_txt[k].get_bbox_patch().set_facecolor(col)
            self.vc_txt[k].set_visible(on and y0 <= (self.v2div(c, self.vcur[k]) if c else 0) <= y1)
        txt = self.cursor_text()
        self.readout.set_text(txt)
        self.readout.set_visible(bool(txt))

        if self.canvas is not None:
            self.canvas.draw_idle()
        if self.on_change:
            self.on_change()

    # -- mouse interaction (GUI)
    def attach(self, canvas, on_change=None, on_hover=None, on_pointer=None):
        self.canvas, self.on_change, self.on_hover, self.on_pointer = canvas, on_change, on_hover, on_pointer
        canvas.mpl_connect('button_press_event', self._press)
        canvas.mpl_connect('button_release_event', self._release)
        canvas.mpl_connect('motion_notify_event', self._motion)
        canvas.mpl_connect('scroll_event', self._scroll)
        canvas.mpl_connect('resize_event', self._resize)
        canvas.mpl_connect('figure_leave_event', lambda e: self.on_hover and self.on_hover(None, None))

    def _resize(self, e=None):
        self._ov_dirty = True
        self.layout()
        self._redraw()

    def _set_pointer(self, kind):
        if kind != self._pointer:
            self._pointer = kind
            if self.on_pointer:
                self.on_pointer(kind)

    @staticmethod
    def _mods(event):
        m = getattr(event, 'modifiers', None) or set()
        k = event.key or ''
        return {'shift': 'shift' in m or 'shift' in k, 'ctrl': 'ctrl' in m or 'control' in k or 'ctrl' in k}

    def _data_xy(self, e):
        return self.ax.transData.inverted().transform((e.x, e.y))

    def _hit(self, e):
        """Cursor line under the mouse: ('t', i), ('v', i) or None."""
        best, bd = None, self.GRAB_PX
        if self.tcur_on:
            for i, t in enumerate(self.tcur):
                d = abs(self.ax.transData.transform((t, 0))[0] - e.x)
                if d < bd:
                    best, bd = ('t', i), d
        c = self.vsrc()
        if self.vcur_on and c is not None:
            for i, v in enumerate(self.vcur):
                d = abs(self.ax.transData.transform((0, self.v2div(c, v)))[1] - e.y)
                if d < bd:
                    best, bd = ('v', i), d
        return best

    def _hit_gnd(self, e):
        """Trace whose ground marker (left edge) is under the mouse, or None."""
        best, bd = None, 15.0 ** 2
        y0, y1 = self.ax.get_ylim()
        bb = self.ax.bbox
        for c in self._markers():
            mx = bb.x0 + self._gx[c.index] * bb.width
            my = self.ax.transData.transform((0, float(np.clip(self._gnd_div(c), y0, y1))))[1]
            if abs(e.x - mx) > self.MARK_STEP * 0.55 + 2:         # stay within its own column
                continue
            d = (e.x - mx) ** 2 + ((e.y - my) * 1.3) ** 2
            if d < bd:
                best, bd = c.index, d
        return best

    def _nearest_trace(self, e):
        """Visible trace passing closest to the mouse."""
        x, y = self._data_xy(e)
        i = self.index_at(x)
        best, bd = None, None
        for c in self.shown():
            v = self.ydata(c)[i]
            if not np.isfinite(v):
                continue
            d = abs(v - y)
            if bd is None or d < bd:
                best, bd = c.index, d
        return best

    def _start_move(self, k, e):
        c = self._chan(k)
        y0, y1 = self.ax.get_ylim()
        shown_at = float(np.clip(self._gnd_div(c), y0, y1))    # where the marker is drawn
        self._drag = dict(kind='move', ch=k, y0=self._data_xy(e)[1], off0=shown_at - self._base_div(c))

    def _press(self, e):
        if not self.cap:
            return
        if e.button == 1 and e.inaxes is not self.ov:
            g = self._hit_gnd(e)
            if g is not None:
                if e.dblclick:                               # double-click a marker: back to its place
                    self._drag = None
                    self.set_user_offset(g, 0.0)
                else:
                    self._start_move(g, e)
                return
        if e.inaxes is self.ov and e.button == 1:
            self._drag = dict(kind='ov')
            self.center_at(e.xdata)
            return
        if e.inaxes is not self.ax:
            return
        if e.dblclick and e.button == 1:
            self._drag = None
            self.fit()
            return
        hit = self._hit(e) if e.button == 1 else None
        if e.button == 1 and not hit and self._mods(e)['ctrl']:
            k = self._nearest_trace(e)                       # Ctrl+drag on a trace moves it
            if k is not None:
                self._start_move(k, e)
                return
        if hit:
            self._drag = dict(kind='cursor', which=hit)
        elif e.button == 2:                                  # middle-drag: slide along time
            self._drag = dict(kind='pan', x=e.x, y=e.y, xlim=self.ax.get_xlim(), ylim=self.ax.get_ylim(),
                              moved=False)
        elif e.button == 1:
            self._drag = dict(kind='box', x=e.x, y=e.y, xd=e.xdata, yd=e.ydata)
        elif e.button == 3:
            self._drag = dict(kind='back')

    def _motion(self, e):
        d = self._drag
        if not self.cap:
            return
        if d is None:
            if self._hit_gnd(e) is not None:
                self._set_pointer('gnd')
                if self.on_hover:
                    self.on_hover(e.xdata if e.inaxes is self.ax else None, e.ydata)
            elif e.inaxes is self.ax:
                h = self._hit(e)
                self._set_pointer(('cursor_' + h[0]) if h else self.tool)
                if self.on_hover:
                    self.on_hover(e.xdata, e.ydata)
            elif e.inaxes is self.ov:
                self._set_pointer('ov')
                if self.on_hover:
                    self.on_hover(None, None)
            else:
                self._set_pointer('arrow')
                if self.on_hover:
                    self.on_hover(None, None)
            return
        kind = d['kind']
        if kind == 'move':
            self.set_user_offset(d['ch'], d['off0'] + self._data_xy(e)[1] - d['y0'])
        elif kind == 'ov':
            x = self.ov.transData.inverted().transform((e.x, e.y))[0]
            self.center_at(x)
        elif kind == 'cursor':
            x, y = self._data_xy(e)
            x0, x1 = self.ax.get_xlim()
            y0, y1 = self.ax.get_ylim()
            typ, i = d['which']
            if typ == 't':
                self.tcur[i] = float(np.clip(x, x0, x1))
            else:
                self.vcur[i] = self.div2v(self.vsrc(), float(np.clip(y, y0, y1)))
            self.refresh(lines=False)
            if self.on_hover:
                self.on_hover(e.xdata, e.ydata)
        elif kind == 'pan':
            if abs(e.x - d['x']) + abs(e.y - d['y']) > 3:
                d['moved'] = True
            bb = self.ax.bbox
            x0, x1 = d['xlim']
            y0, y1 = d['ylim']
            dx = (e.x - d['x']) * (x1 - x0) / bb.width
            self.ax.set_xlim(*self._clamp_x(x0 - dx, x1 - dx))      # time only: volts stay put
            self.refresh()
        elif kind == 'box':
            x, y = self._data_xy(e)
            x0, x1 = self.ax.get_xlim()
            y0, y1 = self.ax.get_ylim()
            x, y = float(np.clip(x, x0, x1)), float(np.clip(y, y0, y1))
            thin = abs(e.y - d['y']) < 12                     # thin box: zoom time only
            ya, yb = (y0, y1) if thin else (d['yd'], y)
            self.zbox.set_bounds(min(d['xd'], x), min(ya, yb), abs(x - d['xd']), abs(yb - ya))
            self.zbox.set_visible(True)
            self.canvas.draw_idle()

    def _release(self, e):
        d, self._drag = self._drag, None
        if not d or not self.cap:
            return
        if d['kind'] == 'box':
            self.zbox.set_visible(False)
            if abs(e.x - d['x']) > 5:
                x, y = self._data_xy(e)
                if abs(e.y - d['y']) < 12:
                    self.zoom_to(d['xd'], x)
                else:
                    self.zoom_to(d['xd'], x, d['yd'], y)
            elif abs(e.y - d['y']) > 12:                       # tall, narrow box: volts only
                x, y = self._data_xy(e)
                self.push_history()
                self.ax.set_ylim(min(d['yd'], y), max(d['yd'], y))
                self.refresh()
            elif self.canvas is not None:
                self.canvas.draw_idle()
        elif d['kind'] == 'back':
            self.zoom_back()

    def _scroll(self, e):
        if not self.cap or e.inaxes is not self.ax:
            return
        f = 0.8 if e.button == 'up' else 1.25
        m = self._mods(e)
        if m['shift']:
            self.zoom_y(f, e.ydata)
        elif m['ctrl']:
            self.zoom_x(f, e.xdata)
        else:
            self.wheel_zoom(f, e.xdata, e.ydata)

    def wheel_zoom(self, f, x=None, y=None):
        """Wheel: zoom time; past the whole capture, zooming out continues in volts (to see
        traces that go off the screen), and zooming in first comes back to the normal 8 divisions."""
        x0, x1 = self.ax.get_xlim()
        y0, y1 = self.ax.get_ylim()
        a, b = self.full_range()
        full_t = (x1 - x0) >= (b - a) * 0.999
        tall = (y1 - y0) > 2 * self.NDIV_Y + 1e-6
        if f > 1 and full_t:
            self.zoom_y(f, 0.0 if y is None else y)
        elif f < 1 and tall:
            n0, n1 = (y0 - 0.0) * f, (y1 - 0.0) * f
            if n1 - n0 <= 2 * self.NDIV_Y:
                self.ax.set_ylim(-self.NDIV_Y, self.NDIV_Y)         # back to the normal screen
            else:
                c = 0.0 if y is None else y
                self.ax.set_ylim(c - (c - y0) * f, c + (y1 - c) * f)
            self.refresh()
        else:
            self.zoom_x(f, x)


# ---------------------------------------------------------------- export
def export_csv(cap, out, math=None):
    chans = list(cap.chans) + ([math] if math is not None else [])
    cols = [cap.t] + [c.volts for c in chans]
    head = 'time_s,' + ','.join((c.name.lower() + '_volts') if c.index < 2 else
                                ('math_' + c.op + ('_' + c.unit.replace('²', '2') if c.unit not in ('', RATIO) else '')) for c in chans)
    np.savetxt(out, np.column_stack(cols), delimiter=',', header=head, comments='',
               fmt=['%.9g'] + ['%.5g'] * len(chans))


def render_png(cap, out, screen=False, size=(13, 6), dpi=120, theme='dark', math_op='off'):
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    fig = Figure(figsize=size, dpi=dpi)
    FigureCanvasAgg(fig)
    p = ScopePlot(fig, overview=False, theme=theme)
    p.screen_mode = screen
    p.set_capture(cap, math_op)
    fig.savefig(out, facecolor=fig.get_facecolor())
    return out


def describe(cap):
    lines = []
    for c in cap.chans:
        lines.append('%s: %s/div, probe x%g, %s coupling, zero code %+g, screen position %+.2f div%s' % (
            c.name, eng(c.vdiv, 'V'), c.probe, 'AC' if c.ac else 'DC', c.off, c.screen_div,
            '' if c.calibrated else ', NOT calibrated'))
    lines.append('fs = %sSa/s per channel, time/div = %s, trigger index = %d, %d samples/channel = %s (%.2f div)' % (
        eng(cap.fs, ''), eng(cap.tdiv, 's'), cap.trig, cap.N, eng(cap.duration, 's'), cap.duration / cap.tdiv))
    lines += ['warning: ' + w for w in cap.warnings]
    return '\n'.join(lines)


# ---------------------------------------------------------------- settings
def _settings_path():
    base = os.environ.get('APPDATA') or os.path.expanduser('~/.config')
    return os.path.join(base, 'OSCRawViewer', 'settings.json')


def load_settings():
    try:
        with open(_settings_path(), 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(s):
    try:
        p = _settings_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        text = json.dumps(s, indent=1)
        with open(p, 'w', encoding='utf-8') as f:
            f.write(text)
    except Exception:
        pass


def fit_geometry(saved, sw, sh):
    """Window geometry 'WxH+X+Y' that fits the screen (sw x sh). Uses the saved one when it still fits."""
    work_h = sh - 48                                        # leave room for the taskbar
    w, h = min(1440, int(sw * 0.9)), min(900, int(work_h * 0.92))
    import re
    m = re.match(r'^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$', saved or '')
    if m:
        W, H, X, Y = map(int, m.groups())
        if 600 <= W <= sw and 400 <= H <= work_h and -8 <= X and X + W <= sw + 8 and 0 <= Y and Y + H <= work_h + 8:
            return '%dx%d+%d+%d' % (W, H, X, Y)
    return '%dx%d+%d+%d' % (w, h, max(0, (sw - w) // 2), max(0, (work_h - h) // 2))


# ---------------------------------------------------------------- GUI
SHORTCUTS = """FILES
  Ctrl+O            open a capture
  PgUp / PgDn       previous / next capture in the folder
  Ctrl+E / Ctrl+S   export CSV / save PNG

ZOOM AND MOVE THE VIEW
  left-drag         draw a box over a zone to zoom into it
                    thin box = time only, narrow tall box = volts only
                    (dragging never moves the graticule)
  middle-drag       slide along time
  wheel             zoom time at the mouse. At the whole capture, wheel
                    down keeps zooming out in volts, to see traces that go
                    off the screen; wheel up comes back to the normal screen
  Shift+wheel       zoom volts only     Ctrl+wheel: zoom time only
  right-click / Backspace   zoom back (undo zoom)
  double-click / Home       fit whole capture
  overview strip    click or drag to move the view
  Left / Right      scroll the view

MOVE A TRACE UP / DOWN (each trace on its own)
  drag the coloured  1>  2>  M>  marker left of the plot up or down
                    (markers at the same level are put side by side)
  Move CH1 / CH2    ▼ ▲ 0 buttons in the side panel (MATH: in its section)
  A trace's 0 marker always stays inside the view, so it can be grabbed.
  Ctrl+drag         on a trace: moves the trace closest to the mouse
  double-click a marker   put that trace back in its place
  R / ⟲ Reset       back to the capture as loaded: traces in place,
                    whole capture (zoom reset), MATH scale reset
  The trace, its 0 marker, its scale and its voltage cursors move
  together; measured values do not change.

MATH
  M                 MATH trace on / off (side panel: choose the operation)
  CH1 + CH2   CH1 − CH2   CH2 − CH1   CH1 × CH2   CH1 ÷ CH2   CH2 ÷ CH1
  [ < ]  [ > ]      MATH scale per division (side panel)
                    starts at the source channels' V/div, like a scope
  Fit               scale MATH to fill the screen (small differences
                    look big and noisy at a fine scale)
  [ ▼ ]  [ ▲ ]  0   move MATH down / up, or drag its M> marker
  Scale: Math       MATH has its own V/div (◀ ▶ Fit); its volts scale is
                    shown in green on the right of the plot
  Scale: Channels   MATH uses the channels' V/div (CH1's, or CH2's if CH1
                    is hidden). For + and − only (× and ÷ are not volts).
  In both, MATH moves up / down on its own (M> marker or ▼ ▲).
  Units: V for + and −, V² for ×, no unit for ÷ (ratio). For ÷, samples
  where the divisor is about 0 V are left out (gaps in the trace).
  MATH needs a capture with both CH1 and CH2.

CURSORS
  T                 time cursors on / off  (T1, T2: Δt, 1/Δt, values)
  V                 voltage cursors on / off  (V1, V2: Δ)
                    choose CH1 / CH2 / MATH in the side panel
  C                 bring the cursors into the view
  Esc               turn the cursors off
  drag a cursor line to move it

DISPLAY
  1 / 2             show / hide CH1 / CH2
  F                 show / hide the file list
  K                 colours: trace colours (16 each) and graticule
  G                 graticule: dark / white
  S                 switch between True volts and Screen:

  True volts   The vertical position you set on the meter is removed:
               each trace is drawn at its real voltage, 0 V is the
               centre line for every channel. Best to read voltages.

  Screen       The vertical position you set on the meter is kept:
               traces sit exactly where they were on the meter screen
               when the capture was saved. Each channel's 0 V is at its
               coloured marker on the left edge.

  Both modes give the same voltages in measurements, cursors, the mouse
  readout and CSV export; only where the traces are drawn changes.

CAPTURE INFO (side panel)
  Record length     points saved per channel
  Record buffer     size of the meter's record buffer, in points
  Trigger           triggered / rolling and the trigger point. The trigger
                    voltage level is not saved in RAW files by the meter,
                    so it cannot be drawn.

SETTINGS
  Everything is saved automatically and comes back at the next start:
  window, colours, graticule, channels, trace positions, MATH operation
  and scale, cursors, tool, mode, file list, and the last capture."""


def ui_color(c):
    """Trace colour as shown on the dark window UI (black traces shown light grey)."""
    return '#cfd3da' if luminance(c) < 0.18 else c


def run_gui(path=None, fs=None, tdiv=None):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    import matplotlib
    matplotlib.use('TkAgg')
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

    if sys.platform == 'win32':
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)      # Windows 8.1+
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()        # Windows 7
            except Exception:
                pass
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('OpenOSC.RawViewer')
        except Exception:
            pass

    UI = 'Segoe UI' if sys.platform == 'win32' else 'DejaVu Sans'
    MONO = 'Consolas' if sys.platform == 'win32' else 'DejaVu Sans Mono'
    POINTERS = {'zoom': 'crosshair', 'pan': 'fleur', 'cursor_t': 'sb_h_double_arrow',
                'cursor_v': 'sb_v_double_arrow', 'ov': 'hand2', 'gnd': 'sb_v_double_arrow', 'arrow': ''}
    TRACE_NAMES = ['CH1', 'CH2', 'MATH']

    class ScrollPanel:
        """Vertical scrolling container: the side panel never loses its bottom on small screens."""
        def __init__(self, parent, width):
            self.outer = ttk.Frame(parent, style='Panel.TFrame', width=width)
            self.outer.pack_propagate(False)
            self.canvas = tk.Canvas(self.outer, bg=PANEL, highlightthickness=0, bd=0)
            self.vs = ttk.Scrollbar(self.outer, orient='vertical', command=self.canvas.yview)
            self.inner = ttk.Frame(self.canvas, style='Panel.TFrame')
            self.win = self.canvas.create_window(0, 0, window=self.inner, anchor='nw')
            self.inner.bind('<Configure>', lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
            self.canvas.bind('<Configure>', lambda e: self.canvas.itemconfigure(self.win, width=e.width))
            self.canvas.configure(yscrollcommand=self._set)
            self.canvas.pack(side='left', fill='both', expand=True)
            self._shown = False
            self.outer.bind('<Enter>', lambda e: self.canvas.bind_all('<MouseWheel>', self._wheel))
            self.outer.bind('<Leave>', lambda e: self.canvas.unbind_all('<MouseWheel>'))

        def _set(self, a, b):
            need = float(a) > 0 or float(b) < 1
            if need and not self._shown:
                self.vs.pack(side='right', fill='y', before=self.canvas)
                self._shown = True
            elif not need and self._shown:
                self.vs.pack_forget()
                self._shown = False
            self.vs.set(a, b)

        def _wheel(self, e):
            if self._shown:
                self.canvas.yview_scroll(int(-e.delta / 120) or (-1 if e.delta > 0 else 1), 'units')

    class App:
        def __init__(self, root):
            self.root = root
            self.cap = None
            self.files, self.folder = [], None
            self.fs_override, self.tdiv_override = fs, tdiv
            self.settings = load_settings()
            self.graticule = self.settings.get('graticule', 'dark')
            if self.graticule not in THEMES:
                self.graticule = 'dark'
            self.colorsets = {th: valid_colors(self.settings.get('colors_' + th), th) for th in THEMES}
            if self.settings.get('colors_rev', 1) < 2:          # MATH default became green
                for th, old in (('dark', '#eb2f96'), ('white', '#eb2f96')):
                    if self.colorsets[th][2] == old:
                        self.colorsets[th][2] = DEFAULT_COLORS[th][2]
                self.settings['colors_rev'] = 2
            mv = self.settings.get('math_vdiv')
            self.math_vdiv = float(mv) if isinstance(mv, (int, float)) and mv > 0 else None
            self._save_job = None
            self._colored = []                      # (widget, trace index) recoloured with the traces
            self._meas_job = None
            self._listbox_guard = False
            self._colors_win = None
            self._style()
            self._build()
            self._menus()
            self._keys()
            self.apply_ui_colors()
            root.protocol('WM_DELETE_WINDOW', self.close)

        # ---- look
        def _style(self):
            r = self.root
            r.title(APP_TITLE)
            r.configure(bg=BG)
            sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
            r.geometry(fit_geometry(self.settings.get('geometry', ''), sw, sh))
            r.minsize(min(860, sw - 40), min(520, sh - 100))
            # always start maximized; the geometry above is the size used when the user restores the window
            try:
                if sys.platform == 'win32':
                    r.state('zoomed')
                else:
                    r.attributes('-zoomed', True)
            except Exception:
                pass
            try:
                if sys.platform == 'win32':
                    r.iconbitmap(default=resource_path('osc_raw_viewer.ico'))
                else:
                    r.iconphoto(True, tk.PhotoImage(file=resource_path('osc_raw_viewer.png')))
            except Exception:
                pass
            self.style = st = ttk.Style(r)
            st.theme_use('clam')
            st.configure('.', background=BG, foreground=FG, fieldbackground=PANEL_2, bordercolor=BORDER,
                         lightcolor=BG, darkcolor=BG, troughcolor=PANEL, focuscolor=BG, font=(UI, 9))
            st.configure('TFrame', background=BG)
            st.configure('Panel.TFrame', background=PANEL)
            st.configure('Status.TFrame', background=PANEL)
            st.configure('TLabel', background=BG, foreground=FG)
            st.configure('Tb.TLabel', background=BG, foreground=MUTED, font=(UI, 8))
            st.configure('Panel.TLabel', background=PANEL, foreground=FG)
            st.configure('Muted.TLabel', background=PANEL, foreground=MUTED)
            st.configure('Status.TLabel', background=PANEL, foreground=MUTED, font=(UI, 9))
            st.configure('StatusMono.TLabel', background=PANEL, foreground=FG, font=(MONO, 9))
            st.configure('Head.TLabel', background=PANEL, foreground=MUTED, font=(UI, 8, 'bold'))
            st.configure('Value.TLabel', background=PANEL, foreground=FG, font=(MONO, 9))
            st.configure('Hint.TLabel', background=PANEL, foreground='#6b7382', font=(UI, 8))
            st.configure('TButton', background=PANEL_2, foreground=FG, borderwidth=0, focusthickness=0,
                         padding=(9, 4), relief='flat')
            st.map('TButton', background=[('disabled', PANEL), ('pressed', BORDER), ('active', '#2b303a')],
                   foreground=[('disabled', '#565e6b')])
            st.configure('Small.TButton', padding=(6, 2), font=(UI, 8))
            st.configure('Accent.TButton', background=ACCENT, foreground='#121212', font=(UI, 9, 'bold'))
            st.map('Accent.TButton', background=[('pressed', '#c9ad10'), ('active', '#ffe24a')])
            st.configure('TMenubutton', background=PANEL_2, foreground=FG, borderwidth=0, padding=(9, 4),
                         arrowcolor=MUTED, relief='flat')
            st.map('TMenubutton', background=[('disabled', PANEL), ('active', '#2b303a')],
                   foreground=[('disabled', '#565e6b')])
            st.configure('TCombobox', fieldbackground=PANEL_2, background=PANEL_2, foreground=FG,
                         arrowcolor=MUTED, bordercolor=BORDER, lightcolor=PANEL_2, darkcolor=PANEL_2,
                         selectbackground=PANEL_2, selectforeground=FG, padding=(6, 2))
            st.map('TCombobox', fieldbackground=[('readonly', PANEL_2), ('disabled', PANEL)],
                   foreground=[('disabled', '#565e6b')], selectbackground=[('readonly', PANEL_2)],
                   selectforeground=[('readonly', FG)], background=[('active', '#2b303a')])
            r.option_add('*TCombobox*Listbox.background', PANEL_2)
            r.option_add('*TCombobox*Listbox.foreground', FG)
            r.option_add('*TCombobox*Listbox.selectBackground', '#424a59')
            r.option_add('*TCombobox*Listbox.selectForeground', FG)
            st.configure('Seg.Toolbutton', background=PANEL_2, foreground=MUTED, padding=(9, 4),
                         borderwidth=0, relief='flat', font=(UI, 9))
            st.map('Seg.Toolbutton', background=[('selected', '#424a59'), ('active', '#2b303a')],
                   foreground=[('disabled', '#565e6b'), ('selected', FG)])
            for i in range(3):
                for base, pad, size in (('CH%d.Toolbutton', (9, 4), 9), ('CH%dSmall.Toolbutton', (6, 1), 8)):
                    st.configure(base % (i + 1), background=PANEL_2, foreground=MUTED, padding=pad, borderwidth=0,
                                 relief='flat', font=(UI, size, 'bold'))
            st.configure('Vertical.TScrollbar', background=PANEL_2, troughcolor=PANEL, bordercolor=PANEL,
                         arrowcolor=MUTED, lightcolor=PANEL_2, darkcolor=PANEL_2, gripcount=0)
            st.map('Vertical.TScrollbar', background=[('active', '#39404d')])

        def apply_ui_colors(self):
            """Recolour the window's channel labels/buttons after a colour change."""
            cols = self.plot.colors
            for i in range(3):
                c = ui_color(cols[i])
                for base in ('CH%d.Toolbutton', 'CH%dSmall.Toolbutton'):
                    self.style.map(base % (i + 1), background=[('selected', '#353b46'), ('active', '#2b303a')],
                                   foreground=[('disabled', '#4a515d'), ('selected', c)])
            for w, k in self._colored:
                try:
                    w.configure(foreground=ui_color(cols[k]))
                except Exception:
                    pass

        # ---- layout
        def _build(self):
            r = self.root
            tb = ttk.Frame(r, padding=(10, 7))
            tb.pack(side='top', fill='x')
            ttk.Button(tb, text='Open…', style='Accent.TButton', command=self.open_dialog).pack(side='left')
            self.b_prev = ttk.Button(tb, text='◀', width=2, command=lambda: self.step_file(-1))
            self.b_prev.pack(side='left', padx=(6, 1))
            self.b_next = ttk.Button(tb, text='▶', width=2, command=lambda: self.step_file(1))
            self.b_next.pack(side='left')
            self.mb_export = ttk.Menubutton(tb, text='Export')
            m = tk.Menu(self.mb_export, tearoff=0)
            m.add_command(label='CSV (all samples)…', accelerator='Ctrl+E', command=self.export_csv)
            m.add_command(label='PNG (current view)…', accelerator='Ctrl+S', command=self.export_png)
            m.add_separator()
            m.add_command(label='Header inspector…', command=self.show_header)
            self.mb_export['menu'] = m
            self.mb_export.pack(side='left', padx=(6, 0))

            def sep():
                ttk.Separator(tb, orient='vertical').pack(side='left', fill='y', padx=10)

            sep()
            ttk.Label(tb, text='MOUSE', style='Tb.TLabel').pack(side='left', padx=(0, 6))
            self.v_tool = tk.StringVar(value='zoom')        # left-drag = select a zone to zoom
            self.r_zoom = ttk.Label(tb, text='drag = zoom box', style='Tb.TLabel')
            self.r_zoom.pack(side='left')
            self.b_back = ttk.Button(tb, text='↶ Back', command=self.zoom_back)
            self.b_back.pack(side='left', padx=(8, 1))
            self.b_fit = ttk.Button(tb, text='Fit', command=self.fit)
            self.b_fit.pack(side='left', padx=(1, 1))
            self.b_reset = ttk.Button(tb, text='⟲ Reset', command=self.reset_positions)
            self.b_reset.pack(side='left')
            sep()
            ttk.Label(tb, text='CURSORS', style='Tb.TLabel').pack(side='left', padx=(0, 6))
            self.v_tcur = tk.BooleanVar(value=bool(self.settings.get('tcur', False)))
            self.v_vcur = tk.BooleanVar(value=bool(self.settings.get('vcur', False)))
            self.c_tcur = ttk.Checkbutton(tb, text='┃┃ Time', style='Seg.Toolbutton', variable=self.v_tcur,
                                          command=self.tcur_changed)
            self.c_tcur.pack(side='left')
            self.c_vcur = ttk.Checkbutton(tb, text='═ Volts', style='Seg.Toolbutton', variable=self.v_vcur,
                                          command=self.vcur_changed)
            self.c_vcur.pack(side='left', padx=(1, 0))

            # right side of toolbar
            self.v_screen = tk.BooleanVar(value=self.settings.get('screen', False))
            self.r_screen = ttk.Radiobutton(tb, text='Screen', style='Seg.Toolbutton', value=True,
                                            variable=self.v_screen, command=self.mode_changed)
            self.r_screen.pack(side='right')
            self.r_volts = ttk.Radiobutton(tb, text='True volts', style='Seg.Toolbutton', value=False,
                                           variable=self.v_screen, command=self.mode_changed)
            self.r_volts.pack(side='right')
            ttk.Separator(tb, orient='vertical').pack(side='right', fill='y', padx=10)
            self.b_colors = ttk.Button(tb, text='🎨 Colours', command=self.open_colors)
            self.b_colors.pack(side='right')
            ttk.Separator(tb, orient='vertical').pack(side='right', fill='y', padx=10)
            vis = self.settings.get('visible', [True, True])
            self.v_ch = [tk.BooleanVar(value=bool(vis[0]) if len(vis) > 0 else True),
                         tk.BooleanVar(value=bool(vis[1]) if len(vis) > 1 else True)]
            self.c_ch = [None, None]
            for k in (1, 0):
                cb = ttk.Checkbutton(tb, text='CH%d' % (k + 1), style='CH%d.Toolbutton' % (k + 1),
                                     variable=self.v_ch[k], command=lambda k=k: self.toggle_channel(k))
                cb.pack(side='right', padx=(1, 0))
                self.c_ch[k] = cb
            ttk.Label(tb, text='SHOW', style='Tb.TLabel').pack(side='right', padx=(0, 6))

            # status bar (packed before the body so it always stays visible)
            sb = ttk.Frame(r, style='Status.TFrame', padding=(10, 4))
            sb.pack(side='bottom', fill='x')
            self.v_status = tk.StringVar(value='Ready  ·  F1: shortcuts')
            self.v_hover = tk.StringVar(value='')
            ttk.Label(sb, textvariable=self.v_status, style='Status.TLabel').pack(side='left')
            ttk.Label(sb, textvariable=self.v_hover, style='StatusMono.TLabel').pack(side='right')

            body = ttk.Frame(r)
            body.pack(side='top', fill='both', expand=True)

            # left: files in folder
            self.left = left = ttk.Frame(body, style='Panel.TFrame', width=190)
            left.pack_propagate(False)
            ttk.Label(left, text='FILES', style='Head.TLabel').pack(anchor='w', padx=12, pady=(12, 2))
            self.v_folder = tk.StringVar(value='No folder')
            ttk.Label(left, textvariable=self.v_folder, style='Muted.TLabel', wraplength=165,
                      font=(UI, 8)).pack(anchor='w', padx=12, pady=(0, 6))
            ttk.Label(left, text='PgUp / PgDn · F: hide', style='Hint.TLabel').pack(
                side='bottom', anchor='w', padx=12, pady=6)
            lf = ttk.Frame(left, style='Panel.TFrame')
            lf.pack(fill='both', expand=True, padx=(6, 0))
            self.lb = tk.Listbox(lf, bg=PANEL, fg=FG, selectbackground='#39404d', selectforeground=ACCENT,
                                 highlightthickness=0, bd=0, activestyle='none', font=(MONO, 9),
                                 exportselection=False, height=4)
            vs = ttk.Scrollbar(lf, orient='vertical', command=self.lb.yview)
            self.lb.configure(yscrollcommand=vs.set)
            vs.pack(side='right', fill='y')
            self.lb.pack(side='left', fill='both', expand=True)
            self.lb.bind('<<ListboxSelect>>', self.list_selected)

            # right: info (scrollable)
            self.right = ScrollPanel(body, 330)
            p = self.right.inner
            self.v_cap = self._table(self._section(p, 'Capture'),
                                     ['Sample rate', 'Time/div', 'Record length', 'Record buffer', 'Duration',
                                      'Trigger', 'File'], [None])
            self.v_chn = self._table(self._section(p, 'Channels'),
                                     ['Volts/div', 'Probe', 'Coupling', 'Position', 'Moved'],
                                     [('CH1', 0), ('CH2', 1)])
            mvf = ttk.Frame(p, style='Panel.TFrame')            # move CH1 / CH2 with buttons
            mvf.pack(fill='x', padx=12, pady=(4, 0))
            self.b_chmove = []
            for k in (0, 1):
                l = ttk.Label(mvf, text='Move CH%d' % (k + 1), style='Muted.TLabel')
                l.grid(row=0, column=4 * k, sticky='w', padx=(0 if k == 0 else 14, 4))
                self._colored.append((l, k))
                for j, (txt, d) in enumerate((('▼', -0.2), ('▲', 0.2), ('0', None))):
                    b = ttk.Button(mvf, text=txt, width=2, style='Small.TButton',
                                   command=lambda k=k, d=d: self.chan_move(k, d))
                    b.grid(row=0, column=4 * k + 1 + j, padx=1)
                    self.b_chmove.append((k, b))

            # MATH
            hdr = ttk.Frame(p, style='Panel.TFrame')
            hdr.pack(fill='x', padx=12, pady=(12, 3))
            lbl = ttk.Label(hdr, text='MATH', style='Head.TLabel')
            lbl.pack(side='left')
            self._colored.append((lbl, 2))
            self.v_mathnote = tk.StringVar(value='')
            ttk.Label(hdr, textvariable=self.v_mathnote, style='Hint.TLabel').pack(side='left', padx=(8, 0))
            mf = ttk.Frame(p, style='Panel.TFrame')
            mf.pack(fill='x', padx=12)
            self.v_math = tk.StringVar(value=self.settings.get('math', 'off'))
            if self.v_math.get() not in MATH_LABEL:
                self.v_math.set('off')
            self._math_last = self.v_math.get() if self.v_math.get() != 'off' else 'add'
            self.cb_math = ttk.Combobox(mf, state='readonly', width=16, values=[l for _, l in MATH_OPS])
            self.cb_math.current([k for k, _ in MATH_OPS].index(self.v_math.get()))
            self.cb_math.bind('<<ComboboxSelected>>', self.math_selected)
            self.cb_math.grid(row=0, column=0, columnspan=4, sticky='we', pady=(0, 4))
            self.v_mshared = tk.BooleanVar(value=bool(self.settings.get('math_shared', False)))
            sf = ttk.Frame(mf, style='Panel.TFrame')
            sf.grid(row=5, column=0, columnspan=5, sticky='w', pady=(4, 0))
            ttk.Label(sf, text='Scale', style='Muted.TLabel').pack(side='left', padx=(0, 6))
            self.r_mown = ttk.Radiobutton(sf, text='Math', style='Seg.Toolbutton', value=False,
                                          variable=self.v_mshared, command=self.math_shared_changed)
            self.r_mown.pack(side='left')
            self.r_mshared = ttk.Radiobutton(sf, text='Channels', style='Seg.Toolbutton', value=True,
                                             variable=self.v_mshared, command=self.math_shared_changed)
            self.r_mshared.pack(side='left')
            ttk.Label(mf, text='V/div', style='Muted.TLabel').grid(row=1, column=0, sticky='w')
            self.b_mdn = ttk.Button(mf, text='◀', width=2, style='Small.TButton',
                                    command=lambda: self.math_scale(-1))
            self.b_mdn.grid(row=1, column=1, sticky='e', padx=(6, 0))
            self.v_mscale = tk.StringVar(value='—')
            ttk.Label(mf, textvariable=self.v_mscale, style='Value.TLabel', width=11, anchor='center').grid(
                row=1, column=2)
            self.b_mup = ttk.Button(mf, text='▶', width=2, style='Small.TButton',
                                    command=lambda: self.math_scale(1))
            self.b_mup.grid(row=1, column=3, sticky='w')
            self.b_mauto = ttk.Button(mf, text='Fit', style='Small.TButton', command=self.math_auto)
            self.b_mauto.grid(row=1, column=4, sticky='w', padx=(4, 0))
            ttk.Label(mf, text='Position', style='Muted.TLabel').grid(row=2, column=0, sticky='w', pady=(3, 0))
            self.b_mpdn = ttk.Button(mf, text='▼', width=2, style='Small.TButton',
                                     command=lambda: self.math_move(-0.2))
            self.b_mpdn.grid(row=2, column=1, sticky='e', padx=(6, 0), pady=(3, 0))
            self.v_mmoved = tk.StringVar(value='—')
            ttk.Label(mf, textvariable=self.v_mmoved, style='Value.TLabel', width=11, anchor='center').grid(
                row=2, column=2, pady=(3, 0))
            self.b_mpup = ttk.Button(mf, text='▲', width=2, style='Small.TButton',
                                     command=lambda: self.math_move(0.2))
            self.b_mpup.grid(row=2, column=3, sticky='w', pady=(3, 0))
            self.b_mp0 = ttk.Button(mf, text='0', style='Small.TButton', command=lambda: self.math_move(None))
            self.b_mp0.grid(row=2, column=4, sticky='w', padx=(4, 0), pady=(3, 0))
            ttk.Label(mf, text='or drag the M> marker left of the plot', style='Hint.TLabel').grid(
                row=3, column=0, columnspan=5, sticky='w', pady=(2, 0))
            self.v_mshare_note = tk.StringVar(value='')
            ttk.Label(mf, textvariable=self.v_mshare_note, style='Hint.TLabel').grid(
                row=6, column=0, columnspan=5, sticky='w')
            mf.columnconfigure(0, weight=1)

            self.v_mtitle = tk.StringVar(value='MEASUREMENTS')
            f = self._section(p, '', var=self.v_mtitle)
            self.meas_rows = [('Vpp', 'vpp', 'V'), ('Max', 'vmax', 'V'), ('Min', 'vmin', 'V'),
                              ('Mean', 'mean', 'V'), ('RMS', 'rms', 'V'), ('Frequency', 'freq', 'Hz'),
                              ('Period', 'period', 's'), ('Duty', 'duty', '%')]
            self.v_meas = self._table(f, [m[0] for m in self.meas_rows], [('CH1', 0), ('CH2', 1), ('MATH', 2)])

            self.v_ttitle = tk.StringVar(value='TIME CURSORS · OFF (T)')
            f = self._section(p, '', var=self.v_ttitle)
            self.v_tc = self._table(f, ['T1', 'T2', 'Δt', '1/Δt'], [None])
            f = ttk.Frame(p, style='Panel.TFrame')
            f.pack(fill='x', padx=12, pady=(4, 0))
            self.v_tv = self._table(f, TRACE_NAMES, [('at T1', MUTED), ('at T2', MUTED), ('Δ', MUTED)],
                                    row_ch=[0, 1, 2])

            # voltage cursors section with source selector
            hdr = ttk.Frame(p, style='Panel.TFrame')
            hdr.pack(fill='x', padx=12, pady=(12, 3))
            self.v_vtitle = tk.StringVar(value='VOLTAGE CURSORS · OFF (V)')
            ttk.Label(hdr, textvariable=self.v_vtitle, style='Head.TLabel').pack(side='left')
            self.v_vsrc = tk.IntVar(value=self.settings.get('vsrc', 0) if self.settings.get('vsrc', 0) in (0, 1, 2) else 0)
            self.r_vsrc = [None, None, None]
            for k in (2, 1, 0):
                rb = ttk.Radiobutton(hdr, text=('M' if k == 2 else 'CH%d' % (k + 1)),
                                     style='CH%dSmall.Toolbutton' % (k + 1),
                                     value=k, variable=self.v_vsrc, command=self.vsrc_changed)
                rb.pack(side='right', padx=(1, 0))
                self.r_vsrc[k] = rb
            f = ttk.Frame(p, style='Panel.TFrame')
            f.pack(fill='x', padx=12)
            self.v_vc = self._table(f, ['V1', 'V2', 'Δ'], [None])
            bf = ttk.Frame(p, style='Panel.TFrame')
            bf.pack(fill='x', padx=12, pady=(8, 0))
            self.b_cview = ttk.Button(bf, text='Cursors to view (C)', style='Small.TButton',
                                      command=self.cursors_to_view)
            self.b_cview.pack(side='left')
            ttk.Label(p, text='Drag a cursor line to move it.\n'
                              'Drag a 1> 2> M> marker to move a trace (R: reset).\n'
                              'Zoom tool: drag a box · right-click: back\n'
                              'Wheel: zoom time · Shift+wheel: volts\n'
                              'Double-click: fit · F1: all shortcuts',
                      style='Hint.TLabel', justify='left').pack(anchor='w', padx=12, pady=(10, 10))

            # centre: plot  (small requested size, it expands to fill whatever space is left)
            self.center = center = ttk.Frame(body)
            self.fig = Figure(figsize=(4, 3), dpi=100)
            self.canvas = FigureCanvasTkAgg(self.fig, master=center)
            w = self.canvas.get_tk_widget()
            w.configure(bg=BG, highlightthickness=0, bd=0, width=400, height=300)
            w.pack(fill='both', expand=True)
            self.plot = ScopePlot(self.fig, overview=self.settings.get('overview', True),
                                  theme=self.graticule, colors=self.colorsets[self.graticule])
            self.plot.screen_mode = self.v_screen.get()
            self.plot.tool = 'zoom'
            self.plot.math_shared = self.v_mshared.get()
            offs = self.settings.get('offsets', [0, 0, 0])            # trace positions from last time
            if isinstance(offs, list) and len(offs) == 3:
                self.plot.user_off = [float(np.clip(o, -50, 50)) for o in offs]
            self.plot.tcur_on, self.plot.vcur_on = self.v_tcur.get(), self.v_vcur.get()
            self.plot.vcur_src = self.v_vsrc.get()
            self.plot.attach(self.canvas, on_change=self.schedule_measure, on_hover=self.hover,
                             on_pointer=self.set_pointer)

            self.v_files = tk.BooleanVar(value=self.settings.get('files', True))
            self.v_overview = tk.BooleanVar(value=self.settings.get('overview', True))
            self.v_grat = tk.StringVar(value=self.graticule)
            if self.v_files.get():
                left.pack(side='left', fill='y')
            self.right.outer.pack(side='right', fill='y')
            center.pack(side='left', fill='both', expand=True)
            self._enable(False)

        def _menus(self):
            r = self.root
            mb = tk.Menu(r)
            fm = tk.Menu(mb, tearoff=0)
            fm.add_command(label='Open…', accelerator='Ctrl+O', command=self.open_dialog)
            fm.add_command(label='Previous capture', accelerator='PgUp', command=lambda: self.step_file(-1))
            fm.add_command(label='Next capture', accelerator='PgDn', command=lambda: self.step_file(1))
            fm.add_separator()
            fm.add_command(label='Export CSV…', accelerator='Ctrl+E', command=self.export_csv)
            fm.add_command(label='Save PNG…', accelerator='Ctrl+S', command=self.export_png)
            fm.add_command(label='Header inspector…', command=self.show_header)
            fm.add_separator()
            fm.add_command(label='Exit', command=self.close)
            mb.add_cascade(label='File', menu=fm)
            vm = tk.Menu(mb, tearoff=0)
            vm.add_command(label='Fit whole capture', accelerator='Home', command=self.fit)
            vm.add_command(label='Zoom back', accelerator='Backspace', command=self.zoom_back)
            vm.add_separator()
            vm.add_checkbutton(label='Time cursors', accelerator='T', variable=self.v_tcur,
                               command=self.tcur_changed)
            vm.add_checkbutton(label='Voltage cursors', accelerator='V', variable=self.v_vcur,
                               command=self.vcur_changed)
            vm.add_command(label='Bring cursors into view', accelerator='C', command=self.cursors_to_view)
            vm.add_separator()
            mm = tk.Menu(vm, tearoff=0)
            for key, label in MATH_OPS:
                mm.add_radiobutton(label=label, value=key, variable=self.v_math,
                                   command=lambda: self.set_math(self.v_math.get()))
            vm.add_cascade(label='MATH', menu=mm)
            vm.add_command(label='Reset trace positions', accelerator='R', command=self.reset_positions)
            vm.add_separator()
            vm.add_radiobutton(label='True volts', value=False, variable=self.v_screen, command=self.mode_changed)
            vm.add_radiobutton(label='Screen position', accelerator='S', value=True, variable=self.v_screen,
                               command=self.mode_changed)
            vm.add_separator()
            vm.add_command(label='Colours…', accelerator='K', command=self.open_colors)
            gm = tk.Menu(vm, tearoff=0)
            gm.add_radiobutton(label='Dark', value='dark', variable=self.v_grat,
                               command=lambda: self.set_graticule(self.v_grat.get()))
            gm.add_radiobutton(label='White', value='white', variable=self.v_grat,
                               command=lambda: self.set_graticule(self.v_grat.get()))
            vm.add_cascade(label='Graticule', menu=gm)
            vm.add_checkbutton(label='File list', accelerator='F', variable=self.v_files, command=self.files_changed)
            vm.add_checkbutton(label='Overview strip', variable=self.v_overview, command=self.overview_changed)
            mb.add_cascade(label='View', menu=vm)
            hm = tk.Menu(mb, tearoff=0)
            hm.add_command(label='Keyboard and mouse…', accelerator='F1', command=self.show_shortcuts)
            hm.add_command(label='About', command=lambda: messagebox.showinfo(
                APP_TITLE, '%s\n\nViewer for OpenOSC RAW Captures\nFreeware by %s\n\n(ZOYI ZT-703S / ZT-706S)'
                           % (APP_TITLE, APP_AUTHOR)))
            mb.add_cascade(label='Help', menu=hm)
            r.configure(menu=mb)

        def _section(self, parent, title, var=None):
            if var is not None:
                ttk.Label(parent, textvariable=var, style='Head.TLabel').pack(anchor='w', padx=12, pady=(12, 3))
            else:
                ttk.Label(parent, text=title.upper(), style='Head.TLabel').pack(anchor='w', padx=12, pady=(12, 3))
            f = ttk.Frame(parent, style='Panel.TFrame')
            f.pack(fill='x', padx=12)
            return f

        def _table(self, f, rows, cols, row_ch=None):
            """cols: [(header, colour or trace index)] or [None]; row_ch: trace index per row label."""
            v = {}
            if any(cols):
                for j, (h, c) in enumerate(cols):
                    w = ttk.Label(f, text=h, style='Panel.TLabel', font=(UI, 8, 'bold'),
                                  foreground=c if isinstance(c, str) else MUTED)
                    w.grid(row=0, column=j + 1, sticky='e', padx=(8, 0))
                    if isinstance(c, int):
                        self._colored.append((w, c))
            for i, name in enumerate(rows):
                w = ttk.Label(f, text=name, style='Muted.TLabel')
                w.grid(row=i + 1, column=0, sticky='w', pady=0)
                if row_ch:
                    w.configure(font=(UI, 8, 'bold'))
                    self._colored.append((w, row_ch[i]))
                for j in range(len(cols)):
                    var = tk.StringVar(value='—')
                    ttk.Label(f, textvariable=var, style='Value.TLabel').grid(
                        row=i + 1, column=j + 1, sticky='e', padx=(8, 0))
                    v[(name, j)] = var
            f.columnconfigure(0, weight=1)
            return v

        def _keys(self):
            r = self.root

            def k(seq, fn):
                r.bind(seq, lambda e: fn())

            k('<Control-o>', self.open_dialog)
            k('<Control-e>', self.export_csv)
            k('<Control-s>', self.export_png)
            k('<Prior>', lambda: self.step_file(-1))
            k('<Next>', lambda: self.step_file(1))
            k('<Home>', self.fit)
            k('<BackSpace>', self.zoom_back)
            k('<F1>', self.show_shortcuts)
            k('<Left>', lambda: self.plot.pan_x(-0.1))
            k('<Right>', lambda: self.plot.pan_x(0.1))
            for s in ('<plus>', '<equal>', '<KP_Add>'):
                k(s, lambda: self.plot.zoom_x(0.8))
            for s in ('<minus>', '<KP_Subtract>'):
                k(s, lambda: self.plot.zoom_x(1.25))
            k('1', lambda: self._key_toggle(0))
            k('2', lambda: self._key_toggle(1))
            for ch, fn in (('s', self._key_mode), ('t', lambda: self._flip(self.v_tcur, self.tcur_changed)),
                           ('v', lambda: self._flip(self.v_vcur, self.vcur_changed)), ('c', self.cursors_to_view),
                           ('r', self.reset_positions), ('m', self.toggle_math), ('k', self.open_colors),
                           ('g', lambda: self.set_graticule('white' if self.graticule == 'dark' else 'dark')),
                           ('f', lambda: self._flip(self.v_files, self.files_changed, need_cap=False))):
                k(ch, fn)
                k(ch.upper(), fn)
            k('<Escape>', self.cursors_off)

        def _flip(self, var, fn, need_cap=True):
            if self.cap or not need_cap:
                var.set(not var.get())
                fn()

        def _set_tool(self, t):
            self.v_tool.set(t)
            self.tool_changed()

        def _key_toggle(self, k):
            if self.cap and self.plot._chan(k) is not None:
                self.v_ch[k].set(not self.v_ch[k].get())
                self.toggle_channel(k)

        def _key_mode(self):
            if self.cap:
                self.v_screen.set(not self.v_screen.get())
                self.mode_changed()

        def _has_two(self):
            return bool(self.cap) and self.plot._chan(0) is not None and self.plot._chan(1) is not None

        def _enable(self, on):
            for b in (self.mb_export, self.b_fit, self.b_back, self.b_reset, self.r_screen, self.r_volts,
                      self.c_tcur, self.c_vcur, self.b_cview):
                b.state(['!disabled'] if on else ['disabled'])
            for k in (0, 1):
                present = on and self.plot._chan(k) is not None
                self.c_ch[k].state(['!disabled'] if present else ['disabled'])
                self.r_vsrc[k].state(['!disabled'] if present else ['disabled'])
            for k, b in self.b_chmove:
                b.state(['!disabled'] if (on and self.plot._chan(k) is not None) else ['disabled'])
            two = on and self._has_two()
            self.cb_math.state(['!disabled', 'readonly'] if two else ['disabled'])
            self.v_mathnote.set('' if two or not on else 'needs CH1 and CH2')
            self.update_math_controls()
            self.update_nav()

        def update_math_controls(self):
            m = self.plot.math
            ref = self.plot.math_ref()
            own = m is not None and ref is None
            for b in (self.b_mdn, self.b_mup, self.b_mauto):
                b.state(['!disabled'] if own else ['disabled'])
            for b in (self.b_mpdn, self.b_mpup, self.b_mp0):
                b.state(['!disabled'] if m is not None else ['disabled'])
            for b in (self.r_mown, self.r_mshared):
                b.state(['!disabled'] if m is not None else ['disabled'])
            self.r_vsrc[2].state(['!disabled'] if m is not None else ['disabled'])
            if m is None:
                self.v_mscale.set('—')
            elif ref is not None:
                self.v_mscale.set('%s/div' % eng(self.plot.math_shared_vdiv(), m.unit, 3).strip())
            else:
                self.v_mscale.set('%s/div' % eng(m.vdiv, m.unit, 3).strip())
            note = ''
            if ref is not None and m.op == 'mul':
                note = 'Channels: CH1 V/div × CH2 V/div'
            elif ref is not None and m.op in ('div12', 'div21'):
                note = 'Channels: ratio of the channels\' V/div'
            self.v_mshare_note.set(note)

        def math_shared_changed(self):
            self.plot.set_math_shared(self.v_mshared.get())
            self.update_math_controls()
            self.schedule_measure()

        def update_nav(self):
            i = self.current_index()
            self.b_prev.state(['!disabled'] if i is not None and i > 0 else ['disabled'])
            self.b_next.state(['!disabled'] if i is not None and i < len(self.files) - 1 else ['disabled'])

        def set_pointer(self, kind):
            try:
                self.canvas.get_tk_widget().configure(cursor=POINTERS.get(kind, ''))
            except Exception:
                pass

        # ---- files
        def open_dialog(self):
            p = filedialog.askopenfilename(
                title='Open OpenOSC capture', initialdir=self.settings.get('last_dir') or os.getcwd(),
                filetypes=[('OpenOSC RAW capture', '*.RAW *.raw'), ('All files', '*.*')])
            if p:
                self.load(p)

        def scan_folder(self, folder):
            try:
                names = sorted((n for n in os.listdir(folder) if n.lower().endswith('.raw')), key=str.lower)
            except OSError:
                names = []
            self.folder, self.files = folder, [os.path.join(folder, n) for n in names]
            self._listbox_guard = True
            self.lb.delete(0, 'end')
            for n in names:
                self.lb.insert('end', n)
            self._listbox_guard = False
            self.v_folder.set('%s\n%d capture%s' % (folder, len(names), '' if len(names) == 1 else 's'))

        def current_index(self):
            if not self.cap:
                return None
            cur = os.path.normcase(os.path.abspath(self.cap.path))
            for i, p in enumerate(self.files):
                if os.path.normcase(os.path.abspath(p)) == cur:
                    return i
            return None

        def load(self, path):
            path = os.path.abspath(path)
            try:
                cap = load_raw(path, self.fs_override, self.tdiv_override)
            except Exception as ex:
                messagebox.showerror(APP_TITLE, 'Could not open file:\n\n%s' % ex)
                return
            self.cap = cap
            folder = os.path.dirname(path)
            if folder != self.folder:
                self.scan_folder(folder)
            self.settings['last_dir'] = folder
            i = self.current_index()
            if i is not None:
                self._listbox_guard = True
                self.lb.selection_clear(0, 'end')
                self.lb.selection_set(i)
                self.lb.see(i)
                self._listbox_guard = False
            for k in (0, 1):
                self.plot.visible[k] = self.v_ch[k].get()
            self.plot.vcur_src = self.v_vsrc.get()
            self.plot.set_capture(cap, self.v_math.get())
            if self.math_vdiv and self.plot.math is not None:
                self.plot.set_math_vdiv(self.math_vdiv)
            self.v_vsrc.set(self.plot.vsrc().index)
            self.settings['last_file'] = path
            self._enable(True)
            self.root.title('%s — %s' % (APP_TITLE, os.path.basename(path)))
            self.fill_info()
            msg = 'Loaded %s  (%s)' % (os.path.basename(path), '{:,} bytes'.format(cap.file_size))
            if self.v_math.get() != 'off' and self.plot.math is None:
                msg += '   ·  MATH needs CH1 and CH2'
            if cap.warnings:
                msg += '   ⚠ ' + '; '.join(cap.warnings)
            self.v_status.set(msg)

        def list_selected(self, e=None):
            if self._listbox_guard:
                return
            sel = self.lb.curselection()
            if sel and sel[0] != self.current_index():
                self.load(self.files[sel[0]])

        def step_file(self, d):
            i = self.current_index()
            if i is not None and 0 <= i + d < len(self.files):
                self.load(self.files[i + d])

        # ---- view
        def fit(self):
            if self.cap:
                self.plot.fit()

        def zoom_back(self):
            if self.cap:
                self.plot.zoom_back()

        def tool_changed(self):
            t = self.v_tool.get()
            self.settings['tool'] = t
            self.plot.set_tool(t)
            self.v_status.set('Drag a box over the zone to zoom in (thin box = time only) · right-click: back')

        def tcur_changed(self):
            self.plot.set_time_cursors(self.v_tcur.get())
            if not self.cap:
                self.v_tcur.set(False)

        def vcur_changed(self):
            self.plot.set_volt_cursors(self.v_vcur.get())
            if not self.cap:
                self.v_vcur.set(False)

        def vsrc_changed(self):
            self.plot.set_volt_source(self.v_vsrc.get())

        def cursors_to_view(self):
            if self.cap:
                self.plot.cursors_to_view()

        def reset_positions(self):
            """Reset button / R: back to the capture as it was loaded."""
            if self.cap:
                self.math_vdiv = None
                self.plot.reset_all()
                self.update_math_controls()
                self.v_status.set('Reset: traces in place, whole capture, normal volts scales')

        def cursors_off(self):
            if self.cap:
                self.v_tcur.set(False)
                self.v_vcur.set(False)
                self.plot.tcur_on = self.plot.vcur_on = False
                self.plot.refresh(lines=False)

        def toggle_channel(self, k):
            self.plot.set_channel_visible(k, self.v_ch[k].get())
            self.update_math_controls()

        def mode_changed(self):
            self.settings['screen'] = bool(self.v_screen.get())
            self.plot.set_screen_mode(self.v_screen.get())

        def files_changed(self):
            on = self.v_files.get()
            self.settings['files'] = on
            if on:
                self.left.pack(side='left', fill='y', before=self.right.outer)
            else:
                self.left.pack_forget()

        def overview_changed(self):
            self.settings['overview'] = bool(self.v_overview.get())
            self.plot.set_overview(self.v_overview.get())
            self.canvas.draw_idle()

        # ---- MATH
        def math_selected(self, e=None):
            self.set_math(MATH_OPS[self.cb_math.current()][0])

        def set_math(self, op):
            if op not in MATH_LABEL:
                op = 'off'
            if op != 'off':
                self._math_last = op
                if self.cap and not self._has_two():
                    self.v_status.set('MATH needs a capture with both CH1 and CH2')
            if op != self.v_math.get():
                self.math_vdiv = None                          # new operation: scale from the channels
            self.v_math.set(op)
            self.settings['math'] = op
            self.cb_math.current([k for k, _ in MATH_OPS].index(op))
            if self.cap:
                self.plot.set_math(op)
                self.v_vsrc.set(self.plot.vsrc().index)
            self.update_math_controls()

        def toggle_math(self):
            if self.cap and self._has_two():
                self.set_math('off' if self.plot.math is not None else self._math_last)

        def math_scale(self, d):
            m = self.plot.math
            if m is not None:
                self.math_vdiv = step_vdiv(m.vdiv, -d)          # ◀ = smaller trace (bigger V/div)
                self.plot.set_math_vdiv(self.math_vdiv)
                self.update_math_controls()

        def math_auto(self):
            m = self.plot.math
            if m is not None:                                    # zoom the scale onto the MATH signal
                self.math_vdiv = auto_vdiv(m.volts)
                self.plot.set_math_vdiv(self.math_vdiv)
                self.update_math_controls()

        def chan_move(self, k, d):
            if self.cap and self.plot._chan(k) is not None:
                self.plot.set_user_offset(k, 0.0 if d is None else self.plot.user_off[k] + d)

        def math_move(self, d):
            if self.plot.math is not None:
                self.plot.set_user_offset(2, 0.0 if d is None else self.plot.user_off[2] + d)

        # ---- colours
        def set_graticule(self, theme):
            if theme not in THEMES:
                return
            self.graticule = theme
            self.v_grat.set(theme)
            self.settings['graticule'] = theme
            self.plot.set_theme(theme, self.colorsets[theme])
            self.apply_ui_colors()
            if self._colors_win is not None:
                self._colors_win.rebuild()

        def set_trace_color(self, k, color):
            cs = self.colorsets[self.graticule]
            cs[k] = color
            self.settings['colors_' + self.graticule] = list(cs)
            self.plot.set_colors(cs)
            self.apply_ui_colors()

        def open_colors(self):
            if self._colors_win is not None:
                try:
                    self._colors_win.win.lift()
                    return
                except Exception:
                    self._colors_win = None
            self._colors_win = ColorsDialog(self)

        def show_shortcuts(self):
            w = tk.Toplevel(self.root)
            w.title('Keyboard and mouse')
            w.configure(bg=PANEL)
            w.transient(self.root)
            rows = max(15, min(SHORTCUTS.count('\n') + 2, (self.root.winfo_screenheight() - 160) // 17))
            t = tk.Text(w, bg=PANEL, fg=FG, bd=0, highlightthickness=0, font=(MONO, 9), padx=16, pady=12,
                        width=76, height=rows, wrap='none')
            ys = ttk.Scrollbar(w, orient='vertical', command=t.yview)
            t.configure(yscrollcommand=ys.set)
            t.tag_configure('h', foreground=ACCENT, font=(MONO, 9, 'bold'))
            for line in SHORTCUTS.split('\n'):
                t.insert('end', line + '\n', 'h' if line.isupper() or line.startswith('MOVE A TRACE') else ())
            t.configure(state='disabled')
            ys.pack(side='right', fill='y')
            t.pack(fill='both', expand=True)
            w.bind('<Escape>', lambda e: w.destroy())

        # ---- info panels
        def fill_info(self):
            c = self.cap
            self.v_cap[('Sample rate', 0)].set(eng(c.fs, 'Sa/s'))
            self.v_cap[('Time/div', 0)].set(eng(c.tdiv, 's'))
            self.v_cap[('Record length', 0)].set('{:,} pts/ch'.format(c.N))
            self.v_cap[('Record buffer', 0)].set('{:,} pts'.format(c.ring) if c.ring else '—')
            self.v_cap[('Duration', 0)].set('%s (%.1f div)' % (eng(c.duration, 's'), c.duration / c.tdiv))
            self.v_cap[('Trigger', 0)].set('rolling' if c.rolling else
                                           ('#%d · triggered' % c.trig) if (c.triggered and c.trig) else
                                           ('#%d' % c.trig) if c.trig else 'none (auto)')
            self.v_cap[('File', 0)].set('v%d · %s' % (c.version, c.layout))
            for k in (0, 1):
                ch = self.plot._chan(k)
                vals = ['—'] * 4 if ch is None else [
                    eng(ch.vdiv, 'V', 3), 'x%g' % ch.probe, 'AC' if ch.ac else 'DC',
                    '%+.2f div' % ch.screen_div]
                for name, val in zip(['Volts/div', 'Probe', 'Coupling', 'Position'], vals):
                    self.v_chn[(name, k)].set(val)

        def schedule_measure(self):
            if self._meas_job is not None:
                self.root.after_cancel(self._meas_job)
            self._meas_job = self.root.after(50, self.update_measurements)
            if self._save_job is not None:
                self.root.after_cancel(self._save_job)
            self._save_job = self.root.after(1500, self.save_state)

        def save_state(self):
            """Everything needed to come back to the same set-up next time."""
            self._save_job = None
            s = self.settings
            s['visible'] = [bool(v.get()) for v in self.v_ch]
            s['offsets'] = [round(float(o), 3) for o in self.plot.user_off]
            s['math'] = self.v_math.get()
            s['math_vdiv'] = self.math_vdiv
            s['tcur'], s['vcur'] = bool(self.v_tcur.get()), bool(self.v_vcur.get())
            s['vsrc'] = int(self.v_vsrc.get())
            s['screen'] = bool(self.v_screen.get())
            s.pop('tool', None)
            s['math_shared'] = bool(self.v_mshared.get())
            s['graticule'] = self.graticule
            for th in THEMES:
                s['colors_' + th] = list(self.colorsets[th])
            s['files'], s['overview'] = bool(self.v_files.get()), bool(self.v_overview.get())
            save_settings(s)

        def update_measurements(self):
            self._meas_job = None
            if not self.cap:
                return
            pl = self.plot
            i0, i1, where = pl.measure_range()
            self.v_mtitle.set('MEASUREMENTS · %s' % where.upper())
            for k in range(3):
                ch = pl._chan(k)
                m = measure(ch.volts[i0:i1], self.cap.fs, ch.vpc) if ch is not None else {}
                for label, key, unit in self.meas_rows:
                    x = m.get(key)
                    if unit == '%':
                        s = '—' if x is None else '%.1f %%' % (x * 100)
                    else:
                        s = eng(x, ch.unit if (unit == 'V' and ch is not None) else unit)
                    self.v_meas[(label, k)].set(s)
            for k in (0, 1):
                ch = pl._chan(k)
                self.v_chn[('Moved', k)].set('—' if ch is None else '%+.2f div' % pl.user_off[k])
            self.v_mmoved.set('%+.2f div' % pl.user_off[2] if pl.math is not None else '—')
            # time cursors
            on = pl.tcur_on
            self.v_ttitle.set('TIME CURSORS' + ('' if on else ' · OFF (T)'))
            dt = pl.tcur[1] - pl.tcur[0]
            self.v_tc[('T1', 0)].set(eng(pl.tcur[0], 's') if on else '—')
            self.v_tc[('T2', 0)].set(eng(pl.tcur[1], 's') if on else '—')
            self.v_tc[('Δt', 0)].set(eng(dt, 's') if on else '—')
            self.v_tc[('1/Δt', 0)].set(eng(1 / abs(dt), 'Hz') if on and dt else '—')
            for k, name in enumerate(TRACE_NAMES):
                ch = pl._chan(k)
                if on and ch is not None:
                    a = ch.volts[pl.index_at(pl.tcur[0])]
                    b = ch.volts[pl.index_at(pl.tcur[1])]
                    vals = (eng(a, ch.unit), eng(b, ch.unit), eng(b - a, ch.unit))
                else:
                    vals = ('—', '—', '—')
                for j in range(3):
                    self.v_tv[(name, j)].set(vals[j])
            # voltage cursors
            src = pl.vsrc()
            self.v_vtitle.set('VOLTAGE CURSORS' + ('' if pl.vcur_on else ' · OFF (V)'))
            on = pl.vcur_on and src is not None
            u = src.unit if src is not None else 'V'
            self.v_vc[('V1', 0)].set(eng(pl.vcur[0], u) if on else '—')
            self.v_vc[('V2', 0)].set(eng(pl.vcur[1], u) if on else '—')
            self.v_vc[('Δ', 0)].set(eng(pl.vcur[1] - pl.vcur[0], u) if on else '—')
            self.update_math_controls()

        def hover(self, t, ydiv=None):
            if t is None or not self.cap:
                self.v_hover.set('')
                return
            i = self.plot.index_at(t)
            parts = ['t = %s' % eng(self.cap.t[i], 's')]
            for ch in self.plot.channels():
                parts.append('%s = %s' % (ch.name, eng(ch.volts[i], ch.unit)))
            left = self.plot._axis_chans()[0]
            if ydiv is not None and left is not None:
                parts.append('mouse = %s (%s)' % (eng(self.plot.div2v(left, ydiv), left.unit), left.name))
            self.v_hover.set('    '.join(parts))

        # ---- exports
        def _default_out(self, ext):
            return os.path.splitext(os.path.basename(self.cap.path))[0] + ext

        def export_csv(self):
            if not self.cap:
                return
            p = filedialog.asksaveasfilename(title='Export CSV', defaultextension='.csv',
                                             initialdir=os.path.dirname(self.cap.path),
                                             initialfile=self._default_out('.csv'),
                                             filetypes=[('CSV', '*.csv')])
            if not p:
                return
            self.v_status.set('Writing CSV…')
            self.root.update_idletasks()
            try:
                export_csv(self.cap, p, self.plot.math)
                self.v_status.set('Wrote %s  (%s rows, every sample%s)' % (
                    p, '{:,}'.format(self.cap.N), ', with MATH' if self.plot.math is not None else ''))
            except Exception as ex:
                messagebox.showerror(APP_TITLE, 'CSV export failed:\n\n%s' % ex)

        def export_png(self):
            if not self.cap:
                return
            p = filedialog.asksaveasfilename(title='Save PNG', defaultextension='.png',
                                             initialdir=os.path.dirname(self.cap.path),
                                             initialfile=self._default_out('.png'),
                                             filetypes=[('PNG image', '*.png')])
            if not p:
                return
            try:
                self.fig.savefig(p, dpi=150, facecolor=self.fig.get_facecolor())
                self.v_status.set('Saved %s (current view)' % p)
            except Exception as ex:
                messagebox.showerror(APP_TITLE, 'PNG export failed:\n\n%s' % ex)

        def show_header(self):
            if not self.cap:
                return
            w = tk.Toplevel(self.root)
            w.title('Header — %s' % os.path.basename(self.cap.path))
            w.configure(bg=PANEL)
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            w.geometry('%dx%d' % (min(760, sw - 40), min(620, sh - 100)))
            txt = tk.Text(w, bg=PANEL, fg=FG, insertbackground=FG, bd=0, highlightthickness=0,
                          font=(MONO, 9), padx=16, pady=14, wrap='none')
            ys = ttk.Scrollbar(w, orient='vertical', command=txt.yview)
            txt.configure(yscrollcommand=ys.set)
            ys.pack(side='right', fill='y')
            txt.pack(fill='both', expand=True)
            txt.tag_configure('h', foreground=MUTED, font=(MONO, 8, 'bold'))
            txt.tag_configure('o', foreground=ACCENT)
            txt.tag_configure('known', foreground=CH_COLORS[1])
            raw = self.cap.raw_header
            fields = header_fields(self.cap)
            known = set()
            for off, size, _, _ in fields:
                known.update(range(off, off + size))
            txt.insert('end', 'DECODED FIELDS  (header version %d, layout %s)\n' % (self.cap.version, self.cap.layout), 'h')
            for off, size, name, val in fields:
                txt.insert('end', '  %3d / 0x%02x  ' % (off, off), 'o')
                txt.insert('end', '%-28s %s\n' % (name, val))
            txt.insert('end', '\nRAW HEADER (%d bytes, decoded bytes highlighted)\n' % len(raw), 'h')
            for row in range(0, len(raw), 16):
                txt.insert('end', '  %04x  ' % row, 'o')
                for i in range(row, min(row + 16, len(raw))):
                    txt.insert('end', '%02x ' % raw[i], 'known' if i in known else ())
                txt.insert('end', ' ' + ''.join(chr(b) if 32 <= b < 127 else '.' for b in raw[row:row + 16]) + '\n')
            txt.insert('end', '\nfile size %s bytes · %d channel(s) interleaved · body starts at 0x%02x\n'
                       % ('{:,}'.format(self.cap.file_size), self.cap.nch, HEADER_SIZE), 'h')
            txt.configure(state='disabled')

        def close(self):
            try:
                zoomed = self.root.state() == 'zoomed'
            except Exception:
                zoomed = False
            self.settings.pop('zoomed', None)
            if not zoomed:                     # remember the restored (non-maximized) size
                self.settings['geometry'] = self.root.geometry()
            self.save_state()
            self.root.destroy()

    class ColorsDialog:
        """Graticule (dark / white) and a 16-colour selector for CH1, CH2 and MATH."""
        def __init__(self, app):
            self.app = app
            self.win = w = tk.Toplevel(app.root)
            w.title('Colours')
            w.configure(bg=PANEL)
            w.transient(app.root)
            w.resizable(False, False)
            w.protocol('WM_DELETE_WINDOW', self.close)
            w.bind('<Escape>', lambda e: self.close())
            top = ttk.Frame(w, style='Panel.TFrame', padding=(16, 14, 16, 6))
            top.pack(fill='x')
            ttk.Label(top, text='GRATICULE', style='Head.TLabel').pack(side='left', padx=(0, 10))
            for val, txt in (('dark', 'Dark'), ('white', 'White')):
                ttk.Radiobutton(top, text=txt, style='Seg.Toolbutton', value=val, variable=app.v_grat,
                                command=lambda: app.set_graticule(app.v_grat.get())).pack(side='left', padx=(0, 1))
            self.body = ttk.Frame(w, style='Panel.TFrame', padding=(16, 6, 16, 6))
            self.body.pack(fill='x')
            bottom = ttk.Frame(w, style='Panel.TFrame', padding=(16, 6, 16, 14))
            bottom.pack(fill='x')
            self.v_note = tk.StringVar()
            ttk.Label(bottom, textvariable=self.v_note, style='Hint.TLabel').pack(side='left')
            ttk.Button(bottom, text='Close', command=self.close).pack(side='right')
            ttk.Button(bottom, text='Defaults', command=self.defaults).pack(side='right', padx=(0, 6))
            self.rebuild()

        def rebuild(self):
            for ch in self.body.winfo_children():
                ch.destroy()
            th = self.app.graticule
            pal = PALETTE[th]
            cur = self.app.colorsets[th]
            self.v_note.set('Dark graticule: 16 colours, no black.' if th == 'dark' else
                            'White graticule: 16 colours, black allowed, no white.')
            for k, name in enumerate(TRACE_NAMES):
                ttk.Label(self.body, text=name, style='Panel.TLabel', font=(UI, 9, 'bold'),
                          foreground=ui_color(cur[k]), width=6).grid(row=k, column=0, sticky='w', pady=4)
                for j, col in enumerate(pal):
                    sel = col == cur[k]
                    sw = tk.Label(self.body, bg=col, width=2, height=1, cursor='hand2', bd=0,
                                  highlightthickness=2, highlightbackground=(FG if sel else PANEL),
                                  highlightcolor=(FG if sel else PANEL))
                    sw.grid(row=k, column=j + 1, padx=1, pady=4)
                    sw.bind('<Button-1>', lambda e, k=k, col=col: self.pick(k, col))

        def pick(self, k, col):
            self.app.set_trace_color(k, col)
            self.rebuild()

        def defaults(self):
            th = self.app.graticule
            for k in range(3):
                self.app.colorsets[th][k] = DEFAULT_COLORS[th][k]
            self.app.set_trace_color(0, DEFAULT_COLORS[th][0])
            self.rebuild()

        def close(self):
            self.app._colors_win = None
            self.win.destroy()

    root = tk.Tk()
    app = App(root)
    last = app.settings.get('last_file')
    if path:
        root.after(50, lambda: app.load(path))
    elif last and os.path.isfile(last):                     # reopen the capture from last time
        root.after(50, lambda: app.load(last))
    elif app.settings.get('last_dir') and os.path.isdir(app.settings['last_dir']):
        app.scan_folder(app.settings['last_dir'])
    root.mainloop()


# ---------------------------------------------------------------- entry point
def main(argv=None):
    ap = argparse.ArgumentParser(description='%s - viewer for OpenOSC RAW captures, by %s' % (APP_TITLE, APP_AUTHOR))
    ap.add_argument('path', nargs='?')
    ap.add_argument('--fs', type=float, help='override sample rate (Hz)')
    ap.add_argument('--tdiv', type=float, help='override time/div (ms)')
    ap.add_argument('--screen', action='store_true', help='PNG: draw at screen position')
    ap.add_argument('--white', action='store_true', help='PNG: white graticule')
    ap.add_argument('--math', choices=[k for k, _ in MATH_OPS if k != 'off'], help='add a MATH trace (PNG / CSV)')
    ap.add_argument('--csv', action='store_true', help='export CSV next to the file and exit')
    ap.add_argument('--png', action='store_true', help='save PNG next to the file and exit')
    a = ap.parse_args(argv)
    if a.csv or a.png:
        if not a.path:
            ap.error('a file is required with --csv / --png')
        cap = load_raw(a.path, a.fs, a.tdiv)
        print(describe(cap))
        stem = os.path.splitext(a.path)[0]
        if a.csv:
            export_csv(cap, stem + '.csv', build_math(cap, a.math) if a.math else None)
            print('wrote', stem + '.csv')
        if a.png:
            out = render_png(cap, stem + ('_screen' if a.screen else '') + '.png', screen=a.screen,
                             theme='white' if a.white else 'dark', math_op=a.math or 'off')
            print('wrote', out)
        return
    run_gui(a.path, a.fs, a.tdiv)


if __name__ == '__main__':
    main()
