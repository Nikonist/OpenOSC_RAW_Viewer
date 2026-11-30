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
# GUI:       OSCRawViewer.exe [file.RAW]            (or drop a .RAW onto the exe)
# Headless:  OSCRawViewer.exe file.RAW --csv | --png [--screen] [--fs Hz] [--tdiv ms]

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


# ---------------------------------------------------------------- formatting helpers
_PREFIX = {-12: 'p', -9: 'n', -6: 'µ', -3: 'm', 0: '', 3: 'k', 6: 'M', 9: 'G'}


def eng(x, unit='', digits=4, strip=True):
    """Engineering notation: 0.00125 -> '1.25 m' + unit."""
    if x is None or not np.isfinite(x):
        return '—'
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


def load_raw(path, fs_override=None, tdiv_override=None):
    with open(path, 'rb') as f:
        raw = f.read()
    if raw[:7] != b'OSCRAW1':
        raise ValueError('Not an OSCRAW1 file:\n' + path)
    if len(raw) < HEADER_SIZE:
        raise ValueError('File too short (%d bytes), header is %d bytes' % (len(raw), HEADER_SIZE))
    u32 = lambda o: struct.unpack_from('<I', raw, o)[0]
    f64 = lambda o: struct.unpack_from('<d', raw, o)[0]

    warnings = []
    total, per = u32(0x0c), u32(0x10)
    if per == 0:
        per = total
    nch = max(1, round(total / per)) if per else 1
    body = raw[HEADER_SIZE:HEADER_SIZE + total]
    if len(body) < total:
        warnings.append('file truncated: %d of %d sample bytes present' % (len(body), total))
    data = np.frombuffer(body, dtype=np.int8)

    fs = float(fs_override or u32(0x28))
    if fs <= 0:
        fs = 1.0
        warnings.append('sample rate missing in header (use --fs)')
    tdiv_ms = float(tdiv_override or u32(0x88) / 1e6)
    trig = u32(0x84)

    mask = raw[0x32] & 3
    active = [k for k in (0, 1) if mask >> k & 1]
    if len(active) != nch:
        active = list(range(nch))

    chans = []
    for j, k in enumerate(active):
        base = 0x34 + 0x28 * k
        code, probe = u32(base), u32(base + 4)
        probe = probe or 1
        d = (data[j::nch] if nch > 1 else data).astype(np.float64)
        vpc = f64(base + 12) * probe
        off = f64(base + 0x14)
        vdiv = code / 1000.0 * probe
        if not vdiv > 0:
            vdiv = max(1e-3, 32 * abs(vpc))
            warnings.append('CH%d V/div missing in header' % (k + 1))
        chans.append(Channel(
            index=k, name='CH%d' % (k + 1), color=CH_COLORS[k],
            counts=d, vdiv=vdiv, probe=probe, vpc=vpc, off=off,
            ac=raw[base + 0x1e] == 1, code=code,
            volts=(d - off) * vpc,          # true voltage at the probe tip
            screen=d * vpc))                # voltage relative to screen centre (position kept)

    N = min([per] + [len(c.counts) for c in chans]) if chans else 0
    if N < 2:
        raise ValueError('No samples in file')
    for c in chans:
        c.counts, c.volts, c.screen = c.counts[:N], c.volts[:N], c.screen[:N]

    cap = Capture()
    cap.path, cap.raw_header, cap.file_size = path, raw[:HEADER_SIZE], len(raw)
    cap.total, cap.per, cap.nch, cap.mask = total, per, nch, mask
    cap.fs, cap.trig, cap.N, cap.chans, cap.warnings = fs, trig, N, chans, warnings
    cap.ref = trig if 0 < trig < N else N // 2               # time zero = trigger point
    cap.t = (np.arange(N) - cap.ref) / fs                    # seconds
    cap.duration = N / fs
    if not tdiv_ms > 0:
        tdiv_ms = cap.duration * 1e3 / 10
    cap.tdiv = tdiv_ms / 1e3                                 # seconds per division
    return cap


def header_fields(cap):
    """(offset, name, value) of the decoded header fields, for the header inspector."""
    raw = cap.raw_header
    u32 = lambda o: struct.unpack_from('<I', raw, o)[0]
    f64 = lambda o: struct.unpack_from('<d', raw, o)[0]
    rows = [(0x00, 'magic', raw[:7].decode('latin1')),
            (0x0c, 'total samples', u32(0x0c)),
            (0x10, 'samples / channel', u32(0x10)),
            (0x28, 'sample rate (Hz)', u32(0x28)),
            (0x32, 'channel mask', '0x%02x' % raw[0x32])]
    for k in (0, 1):
        b = 0x34 + 0x28 * k
        n = 'CH%d ' % (k + 1)
        rows += [(b, n + 'mV/div code', u32(b)),
                 (b + 0x04, n + 'probe', u32(b + 4)),
                 (b + 0x0c, n + 'V per count', '%.9g' % f64(b + 12)),
                 (b + 0x14, n + 'position (counts)', '%.6g' % f64(b + 0x14)),
                 (b + 0x1e, n + 'coupling', 'AC' if raw[b + 0x1e] == 1 else 'DC (%d)' % raw[b + 0x1e])]
    rows += [(0x84, 'trigger index', u32(0x84)),
             (0x88, 'time/div (ns)', u32(0x88))]
    return rows


# ---------------------------------------------------------------- measurements
def measure(v, fs, vpc):
    """Scope-style automatic measurements on a voltage array."""
    out = dict(vpp=None, vmax=None, vmin=None, mean=None, rms=None, freq=None, period=None, duty=None)
    if len(v) < 2:
        return out
    vmax, vmin = float(v.max()), float(v.min())
    out.update(vmax=vmax, vmin=vmin, vpp=vmax - vmin, mean=float(v.mean()),
               rms=float(np.sqrt(np.mean(v * v))))
    vpp = vmax - vmin
    if vpp < 4 * abs(vpc):                       # a few ADC counts of noise: no reliable period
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


# ---------------------------------------------------------------- plot
TCUR_COLORS = ['#ffffff', '#c58cff']     # time cursors T1, T2


def envelope(t, y, i0, i1, width):
    """Min/max envelope so that long captures draw fast and without aliasing."""
    n = i1 - i0
    if n <= 4 * width:
        return t[i0:i1], y[i0:i1]
    per = -(-n // width)                       # ceil: the buckets cover the whole range
    nb = n // per
    m = nb * per
    seg = y[i0:i0 + m].reshape(nb, per)
    return np.repeat(t[i0:i0 + m:per], 2), np.column_stack([seg.min(1), seg.max(1)]).ravel()


class ScopePlot:
    """Scope-style waveform display on a matplotlib Figure (used by the GUI and for headless PNG)."""
    NDIV_Y = 4          # divisions above / below centre
    GRAB_PX = 8         # how close (pixels) the mouse must be to grab a cursor line

    def __init__(self, fig, overview=True):
        from matplotlib import ticker, transforms
        from matplotlib.patches import Rectangle
        self.ticker, self.transforms = ticker, transforms
        self.fig = fig
        self.cap = None
        self.screen_mode = False
        self.visible = [True, True]
        self.tool = 'zoom'                       # 'zoom' (drag a box) or 'pan' (drag moves)
        self.tcur_on, self.tcur = False, [0.0, 0.0]          # time cursors (seconds)
        self.vcur_on, self.vcur = False, [0.0, 0.0]          # voltage cursors (true volts of source)
        self.vcur_src = 0
        self.user_off = [0.0, 0.0]                 # per-channel vertical shift set with the mouse (div)
        self._gx = [0.0, 0.0]                      # x (axes fraction) of the ground markers
        self.history = []
        self.show_overview = overview
        self.canvas = None
        self.on_change = self.on_hover = self.on_pointer = None
        self._drag = None
        self._pointer = None
        self._ov_dirty = True

        fig.set_facecolor(BG)
        self.ax = ax = fig.add_axes([0.08, 0.2, 0.84, 0.72])
        ax.set_facecolor(PLOT_BG)
        for s in ax.spines.values():
            s.set_color(BORDER)
        ax.tick_params(colors=MUTED, labelsize=9, length=0, pad=6)
        ax.grid(True, color=GRID, lw=0.7, ls=(0, (1, 2.5)))
        ax.set_ylim(-self.NDIV_Y, self.NDIV_Y)
        ax.yaxis.set_major_locator(ticker.MaxNLocator(nbins=10, steps=[1, 2, 5, 10]))
        self.sec = ax.secondary_yaxis('right')
        self.sec.yaxis.set_major_locator(ticker.MaxNLocator(nbins=10, steps=[1, 2, 5, 10]))
        self.sec.tick_params(colors=MUTED, labelsize=9, length=0, pad=6)
        for s in self.sec.spines.values():
            s.set_visible(False)

        ax.axhline(0, color='#4a525e', lw=0.8, zorder=1)
        ax.axvline(0, color='#4a525e', lw=0.8, zorder=1)
        self.lines = [ax.plot([], [], lw=1.0, color=c, zorder=3)[0] for c in CH_COLORS]
        bl = transforms.blended_transform_factory(ax.transAxes, ax.transData)   # x axes, y data
        bt = transforms.blended_transform_factory(ax.transData, ax.transAxes)   # x data, y axes
        self.gnd = [ax.plot([0], [0], marker='>', ms=11, color=c, transform=bl, clip_on=False,
                            zorder=5, ls='none')[0] for c in CH_COLORS]
        self.gnd_txt = [ax.text(0, 0, str(i + 1), transform=bl, color=PLOT_BG, fontsize=7,
                                fontweight='bold', ha='right', va='center', zorder=6, clip_on=False)
                        for i in range(2)]
        self.trig_mark = ax.plot([0], [1], marker='v', ms=10, color=TRIG_COLOR, transform=bt,
                                 clip_on=False, zorder=6, ls='none')[0]

        # time cursors (vertical) and voltage cursors (horizontal)
        self.tc_lines = [ax.axvline(0, color=c, lw=1.0, ls=(0, (5, 3)), zorder=7, visible=False)
                         for c in TCUR_COLORS]
        self.tc_txt = [ax.text(0, 0.985, n, transform=bt, color=PLOT_BG, fontsize=8, fontweight='bold',
                               ha='center', va='top', zorder=8, visible=False, clip_on=True,
                               bbox=dict(boxstyle='round,pad=0.25', fc=c, ec='none'))
                       for n, c in zip(('T1', 'T2'), TCUR_COLORS)]
        self.vc_lines = [ax.axhline(0, color=CH_COLORS[0], lw=1.0, ls=(0, (5, 3)), zorder=7, visible=False)
                         for _ in range(2)]
        self.vc_txt = [ax.text(0.995, 0, n, transform=bl, color=PLOT_BG, fontsize=8, fontweight='bold',
                               ha='right', va='center', zorder=8, visible=False, clip_on=True,
                               bbox=dict(boxstyle='round,pad=0.25', fc=CH_COLORS[0], ec='none'))
                       for n in ('V1', 'V2')]
        self.cur_span = None
        box = dict(boxstyle='round,pad=0.4', fc=PLOT_BG, ec=BORDER, alpha=0.9)
        self.readout = ax.text(0.008, 0.93, '', transform=ax.transAxes, color=FG, fontsize=9,
                               family='monospace', va='top', zorder=9, visible=False, bbox=box,
                               linespacing=1.5)

        # zoom selection box
        self.zbox = Rectangle((0, 0), 0, 0, fc=ACCENT, alpha=0.12, ec=ACCENT, lw=1.0, ls='--',
                              zorder=10, visible=False)
        ax.add_patch(self.zbox)

        lbl = dict(boxstyle='round,pad=0.35', fc=PLOT_BG, ec='none', alpha=0.85)
        self.ch_txt = [ax.text(0.008 + 0.2 * i, 0.02, '', transform=ax.transAxes, color=c, fontsize=9,
                               family='monospace', fontweight='bold', va='bottom', zorder=8, bbox=lbl)
                       for i, c in enumerate(CH_COLORS)]
        self.tb_txt = ax.text(0.992, 0.02, '', transform=ax.transAxes, color=FG, fontsize=9,
                              family='monospace', ha='right', va='bottom', zorder=8, bbox=lbl)
        self.title = fig.text(0.08, 0.97, '', color=FG, fontsize=10, fontweight='bold', va='center')
        self.subtitle = fig.text(0.92, 0.97, '', color=MUTED, fontsize=9, va='center', ha='right')
        self.empty = ax.text(0.5, 0.5, 'Open a .RAW capture  (Ctrl+O)', transform=ax.transAxes,
                             color=MUTED, fontsize=13, ha='center', va='center')

        # overview strip (whole capture, current view highlighted)
        self.ov = ov = fig.add_axes([0.08, 0.02, 0.84, 0.08])
        ov.set_facecolor(PLOT_BG)
        for s in ov.spines.values():
            s.set_color(BORDER)
        ov.set_xticks([])
        ov.set_yticks([])
        ov.set_ylim(-self.NDIV_Y, self.NDIV_Y)
        self.ov_lines = [ov.plot([], [], lw=0.6, color=c)[0] for c in CH_COLORS]
        ob = transforms.blended_transform_factory(ov.transData, ov.transAxes)
        self.ov_rect = Rectangle((0, 0), 1, 1, transform=ob, fc='#ffffff', alpha=0.10, ec='none', zorder=5)
        self.ov_frame = Rectangle((0, 0), 1, 1, transform=ob, fill=False, ec=ACCENT, lw=1.2, zorder=6)
        ov.add_patch(self.ov_rect)
        ov.add_patch(self.ov_frame)

        ax.set_xlim(-5, 5)
        ax.xaxis.set_major_locator(ticker.MultipleLocator(1))
        for a in (ax.xaxis, ax.yaxis, self.sec.yaxis):
            a.set_major_formatter(ticker.NullFormatter())
        for g in self.gnd + self.gnd_txt + [self.trig_mark]:
            g.set_visible(False)
        self.layout()

    # -- layout in pixels so margins stay constant whatever the window size
    def layout(self):
        W, H = self.fig.get_size_inches() * self.fig.dpi
        if W < 300 or H < 200:
            return
        L, R, T = 74, 80, 34
        ovh = 44 if self.show_overview else 0
        mb = (10 + ovh + 30) if ovh else 30
        self.ax.set_position([L / W, mb / H, (W - L - R) / W, max(0.1, (H - T - mb) / H)])
        self.ov.set_position([L / W, 10 / H, (W - L - R) / W, max(0.01, ovh / H)])
        self.ov.set_visible(bool(ovh) and self.cap is not None)
        self.title.set_position((L / W, 1 - 17 / H))
        self.subtitle.set_position((1 - R / W, 1 - 17 / H))

    # -- channel helpers
    def _chan(self, k):
        if self.cap:
            for c in self.cap.chans:
                if c.index == k:
                    return c
        return None

    def shown(self):
        return [c for c in (self.cap.chans if self.cap else []) if self.visible[c.index]]

    def _axis_chans(self):
        s = self.shown()
        return (s[0] if s else None), (s[1] if len(s) > 1 else None)

    def _gnd_div(self, c):
        """Where 0 V of channel c is drawn, in divisions."""
        return (c.off * c.vpc / c.vdiv if self.screen_mode else 0.0) + self.user_off[c.index]

    def v2div(self, c, v):
        return v / c.vdiv + self._gnd_div(c)

    def div2v(self, c, d):
        return (d - self._gnd_div(c)) * c.vdiv

    def _vlabel(self, side, d):
        c = self._axis_chans()[side]
        return '' if c is None else eng(self.div2v(c, d), 'V', 3)

    def ydata(self, c):
        return (c.screen if self.screen_mode else c.volts) / c.vdiv + self.user_off[c.index]

    def set_user_offset(self, k, div):
        # snap to 0.1 div steps (relative to the trace's own position) so the volts scale keeps round values
        base = (self._chan(k).off * self._chan(k).vpc / self._chan(k).vdiv) if (self.screen_mode and self._chan(k)) else 0.0
        div = round((div + base) * 10) / 10 - base
        self.user_off[k] = float(np.clip(div, -50, 50))
        self._ov_dirty = True
        self.refresh()

    def reset_positions(self):
        self.user_off = [0.0, 0.0]
        self._ov_dirty = True
        self.refresh()

    def vsrc(self):
        c = self._chan(self.vcur_src)
        return c if c is not None else (self.cap.chans[0] if self.cap else None)

    # -- state changes
    def set_capture(self, cap):
        t = self.ticker
        self.cap = cap
        self.history = []
        self._ov_dirty = True
        self.empty.set_visible(False)
        self.ax.yaxis.set_major_formatter(t.FuncFormatter(lambda d, p: self._vlabel(0, d)))
        self.sec.yaxis.set_major_formatter(t.FuncFormatter(lambda d, p: self._vlabel(1, d)))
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
        """Change the channel the voltage cursors measure; lines keep their place on screen."""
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
                rows.append('V1 %-10s V2 %-10s ΔV %-10s (%s)' % (
                    eng(v1, 'V'), eng(v2, 'V'), eng(v2 - v1, 'V'), c.name))
        return '\n'.join(rows)

    # -- drawing
    def refresh(self, lines=True):
        cap = self.cap
        if cap is None:
            return
        ax = self.ax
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
                for k, line in enumerate(self.ov_lines):
                    c = self._chan(k)
                    on = c is not None and self.visible[k]
                    line.set_visible(on)
                    if on:
                        line.set_data(*envelope(cap.t, self.ydata(c), 0, cap.N, w))
                self._ov_dirty = False
            for r in (self.ov_rect, self.ov_frame):
                r.set_x(x0)
                r.set_width(x1 - x0)

        # ground markers and channel labels
        shown = self.shown()
        gx = [0.0, 0.0]
        if len(shown) == 2 and abs(self._gnd_div(shown[0]) - self._gnd_div(shown[1])) < 0.35 * (y1 - y0) / 8:
            gx[1] = 0.018                                   # same level: offset CH2 marker
        self._gx = gx
        for k in range(2):
            c = self._chan(k)
            on = c is not None and self.visible[k]
            for a in (self.gnd[k], self.gnd_txt[k], self.ch_txt[k]):
                a.set_visible(on)
            if on:
                g = float(np.clip(self._gnd_div(c), y0, y1))
                self.gnd[k].set_data([gx[k]], [g])
                self.gnd_txt[k].set_position((gx[k] - 0.0005, g))
                self.ch_txt[k].set_text('%s %s/div %s%s' % (
                    c.name, eng(c.vdiv, 'V', 3), 'AC' if c.ac else 'DC',
                    ('  x%d' % c.probe) if c.probe != 1 else ''))
        for i, c in enumerate(shown):
            self.ch_txt[c.index].set_x(0.008 + 0.21 * i)

        left, right = self._axis_chans()
        ax.tick_params(axis='y', colors=left.color if left else MUTED)
        self.sec.tick_params(axis='y', colors=right.color if right else MUTED)
        self.sec.set_visible(right is not None)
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
            self.cur_span = ax.axvspan(a, b, color='#ffffff', alpha=0.05, lw=0, zorder=0)
        # voltage cursors
        c = self.vsrc()
        for k in range(2):
            on = self.vcur_on and c is not None
            self.vc_lines[k].set_visible(on)
            if on:
                d = self.v2div(c, self.vcur[k])
                self.vc_lines[k].set_ydata([d, d])
                self.vc_lines[k].set_color(c.color)
                self.vc_txt[k].set_y(d)
                self.vc_txt[k].get_bbox_patch().set_facecolor(c.color)
            self.vc_txt[k].set_visible(on and y0 <= (self.v2div(c, self.vcur[k]) if c else 0) <= y1)
        txt = self.cursor_text()
        self.readout.set_text(txt)
        self.readout.set_visible(bool(txt))
        # keep the channel labels clear of the readout box: nothing to do, readout is top-left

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
        if self.cap:
            self.refresh()
        elif self.canvas is not None:
            self.canvas.draw_idle()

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
        """Channel whose ground marker (left edge) is under the mouse, or None."""
        best, bd = None, 11.0
        y0, y1 = self.ax.get_ylim()
        bb = self.ax.bbox
        for c in self.shown():
            mx = bb.x0 + self._gx[c.index] * bb.width
            my = self.ax.transData.transform((0, float(np.clip(self._gnd_div(c), y0, y1))))[1]
            if abs(e.x - mx) < 14 and abs(e.y - my) < bd:
                best, bd = c.index, abs(e.y - my)
        return best

    def _nearest_trace(self, e):
        """Visible channel whose trace passes closest to the mouse."""
        x, y = self._data_xy(e)
        i = self.index_at(x)
        best, bd = None, None
        for c in self.shown():
            d = abs(self.ydata(c)[i] - y)
            if bd is None or d < bd:
                best, bd = c.index, d
        return best

    def _start_move(self, k, e):
        self._drag = dict(kind='move', ch=k, y0=self._data_xy(e)[1], off0=self.user_off[k])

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
        elif e.button == 2 or (e.button == 1 and self.tool == 'pan'):
            self._drag = dict(kind='pan', x=e.x, y=e.y, xlim=self.ax.get_xlim(), ylim=self.ax.get_ylim(),
                              moved=False)
        elif e.button == 1 and self.tool == 'zoom':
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
            return
        if kind == 'ov':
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
            dy = (e.y - d['y']) * (y1 - y0) / bb.height
            self.ax.set_xlim(*self._clamp_x(x0 - dx, x1 - dx))
            self.ax.set_ylim(y0 - dy, y1 - dy)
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
        elif d['kind'] == 'pan' and d['moved']:
            pass
        elif d['kind'] == 'back':
            self.zoom_back()

    def _scroll(self, e):
        if not self.cap or e.inaxes is not self.ax:
            return
        f = 0.8 if e.button == 'up' else 1.25
        if self._mods(e)['shift']:
            self.zoom_y(f, e.ydata)
        else:
            self.zoom_x(f, e.xdata)


# ---------------------------------------------------------------- export
def export_csv(cap, out):
    cols = [cap.t] + [c.volts for c in cap.chans]
    head = 'time_s,' + ','.join(c.name.lower() + '_volts' for c in cap.chans)
    np.savetxt(out, np.column_stack(cols), delimiter=',', header=head, comments='',
               fmt=['%.9g'] + ['%.5g'] * len(cap.chans))


def render_png(cap, out, screen=False, size=(13, 6), dpi=120):
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    fig = Figure(figsize=size, dpi=dpi)
    FigureCanvasAgg(fig)
    p = ScopePlot(fig, overview=False)
    p.screen_mode = screen
    p.set_capture(cap)
    fig.savefig(out, facecolor=fig.get_facecolor())
    return out


def describe(cap):
    lines = []
    for c in cap.chans:
        lines.append('%s: %s/div, probe x%d, %s coupling, position %+g counts (%+.2f div)' % (
            c.name, eng(c.vdiv, 'V'), c.probe, 'AC' if c.ac else 'DC', c.off, c.off * c.vpc / c.vdiv))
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
  Z / P             Zoom tool / Pan tool
  drag (Zoom tool)  draw a box to zoom into it
                    thin box = time only, narrow tall box = volts only
  drag (Pan tool)   move the view   (middle-drag always pans)
  wheel             zoom time at the mouse    Shift+wheel: zoom volts
  right-click / Backspace   zoom back (undo zoom)
  double-click / Home       fit whole capture
  overview strip    click or drag to move the view
  Left / Right      scroll the view

MOVE A TRACE UP / DOWN (each channel on its own)
  drag the coloured  1>  2>  marker on the left edge up or down
  Ctrl+drag         on a trace: moves the trace closest to the mouse
  double-click a marker   put that trace back in its place
  R                 put all traces back in their place
  The trace, its 0 V marker, its volts scale and its voltage cursors move
  together; measured values do not change.

CURSORS
  T                 time cursors on / off  (T1, T2: Δt, 1/Δt, values)
  V                 voltage cursors on / off  (V1, V2: ΔV)
                    choose the channel with CH1 / CH2 in the side panel
  C                 bring the cursors into the view
  Esc               turn the cursors off
  drag a cursor line to move it

DISPLAY
  1 / 2             show / hide CH1 / CH2
  F                 show / hide the file list
  S                 switch between True volts and Screen:

  True volts   The vertical position you set on the meter is removed:
               each trace is drawn at its real voltage, 0 V is the
               centre line for every channel. Best to read voltages.

  Screen       The vertical position you set on the meter is kept:
               traces sit exactly where they were on the meter screen
               when the capture was saved. Each channel's 0 V is at its
               coloured marker on the left edge.

  Both modes give the same voltages in measurements, cursors, the mouse
  readout and CSV export; only where the traces are drawn changes."""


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
            self._meas_job = None
            self._listbox_guard = False
            self._style()
            self._build()
            self._menus()
            self._keys()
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
            st = ttk.Style(r)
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
            st.configure('Seg.Toolbutton', background=PANEL_2, foreground=MUTED, padding=(9, 4),
                         borderwidth=0, relief='flat', font=(UI, 9))
            st.map('Seg.Toolbutton', background=[('selected', '#424a59'), ('active', '#2b303a')],
                   foreground=[('disabled', '#565e6b'), ('selected', FG)])
            st.configure('SegSmall.Toolbutton', background=PANEL_2, foreground=MUTED, padding=(6, 1),
                         borderwidth=0, relief='flat', font=(UI, 8, 'bold'))
            for i, c in enumerate(CH_COLORS):
                for base, pad, size in (('CH%d.Toolbutton', (9, 4), 9), ('CH%dSmall.Toolbutton', (6, 1), 8)):
                    n = base % (i + 1)
                    st.configure(n, background=PANEL_2, foreground=MUTED, padding=pad, borderwidth=0,
                                 relief='flat', font=(UI, size, 'bold'))
                    st.map(n, background=[('selected', '#353b46'), ('active', '#2b303a')],
                           foreground=[('disabled', '#4a515d'), ('selected', c)])
            st.configure('Vertical.TScrollbar', background=PANEL_2, troughcolor=PANEL, bordercolor=PANEL,
                         arrowcolor=MUTED, lightcolor=PANEL_2, darkcolor=PANEL_2, gripcount=0)
            st.map('Vertical.TScrollbar', background=[('active', '#39404d')])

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
            self.v_tool = tk.StringVar(value=self.settings.get('tool', 'zoom'))
            self.r_zoom = ttk.Radiobutton(tb, text='⬚ Zoom', style='Seg.Toolbutton', value='zoom',
                                          variable=self.v_tool, command=self.tool_changed)
            self.r_zoom.pack(side='left')
            self.r_pan = ttk.Radiobutton(tb, text='✥ Pan', style='Seg.Toolbutton', value='pan',
                                         variable=self.v_tool, command=self.tool_changed)
            self.r_pan.pack(side='left')
            self.b_back = ttk.Button(tb, text='↶ Back', command=self.zoom_back)
            self.b_back.pack(side='left', padx=(6, 1))
            self.b_fit = ttk.Button(tb, text='Fit', command=self.fit)
            self.b_fit.pack(side='left')
            sep()
            ttk.Label(tb, text='CURSORS', style='Tb.TLabel').pack(side='left', padx=(0, 6))
            self.v_tcur = tk.BooleanVar(value=False)
            self.v_vcur = tk.BooleanVar(value=False)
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
            self.v_ch = [tk.BooleanVar(value=True), tk.BooleanVar(value=True)]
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
            self.right = ScrollPanel(body, 300)
            p = self.right.inner
            self.v_cap = self._table(self._section(p, 'Capture'),
                                     ['Sample rate', 'Time/div', 'Samples/ch', 'Duration', 'Trigger'], [None])
            self.v_chn = self._table(self._section(p, 'Channels'),
                                     ['Volts/div', 'Probe', 'Coupling', 'Position', 'Moved'],
                                     [('CH1', CH_COLORS[0]), ('CH2', CH_COLORS[1])])
            self.v_mtitle = tk.StringVar(value='MEASUREMENTS')
            f = self._section(p, '', var=self.v_mtitle)
            self.meas_rows = [('Vpp', 'vpp', 'V'), ('Max', 'vmax', 'V'), ('Min', 'vmin', 'V'),
                              ('Mean', 'mean', 'V'), ('RMS', 'rms', 'V'), ('Frequency', 'freq', 'Hz'),
                              ('Period', 'period', 's'), ('Duty', 'duty', '%')]
            self.v_meas = self._table(f, [m[0] for m in self.meas_rows],
                                      [('CH1', CH_COLORS[0]), ('CH2', CH_COLORS[1])])
            self.v_ttitle = tk.StringVar(value='TIME CURSORS · OFF')
            self.v_tc = self._table(self._section(p, '', var=self.v_ttitle), ['T1', 'T2', 'Δ', '1/Δt'],
                                    [('time', MUTED), ('CH1', CH_COLORS[0]), ('CH2', CH_COLORS[1])])
            # voltage cursors section with source selector
            hdr = ttk.Frame(p, style='Panel.TFrame')
            hdr.pack(fill='x', padx=12, pady=(12, 3))
            self.v_vtitle = tk.StringVar(value='VOLTAGE CURSORS · OFF')
            ttk.Label(hdr, textvariable=self.v_vtitle, style='Head.TLabel').pack(side='left')
            self.v_vsrc = tk.IntVar(value=0)
            self.r_vsrc = []
            for k in (1, 0):
                rb = ttk.Radiobutton(hdr, text='CH%d' % (k + 1), style='CH%dSmall.Toolbutton' % (k + 1),
                                     value=k, variable=self.v_vsrc, command=self.vsrc_changed)
                rb.pack(side='right', padx=(1, 0))
                self.r_vsrc.insert(0, rb)
            f = ttk.Frame(p, style='Panel.TFrame')
            f.pack(fill='x', padx=12)
            self.v_vc = self._table(f, ['V1', 'V2', 'ΔV'], [None])
            bf = ttk.Frame(p, style='Panel.TFrame')
            bf.pack(fill='x', padx=12, pady=(8, 0))
            self.b_cview = ttk.Button(bf, text='Cursors to view (C)', style='Small.TButton',
                                      command=self.cursors_to_view)
            self.b_cview.pack(side='left')
            ttk.Label(p, text='Drag a cursor line to move it.\nDrag a 1> 2> marker to move a trace (R: reset).\n'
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
            self.plot = ScopePlot(self.fig, overview=self.settings.get('overview', True))
            self.plot.screen_mode = self.v_screen.get()
            self.plot.tool = self.v_tool.get()
            self.plot.attach(self.canvas, on_change=self.schedule_measure, on_hover=self.hover,
                             on_pointer=self.set_pointer)

            self.v_files = tk.BooleanVar(value=self.settings.get('files', True))
            self.v_overview = tk.BooleanVar(value=self.settings.get('overview', True))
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
            vm.add_radiobutton(label='Zoom tool', accelerator='Z', value='zoom', variable=self.v_tool,
                               command=self.tool_changed)
            vm.add_radiobutton(label='Pan tool', accelerator='P', value='pan', variable=self.v_tool,
                               command=self.tool_changed)
            vm.add_separator()
            vm.add_checkbutton(label='Time cursors', accelerator='T', variable=self.v_tcur,
                               command=self.tcur_changed)
            vm.add_checkbutton(label='Voltage cursors', accelerator='V', variable=self.v_vcur,
                               command=self.vcur_changed)
            vm.add_command(label='Bring cursors into view', accelerator='C', command=self.cursors_to_view)
            vm.add_separator()
            vm.add_command(label='Reset trace positions', accelerator='R', command=self.reset_positions)
            vm.add_separator()
            vm.add_radiobutton(label='True volts', value=False, variable=self.v_screen, command=self.mode_changed)
            vm.add_radiobutton(label='Screen position', accelerator='S', value=True, variable=self.v_screen,
                               command=self.mode_changed)
            vm.add_separator()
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

        def _table(self, f, rows, cols):
            v = {}
            if any(cols):
                for j, (h, c) in enumerate(cols):
                    ttk.Label(f, text=h, style='Panel.TLabel', foreground=c, font=(UI, 8, 'bold')).grid(
                        row=0, column=j + 1, sticky='e', padx=(8, 0))
            for i, name in enumerate(rows):
                ttk.Label(f, text=name, style='Muted.TLabel').grid(row=i + 1, column=0, sticky='w', pady=0)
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
            for ch, fn in (('s', self._key_mode), ('z', lambda: self._set_tool('zoom')),
                           ('p', lambda: self._set_tool('pan')), ('t', lambda: self._flip(self.v_tcur, self.tcur_changed)),
                           ('v', lambda: self._flip(self.v_vcur, self.vcur_changed)), ('c', self.cursors_to_view), ('r', self.reset_positions),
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

        def _enable(self, on):
            for b in (self.mb_export, self.b_fit, self.b_back, self.r_screen, self.r_volts,
                      self.c_tcur, self.c_vcur, self.b_cview, self.r_zoom, self.r_pan):
                b.state(['!disabled'] if on else ['disabled'])
            for k in (0, 1):
                present = on and self.plot._chan(k) is not None
                self.c_ch[k].state(['!disabled'] if present else ['disabled'])
                self.r_vsrc[k].state(['!disabled'] if present else ['disabled'])
            self.update_nav()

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
            if self.plot._chan(self.v_vsrc.get()) is None:
                self.v_vsrc.set(cap.chans[0].index)
            self.plot.vcur_src = self.v_vsrc.get()
            self.plot.set_capture(cap)
            self._enable(True)
            self.root.title('%s — %s' % (APP_TITLE, os.path.basename(path)))
            self.fill_info()
            msg = 'Loaded %s  (%s)' % (os.path.basename(path), '{:,} bytes'.format(cap.file_size))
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
            self.v_status.set('Zoom tool: drag a box over the zone to zoom in (thin box = time only) · '
                              'right-click: back' if t == 'zoom' else
                              'Pan tool: drag to move the view · wheel: zoom')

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
            if self.cap:
                self.plot.reset_positions()

        def cursors_off(self):
            if self.cap:
                self.v_tcur.set(False)
                self.v_vcur.set(False)
                self.plot.tcur_on = self.plot.vcur_on = False
                self.plot.refresh(lines=False)

        def toggle_channel(self, k):
            self.plot.set_channel_visible(k, self.v_ch[k].get())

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
            self.v_cap[('Samples/ch', 0)].set('{:,}'.format(c.N))
            self.v_cap[('Duration', 0)].set('%s (%.1f div)' % (eng(c.duration, 's'), c.duration / c.tdiv))
            self.v_cap[('Trigger', 0)].set(('#%d' % c.trig) if c.trig else 'none')
            for k in (0, 1):
                ch = self.plot._chan(k)
                vals = ['—'] * 4 if ch is None else [
                    eng(ch.vdiv, 'V', 3), 'x%d' % ch.probe, 'AC' if ch.ac else 'DC',
                    '%+.2f div' % (ch.off * ch.vpc / ch.vdiv)]
                for name, val in zip(['Volts/div', 'Probe', 'Coupling', 'Position'], vals):
                    self.v_chn[(name, k)].set(val)

        def schedule_measure(self):
            if self._meas_job is not None:
                self.root.after_cancel(self._meas_job)
            self._meas_job = self.root.after(50, self.update_measurements)

        def update_measurements(self):
            self._meas_job = None
            if not self.cap:
                return
            pl = self.plot
            i0, i1, where = pl.measure_range()
            self.v_mtitle.set('MEASUREMENTS · %s' % where.upper())
            for k in (0, 1):
                ch = pl._chan(k)
                m = measure(ch.volts[i0:i1], self.cap.fs, ch.vpc) if ch is not None else {}
                for label, key, unit in self.meas_rows:
                    x = m.get(key)
                    if unit == '%':
                        s = '—' if x is None else '%.1f %%' % (x * 100)
                    else:
                        s = eng(x, unit)
                    self.v_meas[(label, k)].set(s)
            for k in (0, 1):
                ch = pl._chan(k)
                self.v_chn[('Moved', k)].set('—' if ch is None else '%+.2f div' % pl.user_off[k])
            # time cursors
            self.v_ttitle.set('TIME CURSORS' + ('' if pl.tcur_on else ' · OFF (T)'))
            for row, t in (('T1', pl.tcur[0]), ('T2', pl.tcur[1])):
                self.v_tc[(row, 0)].set(eng(t, 's') if pl.tcur_on else '—')
                for k in (0, 1):
                    ch = pl._chan(k)
                    v = ch.volts[pl.index_at(t)] if (pl.tcur_on and ch is not None) else None
                    self.v_tc[(row, k + 1)].set(eng(v, 'V'))
            dt = pl.tcur[1] - pl.tcur[0]
            self.v_tc[('Δ', 0)].set(eng(dt, 's') if pl.tcur_on else '—')
            self.v_tc[('1/Δt', 0)].set(eng(1 / abs(dt), 'Hz') if pl.tcur_on and dt else '—')
            for k in (0, 1):
                ch = pl._chan(k)
                if pl.tcur_on and ch is not None:
                    dv = ch.volts[pl.index_at(pl.tcur[1])] - ch.volts[pl.index_at(pl.tcur[0])]
                    self.v_tc[('Δ', k + 1)].set(eng(dv, 'V'))
                else:
                    self.v_tc[('Δ', k + 1)].set('—')
                self.v_tc[('1/Δt', k + 1)].set('')
            # voltage cursors
            src = pl.vsrc()
            self.v_vtitle.set('VOLTAGE CURSORS' + ('' if pl.vcur_on else ' · OFF (V)'))
            on = pl.vcur_on and src is not None
            self.v_vc[('V1', 0)].set(eng(pl.vcur[0], 'V') if on else '—')
            self.v_vc[('V2', 0)].set(eng(pl.vcur[1], 'V') if on else '—')
            self.v_vc[('ΔV', 0)].set(eng(pl.vcur[1] - pl.vcur[0], 'V') if on else '—')

        def hover(self, t, ydiv=None):
            if t is None or not self.cap:
                self.v_hover.set('')
                return
            i = self.plot.index_at(t)
            parts = ['t = %s' % eng(self.cap.t[i], 's')]
            for ch in self.cap.chans:
                parts.append('%s = %s' % (ch.name, eng(ch.volts[i], 'V')))
            left = self.plot._axis_chans()[0]
            if ydiv is not None and left is not None:
                parts.append('mouse = %s (%s)' % (eng(self.plot.div2v(left, ydiv), 'V'), left.name))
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
                export_csv(self.cap, p)
                self.v_status.set('Wrote %s  (%s rows, every sample)' % (p, '{:,}'.format(self.cap.N)))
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
            sizes = {'magic': 7, 'coupling': 1, 'channel mask': 1, 'V per count': 8, 'position (counts)': 8}
            for off, name, _ in fields:
                n = next((v for kk, v in sizes.items() if name.endswith(kk)), 4)
                known.update(range(off, off + n))
            txt.insert('end', 'DECODED FIELDS\n', 'h')
            for off, name, val in fields:
                txt.insert('end', '  0x%02x  ' % off, 'o')
                txt.insert('end', '%-24s %s\n' % (name, val))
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
            save_settings(self.settings)
            self.root.destroy()

    root = tk.Tk()
    app = App(root)
    if path:
        root.after(50, lambda: app.load(path))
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
            export_csv(cap, stem + '.csv')
            print('wrote', stem + '.csv')
        if a.png:
            out = render_png(cap, stem + ('_screen' if a.screen else '') + '.png', screen=a.screen)
            print('wrote', out)
        return
    run_gui(a.path, a.fs, a.tdiv)


if __name__ == '__main__':
    main()
