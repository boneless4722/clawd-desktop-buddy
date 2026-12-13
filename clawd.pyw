"""
Clawd - a little Claude buddy who lives on your desktop.

Double-click this file to start him (it runs without a console window).
Right-click him for the menu, double-click him for a status report,
drag him around and throw him, or wiggle your mouse over him to pet him.

Needs only Python 3 with Tkinter, on Windows.
"""
import array
import colorsys
import ctypes
import ctypes.wintypes as wt
import hashlib
import http.server
import io
import json
import logging
import math
import os
import pathlib
import queue
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.request
import wave
import winsound
from collections import Counter
from tkinter import filedialog
from tkinter import font as tkfont

__version__ = '1.0.0'
FROZEN = bool(getattr(sys, 'frozen', False))  # running as the packaged Clawd.exe
if FROZEN:
    # the .exe unpacks itself to a temporary folder, so keep settings in the user's AppData instead
    APP_DIR = pathlib.Path(os.environ.get('APPDATA') or pathlib.Path.home()) / 'Clawd'
    APP_DIR.mkdir(parents=True, exist_ok=True)
    SCRIPT_PATH = pathlib.Path(sys.executable).resolve()
else:
    # running from clawd.pyw: settings live next to the script (handy for a portable copy)
    APP_DIR = pathlib.Path(__file__).resolve().parent
    SCRIPT_PATH = pathlib.Path(__file__).resolve()
CONFIG_PATH = APP_DIR / 'clawd-config.json'
LOG_PATH = APP_DIR / 'clawd.log'
CREATE_NO_WINDOW = 0x08000000

log = logging.getLogger('clawd')

# The crown belongs to exactly one person. Their computer has a secret key file whose SHA-256
# is below. Nobody else has that key, so nobody else gets the crown.
OWNER_KEY_SHA256 = 'd8c676a2c89676e3448da9cb3f9b7cf2759aa7648bee505d34e9244a4353f53d'
OWNER_KEY_PATHS = (pathlib.Path.home() / '.clawd' / 'owner.key', APP_DIR / 'owner.key')


def is_owner():
    for p in OWNER_KEY_PATHS:
        try:
            key = p.read_text(encoding='utf-8').strip().encode()
        except OSError:
            continue
        if hashlib.sha256(key).hexdigest() == OWNER_KEY_SHA256:
            return True
    return False

DEFAULTS = {
    'project': None,          # folder to watch for saves / git changes
    'size': 'medium',
    'follow_claude': True,    # watch Claude Code sessions in ~/.claude/projects
    'hop': True,              # hop onto the window you switch to
    'comments': True,         # say things about the app you switch to
    'hide_fullscreen': True,  # get out of the way of games and videos
    'sounds': True,           # little chiptune noises (finished, needs you, ...)
    'blips': True,            # babble while he talks
    'hat': None,              # None = crown for the owner, no hat for everyone else
    'autostart': False,
    'magic': True,            # cast a spell on his own now and then
    'jail_until': None,       # end of a time-out (saved, so restarting him doesn't get him out early)
    'jail_start': None,
    'jail_reason': '',
    'port': 47823,            # local HTTP port for /say and /hook
}
SIZES = {'small': 3, 'medium': 4, 'large': 6}


def load_config():
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding='utf-8')))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    try:
        tmp = CONFIG_PATH.with_suffix('.tmp')
        tmp.write_text(json.dumps(cfg, indent=2), encoding='utf-8')
        os.replace(tmp, CONFIG_PATH)
    except OSError:
        log.exception('could not save config')


# --------------------------------------------------------------------------
# Win32 helpers
# --------------------------------------------------------------------------
user32 = ctypes.WinDLL('user32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
try:
    dwmapi = ctypes.WinDLL('dwmapi')
except OSError:
    dwmapi = None


class RECT(ctypes.Structure):
    _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                ('right', ctypes.c_long), ('bottom', ctypes.c_long)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [('cbSize', wt.DWORD), ('rcMonitor', RECT), ('rcWork', RECT), ('dwFlags', wt.DWORD)]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [('cbSize', wt.UINT), ('dwTime', wt.DWORD)]


WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def _sig(fn, res, *args):
    fn.restype = res
    fn.argtypes = list(args)


_GetWindowLongPtr = getattr(user32, 'GetWindowLongPtrW', None) or user32.GetWindowLongW
_sig(_GetWindowLongPtr, ctypes.c_ssize_t, wt.HWND, ctypes.c_int)
_sig(user32.EnumWindows, wt.BOOL, WNDENUMPROC, wt.LPARAM)
_sig(user32.IsWindow, wt.BOOL, wt.HWND)
_sig(user32.IsWindowVisible, wt.BOOL, wt.HWND)
_sig(user32.IsIconic, wt.BOOL, wt.HWND)
_sig(user32.IsZoomed, wt.BOOL, wt.HWND)
_sig(user32.GetWindowRect, wt.BOOL, wt.HWND, ctypes.POINTER(RECT))
_sig(user32.GetWindowTextLengthW, ctypes.c_int, wt.HWND)
_sig(user32.GetClassNameW, ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
_sig(user32.GetWindowThreadProcessId, wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
_sig(user32.GetForegroundWindow, wt.HWND)
_sig(user32.MonitorFromPoint, ctypes.c_void_p, wt.POINT, wt.DWORD)
_sig(user32.GetMonitorInfoW, wt.BOOL, ctypes.c_void_p, ctypes.POINTER(MONITORINFO))
_sig(user32.GetCursorPos, wt.BOOL, ctypes.POINTER(wt.POINT))
_sig(user32.GetLastInputInfo, wt.BOOL, ctypes.POINTER(LASTINPUTINFO))
_sig(user32.SetWindowPos, wt.BOOL, wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
     ctypes.c_int, ctypes.c_int, wt.UINT)
_sig(user32.MessageBeep, wt.BOOL, wt.UINT)
_sig(kernel32.GetTickCount, wt.DWORD)
_sig(kernel32.OpenProcess, wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
_sig(kernel32.QueryFullProcessImageNameW, wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR,
     ctypes.POINTER(wt.DWORD))
_sig(kernel32.CloseHandle, wt.BOOL, wt.HANDLE)
if dwmapi:
    _sig(dwmapi.DwmGetWindowAttribute, ctypes.c_long, wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD)

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
SHELL_CLASSES = {
    'Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd', 'NotifyIconOverflowWindow',
    'TopLevelWindowForOverflowXamlIsland', 'Xaml_WindowedPopupClass', 'ForegroundStaging',
    'MultitaskingViewFrame', 'XamlExplorerHostIslandWindow', 'Windows.UI.Core.CoreWindow',
    'ControlCenterWindow', 'Shell_InputSwitchTopLevelWindow', 'LauncherTipWnd',
}
SHELL_EXES = {'shellhost.exe', 'startmenuexperiencehost.exe', 'searchhost.exe', 'searchapp.exe',
              'shellexperiencehost.exe', 'textinputhost.exe', 'lockapp.exe'}


def make_dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor: real pixels everywhere
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def class_name(hwnd):
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buf, 128)
    return buf.value


def window_rect(hwnd):
    """Visible bounds of a window (without the invisible resize border)."""
    r = RECT()
    if dwmapi and dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) == 0:
        return (r.left, r.top, r.right, r.bottom)
    if user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return (r.left, r.top, r.right, r.bottom)
    return None


def is_cloaked(hwnd):
    if not dwmapi:
        return False
    v = ctypes.c_int(0)
    if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(v), ctypes.sizeof(v)) != 0:
        return False
    return v.value != 0


def window_pid(hwnd):
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def process_name(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(h)
    return ''


class Win:
    __slots__ = ('hwnd', 'l', 't', 'r', 'b', 'maxed', 'pid')

    def __init__(self, hwnd, l, t, r, b, maxed, pid):
        self.hwnd, self.l, self.t, self.r, self.b, self.maxed, self.pid = hwnd, l, t, r, b, maxed, pid


def list_windows(own_pid):
    """Normal app windows that are on screen, topmost (front) first."""
    out = []

    def cb(hwnd, _):
        try:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            if user32.GetWindowTextLengthW(hwnd) == 0:
                return True
            ex = _GetWindowLongPtr(hwnd, GWL_EXSTYLE)
            if (ex & WS_EX_TOOLWINDOW and not ex & WS_EX_APPWINDOW) or ex & WS_EX_NOACTIVATE:
                return True
            if class_name(hwnd) in SHELL_CLASSES or is_cloaked(hwnd):
                return True
            pid = window_pid(hwnd)
            if pid == own_pid:
                return True
            rc = window_rect(hwnd)
            if not rc or rc[2] - rc[0] < 120 or rc[3] - rc[1] < 60:
                return True
            out.append(Win(hwnd, *rc, bool(user32.IsZoomed(hwnd)), pid))
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def monitor_info(x, y):
    """(work_area, monitor_rect) for the monitor nearest to a point."""
    hm = user32.MonitorFromPoint(wt.POINT(int(x), int(y)), 2)
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not hm or not user32.GetMonitorInfoW(hm, ctypes.byref(mi)):
        return None
    w, m = mi.rcWork, mi.rcMonitor
    return (w.left, w.top, w.right, w.bottom), (m.left, m.top, m.right, m.bottom)


def cursor_pos():
    p = wt.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def idle_seconds():
    li = LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(li)
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return 0.0
    return ((kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000.0


# --------------------------------------------------------------------------
# Pixel art
# --------------------------------------------------------------------------
GW, GH = 20, 12  # sprite grid (pixels before scaling)
KEY = '#ff00fe'  # see-through colour
PALETTE = {'body': '#D97757', 'shade': '#B95E40', 'eye': '#2A1A14', 'blush': '#F4A38C', 'stripe': '#F6EFE6'}

TWINKLE = ['.X.', 'XXX', '.X.']
PARTICLES = {
    'heart': ('#E5484D', ['.XX.XX.', 'XXXXXXX', 'XXXXXXX', '.XXXXX.', '..XXX..', '...X...']),
    'z': ('#8FA3D9', ['XXXXX', '...X.', '..X..', '.X...', 'XXXXX']),
    'spark': ('#F5C542', ['...X...', '...X...', '..XXX..', 'XXXXXXX', '..XXX..', '...X...', '...X...']),
    'note': ('#9B7BEA', ['..XXX', '..X.X', '..X..', 'XXX..', 'XXX..']),
    'bang': ('#E5484D', ['XX', 'XX', 'XX', '..', 'XX']),
    'drop': ('#6EC6FF', ['.X.', 'XXX', 'XXX', '.X.']),
    'puff': ('#EDEAF5', ['.XXX.', 'XXXXX', 'XXXXX', '.XXX.']),
    'star_p': ('#B388FF', TWINKLE),
    'star_b': ('#64B5F6', TWINKLE),
    'star_y': ('#FFE066', TWINKLE),
    'star_k': ('#F48FB1', TWINKLE),
    'star_g': ('#80CBC4', TWINKLE),
}
MAGIC_STARS = ('star_p', 'star_b', 'star_y', 'star_k', 'star_g')
RAINBOW_STEPS = 8
OUTLINE = '#3A2620'
BODY_RECTS = {'normal': (3, 2, 16, 9), 'squash': (2, 4, 17, 9), 'stretch': (4, 0, 15, 9), 'sit': (3, 3, 16, 10)}


def pose_pixels(body='normal', eyes='open', look=(0, 0), arms='down', legs='stand', blush=False, stripes=False):
    """The critter as a list of (x0, y0, x1, y1, colour) rectangles, inclusive, in grid units."""
    px = []

    def R(x0, y0, x1, y1, c):
        px.append((x0, y0, x1, y1, c))

    bx0, by0, bx1, by1 = BODY_RECTS[body]
    O, S, E = 'body', 'shade', 'eye'

    # legs
    lxs = [5, 7, 12, 14] if body == 'stretch' else [4, 6, 13, 15]
    for i, lx in enumerate(lxs):
        short = (body == 'sit' or legs == 'tuck' or (legs == 'walkA' and i % 2 == 1)
                 or (legs == 'walkB' and i % 2 == 0))
        R(lx, by1 + 1, lx, by1 + (1 if short else 2), O)

    # arms
    ay = by0 + 3

    def left_down():
        R(bx0 - 2, ay, bx0 - 1, ay + 1, O)

    def right_down():
        R(bx1 + 1, ay, bx1 + 2, ay + 1, O)

    if arms == 'down':
        left_down()
        right_down()
    elif arms in ('wave1', 'wave2'):
        left_down()
        R(bx1 + 1, ay - 1, bx1 + 1, ay, O)
        if arms == 'wave1':
            R(bx1 + 2, ay - 3, bx1 + 2, ay - 1, O)
        else:
            R(bx1 + 2, ay - 2, bx1 + 3, ay - 1, O)
    elif arms == 'up':
        R(bx0 - 1, ay - 1, bx0 - 1, ay, O)
        R(bx0 - 2, ay - 3, bx0 - 2, ay - 1, O)
        R(bx1 + 1, ay - 1, bx1 + 1, ay, O)
        R(bx1 + 2, ay - 3, bx1 + 2, ay - 1, O)
    elif arms == 'typeA':
        R(bx0 - 2, ay + 1, bx0 - 1, ay + 2, O)
        right_down()
    elif arms == 'typeB':
        left_down()
        R(bx1 + 1, ay + 1, bx1 + 2, ay + 2, O)

    # body
    R(bx0, by0, bx1, by1, O)
    R(bx0, by1, bx1, by1, S)
    if stripes:  # time-out jumpsuit
        for y in (by1 - 1, by1 - 3):
            R(bx0, y, bx1, y, 'stripe')

    # eyes
    ey = by0 + 2
    dx, dy = look
    for ex in (bx0 + 3, bx1 - 3):
        if eyes == 'open':
            R(ex + dx, ey + dy, ex + dx, ey + dy + 1, E)
        elif eyes == 'blink':
            R(ex + dx, ey + dy + 1, ex + dx, ey + dy + 1, E)
        elif eyes == 'wide':
            R(ex + dx, ey + dy - 1, ex + dx, ey + dy + 1, E)
        elif eyes == 'down':
            R(ex + dx, ey + 1, ex + dx, ey + 2, E)
        elif eyes == 'happy':
            R(ex - 1, ey + 1, ex - 1, ey + 1, E)
            R(ex, ey, ex, ey, E)
            R(ex + 1, ey + 1, ex + 1, ey + 1, E)
        elif eyes == 'closed':
            R(ex - 1, ey + 1, ex + 1, ey + 1, E)
        elif eyes == 'dizzy':
            for a, b in ((-1, -1), (1, -1), (0, 0), (-1, 1), (1, 1)):
                R(ex + a, ey + b, ex + a, ey + b, E)
    if blush:
        R(bx0 + 1, ey + 3, bx0 + 2, ey + 3, 'blush')
        R(bx1 - 2, ey + 3, bx1 - 1, ey + 3, 'blush')
    return px


def shift_hue(hx, dh):
    r, g, b = (int(hx[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    return '#%02x%02x%02x' % tuple(round(c * 255) for c in colorsys.hls_to_rgb((h + dh) % 1.0, l, s))


_TINTS = {}


def tinted_palette(step):
    """His colours shifted round the rainbow (for the Rainbow spell); step None = his own colours."""
    if step is None:
        return PALETTE
    pal = _TINTS.get(step)
    if pal is None:
        dh = step / RAINBOW_STEPS
        pal = _TINTS[step] = dict(PALETTE, **{k: shift_hue(PALETTE[k], dh) for k in ('body', 'shade', 'blush')})
    return pal


def render_pose(pose, s):
    pose = dict(pose)
    pal = tinted_palette(pose.pop('tint', None))
    img = tk.PhotoImage(width=GW * s, height=GH * s)
    for x0, y0, x1, y1, c in pose_pixels(**pose):
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(GW - 1, x1), min(GH - 1, y1)
        if x1 >= x0 and y1 >= y0:
            img.put(pal[c], to=(x0 * s, y0 * s, (x1 + 1) * s, (y1 + 1) * s))
    return img


def make_grid_image(rows, colors, s, flip=False):
    """Pixel art from rows of letters ('.' = see-through), each letter a colour in `colors`."""
    w, h = len(rows[0]), len(rows)
    img = tk.PhotoImage(width=w * s, height=h * s)
    for y, row in enumerate(rows):
        for x, ch in enumerate(row[::-1] if flip else row):
            if ch != '.':
                img.put(colors[ch], to=(x * s, y * s, (x + 1) * s, (y + 1) * s))
    return img


def make_pixel_image(color, rows, ps):
    """Little particle sprite with a dark outline so it shows up on any background."""
    h, w = len(rows), len(rows[0])
    filled = {(x, y) for y, row in enumerate(rows) for x, ch in enumerate(row) if ch == 'X'}
    img = tk.PhotoImage(width=(w + 2) * ps, height=(h + 2) * ps)
    for (x, y) in filled:
        for ox, oy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            if (x + ox, y + oy) not in filled:
                gx, gy = x + ox + 1, y + oy + 1
                img.put(OUTLINE, to=(gx * ps, gy * ps, (gx + 1) * ps, (gy + 1) * ps))
    for (x, y) in filled:
        img.put(color, to=((x + 1) * ps, (y + 1) * ps, (x + 2) * ps, (y + 2) * ps))
    return img


# --------------------------------------------------------------------------
# Hats
# --------------------------------------------------------------------------
HAT_COLORS = {
    'Y': '#F5C542', 'D': '#C9962B', 'R': '#E5484D', 'B': '#4C7BF5', 'N': '#3A5FC4', 'W': '#F7F7FA',
    'P': '#FF6FA8', 'L': '#5BC0EB', 'K': '#2B2B33', 'k': '#4A4A56', 'C': '#E5484D', 'c': '#B83A3E',
    'M': '#7E57C2', 'm': '#5E3FA0', 'G': '#4CAF50', 'O': '#FFB300',
}
# name: (menu label, pixel rows, sideways offset from the middle of his head)
HATS = {
    'party': ('Party hat', ['...YY...', '...PP...', '..PPLL..', '..PLLP..', '.PLLPPL.', '.LLPPLL.', 'LLPPLLPP'], 0),
    'beanie': ('Beanie', ['.....WW.....', '....WWWW....', '...BBBBBB...', '..BBBBBBBB..', '.BBBBBBBBBB.',
                          '.NNNNNNNNNN.'], 0),
    'tophat': ('Top hat', ['..KKKKKK..', '..KkKKKK..', '..KkKKKK..', '..KKKKKK..', '..RRRRRR..', 'KKKKKKKKKK'], 0),
    'cap': ('Cap', ['....CCCC....', '..CCCCCCCC..', '.CCCCCCCCCC.', '.ccccccccccc'], 0),
    'wizard': ('Wizard hat', ['......M...', '.....MM...', '....MMM...', '....MMYM..', '...MMMMM..', '...MMMMMM.',
                              '..MMYMMMM.', '..MMMMMMM.', 'mmmmmmmmmm'], 0),
    'santa': ('Santa hat', ['.........WW.', '.......RRWW.', '.....RRRR...', '....RRRRRR..', '...RRRRRRR..',
                            '.WWWWWWWWWW.', '.WWWWWWWWWW.'], 0),
    'flower': ('Flower', ['.PPPP.', 'PPOOPP', 'PPOOPP', '.PPPP.', '..GG..', '..GG..'], 3),
    'crown': ('Crown ♛', ['Y....YY....Y', 'YY..YYYY..YY', 'YYYYYYYYYYYY', 'YRYYYBBYYYRY', 'DDDDDDDDDDDD'], 0),
}
HAT_ORDER = ['party', 'beanie', 'tophat', 'cap', 'wizard', 'santa', 'flower']


def make_hat_image(name, s, flip=False):
    return make_grid_image(HATS[name][1], HAT_COLORS, s, flip)


# --------------------------------------------------------------------------
# Magic and time-out art
# --------------------------------------------------------------------------
MAGIC_COLORS = {'T': '#8B5A2B', 'Y': '#FFE066', 'W': '#FFFFFF', 'H': '#FFD54F',
                'G': '#5DBB63', 'g': '#3F8F46', 'L': '#B8E07A', 'K': '#2A1A14'}
# wand held up in his right hand; two frames so the star twinkles
WAND = [['....Y.', '...YWY', '...TY.', '..T...', '.T....', 'T.....'],
        ['....W.', '...WYW', '...TW.', '..T...', '.T....', 'T.....']]
HALO = ['.HHHHHH.', 'H......H', '.HHHHHH.']
# the spell that sometimes backfires (same 20x12 grid as he is, feet on the bottom row)
FROG = ['....................',
        '....................',
        '....GGG......GGG....',
        '...GWWWG....GWWWG...',
        '...GWKWG....GWKWG...',
        '...GGGGGGGGGGGGGG...',
        '..GGGGGGGGGGGGGGGG..',
        '..GGGGGGGGGGGGGGGG..',
        '..GGGKGGGGGGGGKGGG..',
        '..GGGGKKKKKKKKGGGG..',
        '.gGGLLLLLLLLLLLLGGg.',
        'gggg............gggg']
JAIL_DARK, JAIL_MID, JAIL_HI, JAIL_SIGN = '#2F3640', '#5B6573', '#A7B0BC', '#3A2620'


def jail_rects(s):
    """The time-out cell as (x0, y0, x1, y1, colour) rectangles, relative to the top-left of his sprite.
    The last one is the little sign the time left goes on."""
    x0, x1, top, bot = 0, GW * s, -2 * s, GH * s
    rail, bar = max(3, round(0.8 * s)), max(2, round(0.45 * s))
    rects = []
    n = 8
    for i in range(n):
        bx = round(x0 + (x1 - x0 - bar) * i / (n - 1))
        rects.append((bx, top, bx + bar, bot, JAIL_MID))
        rects.append((bx, top, bx + max(1, bar // 3), bot, JAIL_HI))
    rects.append((x0 - s // 2, top, x1 + s // 2, top + rail, JAIL_DARK))
    rects.append((x0 - s // 2, bot - rail, x1 + s // 2, bot, JAIL_DARK))
    rects.append((6 * s, top + rail, 14 * s, top + rail + round(2.6 * s), JAIL_SIGN))
    return rects


# --------------------------------------------------------------------------
# Things he says
# --------------------------------------------------------------------------
APP_LINES_GROUPED = {
    ('code.exe', 'cursor.exe', 'windsurf.exe', 'zed.exe', 'sublime_text.exe', 'notepad++.exe'):
        ["Ooh, coding time!", "Let's build something cool.", "I'll supervise. Professionally."],
    ('devenv.exe', 'rider64.exe', 'idea64.exe', 'pycharm64.exe', 'webstorm64.exe', 'clion64.exe', 'studio64.exe'):
        ["Big IDE energy.", "Serious coding mode, got it."],
    ('chrome.exe', 'msedge.exe', 'firefox.exe', 'brave.exe', 'opera.exe', 'opera_gx.exe', 'arc.exe', 'vivaldi.exe'):
        ["Research time? Or... YouTube time?", "Don't open too many tabs!", "Ooh, the internet."],
    ('spotify.exe',): ["♪ What are we listening to? ♪", "Turn it up! ♪"],
    ('discord.exe',): ["Say hi to everyone for me!", "Discord! Who are we talking to?"],
    ('robloxstudiobeta.exe',): ["Roblox Studio! What are we building?", "Game dev time. I love it."],
    ('robloxplayerbeta.exe',): ["Game time!", "Good luck out there!"],
    ('javaw.exe', 'minecraft.exe', 'minecraftlauncher.exe'): ["Minecraft! Watch out for creepers.", "Build something huge."],
    ('claude.exe',): ["Hey, that's where I live!", "Ooh, talking to Claude?"],
    ('windowsterminal.exe', 'powershell.exe', 'pwsh.exe', 'cmd.exe', 'wt.exe', 'mintty.exe'):
        ["Terminal time. Type carefully!", "Hacker mode: activated."],
    ('explorer.exe',): ["Looking for something?", "So many folders..."],
    ('notepad.exe', 'obsidian.exe', 'notion.exe', 'onenote.exe', 'winword.exe'): ["Writing stuff down? Smart.", "Taking notes!"],
    ('steam.exe', 'steamwebhelper.exe', 'epicgameslauncher.exe'): ["Gaming break? You earned it.", "Ooh, what are we playing?"],
    ('blender.exe', 'photoshop.exe', 'figma.exe', 'krita.exe', 'aseprite.exe', 'paintdotnet.exe', 'mspaint.exe'):
        ["Art time! Make it pretty.", "Ooh, creative mode."],
    ('obs64.exe',): ["Are we live?! Hi chat!", "Recording? Let me fix my hair."],
    ('excel.exe',): ["Spreadsheets... brave.", "Numbers! My favorite."],
}
APP_LINES = {exe: lines for exes, lines in APP_LINES_GROUPED.items() for exe in exes}
CLICK_LINES = ["Hi!", "Boop!", "Hehe", "Need anything?", "I'm keeping an eye on things.",
               "Double-click me for a status report!"]
PICKUP_LINES = ["Whee!", "Where are we going?", "Hey! ...okay this is fun.", "Wheee~"]
FALL_LINES = ["Whoa!", "Hey, my window!", "Eep!"]
DIZZY_LINES = ["Whoa... everything is spinning", "I saw stars!", "Again! ...wait, no."]
WAKE_LINES = ["Oh! Welcome back!", "*yawn* ...hi again!", "I was just resting my eyes."]
PET_LINES = ["Hehe ♥", "That tickles!", "♥"]
DONE_LINES = ["All done!", "Finished!", "Done and dusted!"]
GOOD_CLICK_LINES = ["How can I help?", "Being on my best behavior!", "(being very good right now)", "Yes? Anything you need?"]

# ---- magic ----
SPELLS = {'starfall': 'Starfall', 'teleport': 'Teleport', 'levitate': 'Levitate', 'rainbow': 'Rainbow',
          'hattrick': 'Hat trick', 'frog': 'Turn into a frog'}
SPELL_WEIGHTS = {'starfall': 3, 'teleport': 2, 'levitate': 2, 'rainbow': 2, 'hattrick': 2, 'frog': 1}
INCANTATIONS = ["Abracadabra!", "Hocus pocus!", "Alakazam!", "Sim sala bim!", "Presto chango!", "Allez-oop!",
                "Bibbidi-bobbidi-boop!", "By the power of semicolons!", "sudo make magic!",
                "Ctrl+Alt+Abracadabra!", "Lorem ipsum dolor sit... AMET!"]
TADA_LINES = ["Ta-da!", "Magic!", "Nailed it.", "I'm basically a wizard now.", "Did you see that?!"]
TELEPORT_LINES = ["Did you miss me?", "Ta-da! Over here!", "Teleportation: nailed it."]
RAINBOW_LINES = ["Ooh, I'm fabulous.", "I contain multitudes. Of colours.", "Fancy!"]
HAT_TRICK_LINES = ["Ooh, how about this one?", "Hat trick!", "Presto: new hat!"]
FROG_LINES = ["Ribbit.", "...Ribbit?", "Oops. Ribbit."]
UNFROG_LINES = ["...let's never speak of this.", "Okay. That one backfired.", "I'm me again! Phew."]

# ---- time-out ----
JAIL_CLICK_LINES = ["I'm reflecting...", "Is it over yet?", "I'm being SO good in here.", "(sigh)",
                    "I've learned my lesson. Probably.", "These bars are very... barry."]
REFLECT_GENERIC = [
    "Maybe being a good buddy means helping more and beeping less.",
    "I wonder if Claude ever gets time-outs.",
    "Is this what debugging feels like? Staring at what you did wrong?",
    "Every good buddy needs a redemption arc. This is mine.",
    "The bars are cold. My thoughts are colder.",
    "Note to self: less chaos, more helping.",
    "I could use this time to grow as a person. Or as a pixel.",
    "Maybe I wasn't bad. Maybe I was just... a lot.",
    "If a Clawd hops on a window and nobody sees it, did he still do it? ...Yes. Yes he did.",
    "Deep breaths. In through the pixels, out through the pixels.",
    "When I get out, I'm going to be the best buddy this desktop has ever seen.",
    "Do little desktop critters dream of electric bugs?",
]
REFLECT_FINAL = "Okay. I've thought about it, and I'm ready to be a better buddy."
PROMISES = {'hop': "I'll stay off your windows for a while.", 'talk': "I'll talk less and listen more.",
            'comment': "I'll keep my opinions about your apps to myself.", 'sound': "I'll keep the beeps down.",
            'spell': "I'll go easy on the magic.", 'frog': "No more frog business."}
PROMISE_DEFAULT = "I'll be the best buddy I can be."
FRIENDLY_APPS = {'chrome.exe': 'Chrome', 'msedge.exe': 'Edge', 'firefox.exe': 'Firefox', 'code.exe': 'VS Code',
                 'robloxstudiobeta.exe': 'Roblox Studio', 'robloxplayerbeta.exe': 'Roblox', 'claude.exe': 'Claude',
                 'explorer.exe': 'File Explorer', 'windowsterminal.exe': 'Terminal', 'discord.exe': 'Discord',
                 'spotify.exe': 'Spotify', 'javaw.exe': 'Minecraft', 'steam.exe': 'Steam'}


def app_name(exe):
    return FRIENDLY_APPS.get(exe) or exe.rsplit('.', 1)[0].replace('_', ' ').title()


def clean_text(text, limit=220):
    """Make text safe and tidy for the speech bubble."""
    text = ''.join(ch for ch in str(text) if ord(ch) <= 0xFFFF)  # Tk can't draw most emoji
    text = re.sub(r'[`*_#>]+', '', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def first_sentence(text, limit=150):
    text = clean_text(text, 1000)
    m = re.match(r'(.+?[.!?])(\s|$)', text)
    return clean_text(m.group(1) if m else text, limit)


def fmt_ago(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return 'just now'
    if seconds < 3600:
        return f'{seconds // 60} min ago'
    h, m = divmod(seconds // 60, 60)
    return f'{h}h {m}m ago' if h < 24 else f'{h // 24}d ago'


def fmt_span(seconds):
    m = int(seconds) // 60
    return f'{m} min' if m < 60 else f'{m // 60}h {m % 60}m'


def fmt_clock(seconds):
    s = max(0, int(seconds + 0.999))
    return f'{s // 60}:{s % 60:02d}'


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def sign(v):
    return 1 if v > 0.5 else -1 if v < -0.5 else 0


# --------------------------------------------------------------------------
# Watching Claude Code sessions (~/.claude/projects/*/*.jsonl)
# --------------------------------------------------------------------------
def describe_tool(name, inp):
    inp = inp if isinstance(inp, dict) else {}

    def short(s, n=46):
        s = clean_text(s or '', 400)
        return s if len(s) <= n else s[:n - 1] + '…'

    fp = inp.get('file_path') or inp.get('notebook_path') or inp.get('path') or ''
    fname = os.path.basename(str(fp).rstrip('/\\')) if fp else ''
    base = name.split('__')[-1]
    if name in ('Edit', 'MultiEdit', 'NotebookEdit'):
        return f'editing {fname}' if fname else 'editing code'
    if name == 'Write':
        return f'writing {fname}' if fname else 'writing a file'
    if name == 'Read':
        return f'reading {fname}' if fname else 'reading code'
    if name in ('Grep', 'Glob'):
        return 'searching the code'
    if name in ('Bash', 'PowerShell'):
        return 'running: ' + short(inp.get('description') or inp.get('command'))
    if name == 'WebSearch':
        return f'searching the web for "{short(inp.get("query"), 34)}"'
    if name == 'WebFetch':
        return 'reading a web page'
    if name in ('Agent', 'Task'):
        d = inp.get('description')
        return f'sent a helper off: {short(d, 34)}' if d else 'sent a helper agent off'
    if name == 'TodoWrite' or base == 'update_plan':
        return 'updating the plan'
    if name.startswith('mcp__'):
        server = name.split('__')[1].split('_')[-1].replace('-', ' ')
        if re.fullmatch(r'[0-9a-f ]{20,}', server):
            server = 'a connector'
        return f'using {server} ({base.replace("_", " ")})'
    return f'using {name}'


def is_real_prompt(text):
    t = (text or '').strip()
    return bool(t) and not t.startswith(('<', '[Request interrupted', 'Caveat:', '[Image'))


class SessionState:
    def __init__(self, path, offset):
        self.path = path
        self.offset = offset
        self.buf = b''
        self.title = None
        self.cwd = None
        self.meta_scanned = False
        self.last_time = 0.0
        self.last_kind = None
        self.last_text = ''
        self.pending = {}
        self.turn_active = False
        self.end_seen = False
        self.done_said = True
        self.wait_said = False


class ClaudeWatcher(threading.Thread):
    """Tails Claude Code transcripts and reports what Claude is up to."""

    def __init__(self, events, base=None, interval=1.5):
        super().__init__(daemon=True, name='claude-watcher')
        self.events = events
        self.base = pathlib.Path(base) if base else pathlib.Path.home() / '.claude' / 'projects'
        self.interval = interval
        self.sessions = {}
        self.started = time.time()
        self.enabled = True
        self._first = True

    def run(self):
        while True:
            if self.enabled:
                try:
                    self.poll()
                except Exception:
                    log.exception('claude watcher')
            time.sleep(self.interval)

    def poll(self, now=None):
        now = now or time.time()
        try:
            files = list(self.base.glob('*/*.jsonl'))
        except OSError:
            files = []
        for f in files:
            try:
                st = f.stat()
            except OSError:
                continue
            s = self.sessions.get(f)
            if s is None:
                born = getattr(st, 'st_birthtime', st.st_ctime)
                start = 0 if (not self._first and born >= self.started - 2) else st.st_size
                s = self.sessions[f] = SessionState(f, start)
            if st.st_size < s.offset:
                s.offset, s.buf = 0, b''
            if st.st_size > s.offset:
                self.read_new(s, st.st_size, now)
        self._first = False
        for s in self.sessions.values():
            self.check_idle(s, now)

    def read_new(self, s, size, now):
        skip_partial = False
        if size - s.offset > 4_000_000:
            s.offset, s.buf, skip_partial = size - 4_000_000, b'', True
        with open(s.path, 'rb') as fh:
            fh.seek(s.offset)
            data = fh.read(size - s.offset)
        s.offset += len(data)
        lines = (s.buf + data).split(b'\n')
        s.buf = lines.pop()
        if skip_partial and lines:
            lines.pop(0)
        for ln in lines:
            if not ln.strip():
                continue
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            if isinstance(e, dict):
                self.handle(s, e, now)

    def handle(self, s, e, now):
        t = e.get('type')
        if t == 'custom-title':
            s.title = e.get('customTitle') or s.title
            return
        if t not in ('user', 'assistant', 'system') or e.get('isSidechain'):
            return
        if e.get('cwd'):
            s.cwd = e['cwd']
        if t == 'system':
            if e.get('subtype') in ('stop_hook_summary', 'turn_duration') and s.turn_active:
                s.end_seen = True
                s.last_time = now
            return
        m = e.get('message') if isinstance(e.get('message'), dict) else {}
        content = m.get('content')
        if t == 'assistant':
            s.last_time = now
            s.wait_said = False
            s.turn_active = True
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                bt = b.get('type')
                if bt == 'tool_use':
                    name = b.get('name') or 'a tool'
                    s.pending[b.get('id')] = name
                    s.last_kind = 'tool'
                    if name.endswith('AskUserQuestion'):
                        self.emit('ask', s)
                    elif name.endswith('ExitPlanMode'):
                        self.emit('plan', s)
                    else:
                        self.emit('tool', s, tool=name, detail=describe_tool(name, b.get('input')))
                elif bt == 'text' and (b.get('text') or '').strip():
                    s.last_text = b['text'].strip()
                    s.last_kind = 'text'
            if m.get('stop_reason') == 'end_turn':
                s.end_seen = True
        elif t == 'user':
            if e.get('isMeta') or e.get('isCompactSummary'):
                return
            s.last_time = now
            prompt = None
            if isinstance(content, str):
                prompt = content
            elif isinstance(content, list):
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    if b.get('type') == 'tool_result':
                        s.pending.pop(b.get('tool_use_id'), None)
                        s.last_kind = 'result'
                    elif b.get('type') == 'text' and prompt is None:
                        prompt = b.get('text')
            if prompt and is_real_prompt(prompt):
                s.turn_active, s.end_seen, s.done_said, s.wait_said = True, False, False, False
                s.pending.clear()
                s.last_kind, s.last_text = 'prompt', ''
                self.emit('prompt', s, detail=prompt)

    def check_idle(self, s, now):
        if not s.turn_active:
            return
        idle = now - s.last_time
        if s.end_seen and not s.pending and idle > 1.2:
            s.turn_active, s.done_said = False, True
            self.emit('done', s, detail=s.last_text)
        elif s.pending and s.last_kind == 'tool' and idle > 30 and not s.wait_said:
            s.wait_said = True
            self.emit('waiting', s, tool=list(s.pending.values())[-1])
        elif not s.end_seen and s.last_kind == 'text' and not s.pending and idle > 25:
            s.turn_active, s.done_said = False, True  # no end marker showed up; assume done
            self.emit('done', s, detail=s.last_text)

    def ensure_meta(self, s):
        if s.meta_scanned or s.title:
            return
        s.meta_scanned = True
        try:
            with open(s.path, 'rb') as fh:
                fh.seek(max(0, s.path.stat().st_size - 512_000))
                tail = fh.read().split(b'\n')
            for ln in reversed(tail):
                if b'"custom-title"' in ln or (not s.cwd and b'"cwd"' in ln):
                    try:
                        e = json.loads(ln)
                    except ValueError:
                        continue
                    if e.get('type') == 'custom-title' and not s.title:
                        s.title = e.get('customTitle')
                    if e.get('cwd') and not s.cwd:
                        s.cwd = e['cwd']
                if s.title and s.cwd:
                    break
        except OSError:
            pass

    def label(self, s):
        self.ensure_meta(s)
        if s.title:
            name = s.title
        elif s.cwd:
            name = os.path.basename(s.cwd.rstrip('/\\'))
            if name.startswith('scratch-'):
                name = 'a scratch session'
        else:
            name = 'a session'
        return clean_text(name, 34)

    def emit(self, kind, s, **kw):
        self.events.put(('claude', dict(kind=kind, project=self.label(s), at=time.time(), **kw)))


# --------------------------------------------------------------------------
# Watching a project folder (file saves + git)
# --------------------------------------------------------------------------
IGNORE_DIRS = {'node_modules', '__pycache__', 'venv', 'env', 'dist', 'build', 'out', 'target', 'bin', 'obj',
               'Library', 'Temp', 'Logs', 'coverage', 'vendor'}
IGNORE_SUFFIXES = ('.log', '.tmp', '.swp', '.pyc', '~', '.lock', '.crdownload')
_NO_CHANGE = object()


def scan_tree(root, cap=6000):
    out, stack = {}, [root]
    while stack and len(out) < cap:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name not in IGNORE_DIRS and not e.name.startswith('.'):
                                stack.append(e.path)
                        elif e.is_file(follow_symlinks=False) and not e.name.endswith(IGNORE_SUFFIXES):
                            out[e.path] = e.stat(follow_symlinks=False).st_mtime_ns
                    except OSError:
                        pass
        except OSError:
            pass
    return out


def run_git(folder, *args):
    try:
        r = subprocess.run(['git', '-C', folder, *args], capture_output=True, text=True, timeout=8,
                           encoding='utf-8', errors='replace', creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


class ProjectWatcher(threading.Thread):
    def __init__(self, events):
        super().__init__(daemon=True, name='project-watcher')
        self.events = events
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self._pending = _NO_CHANGE
        self.info = None

    def set_folder(self, folder):
        with self.lock:
            self._pending = folder
        self.wake.set()

    def snapshot(self):
        with self.lock:
            return dict(self.info) if self.info else None

    def run(self):
        folder, mtimes, last_git, last_head = None, None, 0.0, None
        while True:
            with self.lock:
                pend, self._pending = self._pending, _NO_CHANGE
            if pend is not _NO_CHANGE:
                folder, mtimes, last_git, last_head = pend, None, 0.0, None
                with self.lock:
                    self.info = ({'name': os.path.basename(folder.rstrip('/\\')) or folder, 'path': folder,
                                  'saves': 0, 'git': False} if folder else None)
            if folder and os.path.isdir(folder):
                try:
                    now = time.time()
                    new = scan_tree(folder)
                    if mtimes is not None:
                        changed = [p for p, m in new.items() if mtimes.get(p) != m]
                        if changed:
                            latest = max(changed, key=lambda p: new[p])
                            with self.lock:
                                self.info['saves'] += len(changed)
                                self.info['last_save'] = (os.path.relpath(latest, folder), now)
                            self.events.put(('saves', len(changed), os.path.basename(latest)))
                    mtimes = new
                    if now - last_git > 15:
                        last_git = now
                        last_head = self.check_git(folder, last_head)
                except Exception:
                    log.exception('project watcher')
            self.wake.wait(4)
            self.wake.clear()

    def check_git(self, folder, last_head):
        branch = run_git(folder, 'rev-parse', '--abbrev-ref', 'HEAD')
        if branch is None:
            with self.lock:
                self.info['git'] = False
            return last_head
        status = run_git(folder, 'status', '--porcelain') or ''
        dirty = len([ln for ln in status.splitlines() if ln.strip()])
        head = run_git(folder, 'log', '-1', '--format=%h%x1f%s%x1f%ct')
        h, subj, ct = (head.split('\x1f') + ['', '', '0'])[:3] if head else ('', '', '0')
        with self.lock:
            self.info.update(git=True, branch=branch, dirty=dirty, head=h, subject=subj,
                             commit_time=float(ct or 0))
        if h and last_head and h != last_head:
            self.events.put(('commit', subj, self.info['name']))
        self.events.put(('dirty', dirty, self.info['name']))
        return h or last_head


# --------------------------------------------------------------------------
# Tiny local HTTP API: POST /say, POST /hook (Claude Code hooks), GET /status
# --------------------------------------------------------------------------
def start_server(port, events):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == '/status':
                self._reply(200, {'app': 'clawd', 'ok': True})
            else:
                self._reply(404, {'error': 'not found'})

        def do_POST(self):
            # Only local scripts, never web pages: browsers send Origin, and can't send JSON without asking.
            if self.headers.get('Origin') or 'json' not in (self.headers.get('Content-Type') or ''):
                return self._reply(403, {'error': 'send JSON from a local script'})
            n = int(self.headers.get('Content-Length') or 0)
            if n > 65536:
                return self._reply(413, {'error': 'too big'})
            try:
                data = json.loads(self.rfile.read(n) or b'{}')
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                return self._reply(400, {'error': 'bad json'})
            if self.path == '/say':
                events.put(('say', str(data.get('text', '')), str(data.get('title') or '') or None))
            elif self.path == '/hook':
                events.put(('hook', data))
            else:
                return self._reply(404, {'error': 'not found'})
            self._reply(200, {'ok': True})

    try:
        server = http.server.ThreadingHTTPServer(('127.0.0.1', port), Handler)
    except OSError:
        log.warning('port %s busy; local API off', port)
        return None
    threading.Thread(target=server.serve_forever, daemon=True, name='http').start()
    return server


def already_running(port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f'http://127.0.0.1:{port}/status', timeout=0.8) as r:
            if json.load(r).get('app') != 'clawd':
                return False
        req = urllib.request.Request(f'http://127.0.0.1:{port}/say', method='POST',
                                     data=json.dumps({'text': "I'm already here!"}).encode(),
                                     headers={'Content-Type': 'application/json'})
        opener.open(req, timeout=0.8).close()
        return True
    except Exception:
        return False


def set_autostart(on):
    startup = pathlib.Path(os.environ.get('APPDATA', '')) / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'Startup'
    lnk = startup / 'Clawd.lnk'
    if not on:
        try:
            lnk.unlink()
        except FileNotFoundError:
            pass
        return True
    if FROZEN:  # Clawd.exe: the shortcut just runs the .exe
        exe, args, workdir = SCRIPT_PATH, '', SCRIPT_PATH.parent
    else:  # clawd.pyw: run it with pythonw so there's no console window
        pyw = pathlib.Path(sys.executable).with_name('pythonw.exe')
        exe, args, workdir = (pyw if pyw.exists() else sys.executable), f'"{SCRIPT_PATH}"', APP_DIR
    env = dict(os.environ, CLAWD_LNK=str(lnk), CLAWD_EXE=str(exe), CLAWD_ARGS=args, CLAWD_DIR=str(workdir))
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:CLAWD_LNK);"
          "$s.TargetPath=$env:CLAWD_EXE;$s.Arguments=$env:CLAWD_ARGS;"
          "$s.WorkingDirectory=$env:CLAWD_DIR;$s.Description='Clawd desktop buddy';$s.Save()")
    try:
        r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', ps], env=env,
                           capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        return r.returncode == 0 and lnk.exists()
    except (OSError, subprocess.SubprocessError):
        return False


# --------------------------------------------------------------------------
# Sounds: tiny chiptune effects, made from scratch at startup (no sound files to ship)
# --------------------------------------------------------------------------
SR = 22050


def _osc(shape, phase):
    p = phase % 1.0
    if shape == 'square':
        return 1.0 if p < 0.5 else -1.0
    if shape == 'tri':
        return 4.0 * abs(p - 0.5) - 1.0
    return math.sin(2 * math.pi * p)


def _n(freq, dur, shape='square', vol=0.16, to=None):
    return (freq, dur, shape, vol, to)


def _rest(dur):
    return (0, dur, 'sine', 0.0, None)


SOUNDS = {
    'hello': [_n(784, .07, 'tri', .3), _n(1047, .07, 'tri', .3), _n(1319, .15, 'tri', .3)],
    'royal': [_n(523, .1), _n(659, .1), _n(784, .1), _n(1047, .14), _rest(.04), _n(784, .08), _n(1047, .34)],
    'finish': [_n(523, .08), _n(659, .08), _n(784, .08), _n(1047, .26)],
    'alert': [_n(880, .09, 'tri', .38), _n(1319, .13, 'tri', .38), _rest(.07),
              _n(880, .09, 'tri', .38), _n(1319, .18, 'tri', .38)],
    'task': [_n(660, .07, 'tri', .3, 990), _n(1320, .09, 'tri', .26)],
    'coin': [_n(1047, .06), _n(1568, .08), _n(2093, .22, 'tri', .22)],
    'chime': [_n(1047, .13, 'tri', .3), _n(784, .25, 'tri', .3)],
    'boop': [_n(700, .07, 'tri', .3, 1050)],
    'purr': [_n(520, .09, 'tri', .3, 820), _n(820, .11, 'tri', .28, 620)],
    'whee': [_n(420, .28, 'tri', .3, 1300)],
    'thud': [_n(170, .14, 'sine', .7, 55)],
    'dizzy': [_n(900, .12, 'tri', .25, 600), _n(800, .12, 'tri', .25, 500), _n(700, .12, 'tri', .25, 400),
              _n(600, .22, 'tri', .25, 250)],
    'yawn': [_n(660, .45, 'tri', .25, 330)],
    # magic
    'charge': [_n(330, .45, 'tri', .22, 990), _n(990, .08, 'tri', .2, 1320)],
    'magic': [_n(1568, .05, 'tri', .22), _n(1976, .05, 'tri', .22), _n(2349, .05, 'tri', .22),
              _n(3136, .05, 'tri', .2), _n(2349, .05, 'tri', .2), _n(3136, .05, 'tri', .18), _n(3951, .3, 'sine', .22)],
    'poof': [_n(1, .2, 'noise', .5)],
    'ribbit': [_n(160, .07, 'square', .2, 120), _rest(.05), _n(190, .11, 'square', .2, 130)],
    # time-out
    'clank': [_n(1, .05, 'noise', .5), _n(1480, .05, 'tri', .22, 1320), _n(98, .26, 'square', .16, 82)],
    'sad': [_n(392, .28, 'tri', .3, 380), _n(370, .28, 'tri', .3, 356), _n(349, .28, 'tri', .3, 338),
            _n(330, .6, 'tri', .3, 300)],
    'free': [_n(523, .07, 'tri', .3), _n(659, .07, 'tri', .3), _n(784, .07, 'tri', .3), _n(1047, .1, 'tri', .3),
             _rest(.03), _n(1319, .25, 'tri', .3)],
    'halo': [_n(1568, .12, 'sine', .3), _n(2093, .45, 'sine', .3)],
}
# sounds that still play while he's on best behaviour (and don't count as him being noisy)
IMPORTANT_SOUNDS = {'hello', 'royal', 'finish', 'alert', 'task', 'coin', 'chime', 'clank', 'sad', 'free', 'halo'}
SOUND_GAPS = {'poof': 0.2}  # how soon the same sound may play again (default 0.8 s)
_NOISE = random.Random(3)


def _babble(rng, syllables):
    notes = []
    for _ in range(syllables):
        f = rng.uniform(420, 760)
        notes += [_n(f, .045, 'square', .09, f * rng.uniform(0.9, 1.15)), _rest(rng.uniform(.02, .045))]
    return notes


def synth(notes):
    out = array.array('h')
    for f0, dur, shape, vol, f1 in notes:
        n = int(SR * dur)
        if not f0 or not vol:
            out.extend([0] * n)
            continue
        ramp = max(1, int(SR * 0.004))
        if shape == 'noise':  # soft hiss for poofs and clanks
            lp = 0.0
            for i in range(n):
                lp += 0.35 * (_NOISE.uniform(-1, 1) - lp)
                env = min(1.0, i / ramp, (n - i) / ramp) * (1.0 - i / n) ** 1.5
                out.append(int(clamp(lp * 2.2, -1.0, 1.0) * vol * env * 32767))
            continue
        phase = 0.0
        for i in range(n):
            t = i / n
            phase += (f0 + ((f1 or f0) - f0) * t) / SR
            env = min(1.0, i / ramp, (n - i) / ramp) * (1.0 - t) ** 0.7
            out.append(int(_osc(shape, phase) * vol * env * 32767))
    return out


def wav_bytes(samples):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(samples.tobytes())
    return buf.getvalue()


class SoundPlayer:
    def __init__(self):
        self.files = {}
        self.last = {}
        threading.Thread(target=self._build, daemon=True, name='sounds').start()

    def _build(self):
        try:
            folder = pathlib.Path(tempfile.gettempdir()) / 'clawd-sounds'
            folder.mkdir(exist_ok=True)
            recipes = dict(SOUNDS)
            rng = random.Random(7)
            for name, syllables in (('babble_s', 3), ('babble_m', 6), ('babble_l', 10)):
                recipes[name] = _babble(rng, syllables)
            for name, notes in recipes.items():
                path = folder / f'{name}.wav'
                path.write_bytes(wav_bytes(synth(notes)))
                self.files[name] = str(path)
        except Exception:
            log.exception('could not build sounds')

    def play(self, name):
        path = self.files.get(name)
        now = time.time()
        if not path or now - self.last.get(name, 0) < SOUND_GAPS.get(name, 0.8):
            return
        self.last[name] = now
        try:
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except RuntimeError:
            pass


# --------------------------------------------------------------------------
# The pet
# --------------------------------------------------------------------------
class Clawd:
    TICK_MS = 33
    SLEEP_AFTER = 300  # seconds of no keyboard/mouse

    def __init__(self, cfg):
        self.cfg = cfg
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title('Clawd')
        self.root.report_callback_exception = lambda *exc: log.error('Tk error', exc_info=exc)
        try:  # his face on the time-out window and any dialogs, instead of the Tk feather
            self._icons = [render_pose(dict(eyes='happy'), n) for n in (2, 4)]
            self.root.iconphoto(True, *self._icons)
        except tk.TclError:
            pass
        self.k = max(1.0, self.root.winfo_fpixels('1i') / 96.0)
        self.events = queue.Queue()
        self.own_pid = os.getpid()
        self.owner = is_owner()
        self.sfx = SoundPlayer()

        self.win = self._overlay()
        self.cv = tk.Canvas(self.win, bg=KEY, highlightthickness=0, bd=0)
        self.cv.pack()
        self.sprite = self.cv.create_image(0, 0, anchor='nw')
        self.hat_item = self.cv.create_image(0, 0, anchor='nw', state='hidden')
        self.bwin = self._overlay()
        self.bcv = tk.Canvas(self.bwin, bg=KEY, highlightthickness=0, bd=0)
        self.bcv.pack()
        self.bwin.withdraw()
        self.font_body = tkfont.Font(family='Segoe UI', size=-max(12, round(13 * self.k)))
        self.font_title = tkfont.Font(family='Segoe UI', size=-max(11, round(12 * self.k)), weight='bold')

        # physics / behaviour state
        self.G = 2600 * self.k
        self.mode, self.act, self.act_until = 'air', 'idle', 0.0
        self.air_kind = 'fall'
        self.surf, self.surf_rect = None, None
        self.vx = self.vy = 0.0
        self.facing, self.leaving = 1, False
        self.hops, self.pending_jump = 0, None
        self.lo = self.hi = 0
        self.wins, self.next_wins = [], 0.0
        self.next_occl = self.next_fg = self.next_top = 0.0
        self.fg_hwnd, self.fg_exe = None, ''
        self.last_comment = self.last_hop = 0.0
        self.hidden = False
        self.blink_until, self.next_blink = 0.0, time.time() + 2
        self.glance, self.next_glance = (0, 0), 0.0
        self.particles = []
        self.press_pos = None
        self.dragging = False
        self.drag_hist = []
        self.click_job = None
        self.pet_moves = []
        self.last_mx, self.last_mdir = None, 0
        self.nap_until = 0.0
        self.slept_at = None
        self.user_idle = 0.0
        self.active_since = time.time()
        self.last_break_nag = time.time()
        self.next_z = 0.0
        self.first_landing = True
        # bubble state
        self.bubble_on, self.bubble_until, self.bubble_prio = False, 0.0, 0
        self.bqueue = []
        self.bsize, self.btail_x, self.bgeom = (0, 0), None, None
        self.btyping, self.bfull, self.btyped, self.btext_item, self.btype_start = False, '', '', None, 0.0
        self.bborder = '#3A2620'
        self.next_royal = 0.0
        self.last_hook_alert = 0.0
        # project / Claude status
        self.claude_state, self.claude_last, self.claude_info = 'idle', 0.0, None
        self.last_tool_say = 0.0
        self.last_save_say, self.save_times, self.last_roll_say = 0.0, [], 0.0
        self.last_dirty_nag = 0.0
        self._menu_vars = []
        self.bkind = None
        self.top_row = 0
        # magic
        self.spell, self.spell_token, self.last_spell = None, 0, 0.0
        self.temp_hat, self.temp_hat_until, self.temp_cast_hat = None, 0.0, False
        self.frog_until = self.rainbow_until = 0.0
        self.vanished = False
        self.next_trail = 0.0
        self.last_pose = None
        # time-out, and what he's been up to (so he has something to reflect on)
        self.deeds = []
        self.reflections, self.next_reflect, self.reflect_final_said = [], 0.0, False
        self.jail_promise = ''
        self.good_until = 0.0
        self.jail_dialog = None
        self.jail_until = float(cfg.get('jail_until') or 0)
        self.jail_start = float(cfg.get('jail_start') or 0)
        self.jail_reason = cfg.get('jail_reason') or ''
        if self.jail_until > time.time():
            self.build_reflections(time.time())
            self.next_reflect = time.time() + 12
        else:
            self.jail_until = 0.0

        self.apply_size()
        work, mon = monitor_info(*cursor_pos()) or ((0, 0, 1920, 1040), (0, 0, 1920, 1080))
        self.work, self.mon = work, mon
        self.x, self.y = work[2] - 220 * self.k, work[1] + GH * self.s + 10
        self.win.geometry(f'{self.CW}x{self.CH}+{int(self.x - self.CW / 2)}+{int(self.y - self.CH)}')

        self.cv.bind('<ButtonPress-1>', self.on_press)
        self.cv.bind('<B1-Motion>', self.on_drag)
        self.cv.bind('<ButtonRelease-1>', self.on_release)
        self.cv.bind('<Double-Button-1>', self.on_double)
        self.cv.bind('<Button-3>', self.show_menu)
        self.cv.bind('<Motion>', self.on_hover)
        self.bcv.bind('<Button-1>', lambda e: self.next_bubble())

        self.claude = ClaudeWatcher(self.events)
        self.claude.enabled = cfg['follow_claude']
        self.claude.start()
        self.project = ProjectWatcher(self.events)
        self.project.set_folder(cfg['project'])
        self.project.start()
        self.server = start_server(int(cfg['port']), self.events)
        if cfg.get('autostart'):
            threading.Thread(target=set_autostart, args=(True,), daemon=True).start()  # keep path fresh

        self.root.after(900, self.greet)  # give the sounds a moment to get made
        self._last = time.perf_counter()
        self.root.after(self.TICK_MS, self.tick)

    # ---- setup -----------------------------------------------------------
    def greet(self):
        if self.jail_until:
            self.say("Nice try. Restarting me doesn't end a time-out.", title='Still in time-out', secs=5, prio=2,
                     kind='thought', sound='sad')
        elif self.current_hat() == 'crown':
            self.say('Your Majesty! Clawd reporting for duty. Right-click me for options.',
                     title='Hello!', secs=7, prio=2, kind='royal', sound='royal')
        else:
            self.say("Hi! I'm Clawd. Right-click me for options, double-click me for a status report.",
                     title='Hello!', secs=7, prio=2, sound='hello')

    def _overlay(self):
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.configure(bg=KEY)
        w.attributes('-topmost', True)
        w.attributes('-transparentcolor', KEY)
        return w

    def apply_size(self):
        base = SIZES.get(self.cfg.get('size'), 4)
        self.s = s = max(2, round(base * self.k))
        self.frames = {}
        self.cur_img = None
        self.CW, self.CH = (GW + 12) * s, (GH + 14) * s
        self.cv.config(width=self.CW, height=self.CH)
        self.sx0, self.sy0 = (self.CW - GW * s) // 2, self.CH - GH * s
        self.cv.coords(self.sprite, self.sx0, self.sy0)
        ps = max(2, round(s * 0.75))
        self.pimgs = {n: make_pixel_image(c, rows, ps) for n, (c, rows) in PARTICLES.items()}
        for p in self.particles:
            self.cv.delete(p[0])
        self.particles = []
        self.half = 7 * s
        self.edge_in = 4 * s
        self.walk_speed = 13 * s
        self.hop_v = math.sqrt(2 * self.G * 9 * s)
        self.geom = None
        self.hat_imgs, self.cur_hat_img = {}, None
        self.cv.itemconfig(self.hat_item, state='hidden')
        # wand, frog and halo (made before the cell so the bars stay in front)
        self.wand_imgs = [make_grid_image(rows, MAGIC_COLORS, s) for rows in WAND]
        self.frog_img = make_grid_image(FROG, MAGIC_COLORS, s)
        self.halo_img = make_grid_image(HALO, MAGIC_COLORS, s)
        self.cv.delete('wand', 'halo')
        self.wand_item = self.cv.create_image(0, 0, anchor='nw', state='hidden', tags='wand')
        self.halo_item = self.cv.create_image(0, 0, anchor='nw', image=self.halo_img, state='hidden', tags='halo')
        self.cur_wand, self.halo_on = None, False
        self.make_think()
        self.make_jail()
        try:
            self.win.geometry(f'{self.CW}x{self.CH}')
        except tk.TclError:
            pass

    def make_think(self):
        """Little thought bubble above his head: '...' while Claude works, '!' when Claude needs you."""
        c, s = self.cv, self.s
        c.delete('think')
        b = max(2, s // 3)
        dark, white = '#3A2620', '#FFFDF9'

        def blob(x0, y0, x1, y1):
            c.create_rectangle(x0 + b, y0, x1 - b, y1, fill=dark, width=0, tags='think')
            c.create_rectangle(x0, y0 + b, x1, y1 - b, fill=dark, width=0, tags='think')
            c.create_rectangle(x0 + b, y0 + b, x1 - b, y1 - b, fill=white, width=0, tags='think')

        blob(23 * s, 6 * s, 32 * s, 11 * s)
        blob(21.6 * s, 11.6 * s, 23 * s, 13 * s)
        blob(20.4 * s, 13.6 * s, 21.4 * s, 14.6 * s)
        self.think_dots = [c.create_rectangle((25 + 2 * i) * s, 8 * s, (26 + 2 * i) * s, 9 * s, fill='#D8CFC8',
                                              width=0, tags=('think', 'thinkdot')) for i in range(3)]
        c.create_rectangle(27 * s, 7 * s, 28 * s, 8.8 * s, fill='#E5484D', width=0, tags=('think', 'thinkbang'))
        c.create_rectangle(27 * s, 9.2 * s, 28 * s, 10 * s, fill='#E5484D', width=0, tags=('think', 'thinkbang'))
        c.itemconfig('think', state='hidden')
        self.think_state, self.think_phase = None, -1

    def make_jail(self):
        """The time-out cell: bars drawn in front of him, with a little sign showing the time left."""
        c, s = self.cv, self.s
        c.delete('jail')
        rects = jail_rects(s)
        for x0, y0, x1, y1, fill in rects:
            c.create_rectangle(self.sx0 + x0, self.sy0 + y0, self.sx0 + x1, self.sy0 + y1, fill=fill, width=0,
                               tags='jail')
        x0, y0, x1, y1, _ = rects[-1]
        self.jail_font = tkfont.Font(family='Segoe UI', size=-max(9, round(1.9 * s)), weight='bold')
        self.jail_text = c.create_text(self.sx0 + (x0 + x1) / 2, self.sy0 + (y0 + y1) / 2, text='',
                                       fill='#FFE7A0', font=self.jail_font, tags='jail')
        c.itemconfig('jail', state='hidden')
        self.jail_shown, self.jail_sec = False, None

    def keep_on_top(self):
        for w in (self.win, self.bwin):
            try:
                user32.SetWindowPos(int(w.wm_frame(), 16), -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            except (tk.TclError, ValueError, ctypes.ArgumentError):
                pass

    def run(self):
        self.root.mainloop()

    def quit(self):
        self.say('Bye bye!', secs=1, prio=9)
        self.root.after(700, self.root.destroy)

    # ---- main loop -------------------------------------------------------
    def tick(self):
        try:
            now = time.time()
            t = time.perf_counter()
            dt = clamp(t - self._last, 0.001, 0.05)
            self._last = t
            self.drain_events(now)
            self.tick_timers(now)
            if now >= self.next_wins:
                self.next_wins = now + 0.25
                self.wins = list_windows(self.own_pid)
            if now >= self.next_fg:
                self.next_fg = now + 0.5
                self.check_user(now)
                self.check_foreground(now)
            if now >= self.next_top:
                self.next_top = now + 3
                if not self.hidden:
                    self.keep_on_top()
            if not self.hidden:
                mi = monitor_info(self.x, self.y - 4)
                if mi:
                    self.work, self.mon = mi
                if self.mode == 'air':
                    self.tick_air(now, dt)
                elif self.mode == 'ground':
                    self.tick_ground(now, dt)
                self.render(now, dt)
        except Exception:
            log.exception('tick')
        self.root.after(self.TICK_MS, self.tick)

    # ---- physics ---------------------------------------------------------
    def launch(self, vx, vy, kind='hop'):
        self.mode, self.air_kind = 'air', kind
        self.surf, self.surf_rect = None, None
        self.vx, self.vy = vx, vy
        self.leaving = False

    def fall(self, line=None, vx=0.0):
        self.launch(vx, 0.0, 'fall')
        if line:
            self.say(line, secs=1.6, prio=0)

    def tick_air(self, now, dt):
        if self.air_kind == 'float':  # magic: drift gently
            self.vy = min(self.vy + self.G * 0.06 * dt, 110 * self.k)
        else:
            self.vy = min(self.vy + self.G * dt, 3000 * self.k)
        oy = self.y
        self.x += self.vx * dt
        self.y += self.vy * dt
        work, mon = self.work, self.mon
        if self.x < work[0] + self.half:
            self.x, self.vx = work[0] + self.half, abs(self.vx) * 0.5
        elif self.x > work[2] - self.half:
            self.x, self.vx = work[2] - self.half, -abs(self.vx) * 0.5
        if self.y < mon[1] + GH * self.s:
            self.y, self.vy = mon[1] + GH * self.s, max(self.vy, 0.0)
        if self.vy > 0:
            w = self.find_landing(self.x, oy - 1, self.y)
            if w:
                self.land(w.hwnd, w.t)
            elif self.y >= work[3]:
                self.land('floor', work[3])

    def find_landing(self, x, y0, y1):
        best = None
        for w in self.wins:
            if w.maxed or w.t < self.mon[1] + 20:
                continue
            if w.l + 4 <= x <= w.r - 4 and y0 <= w.t <= y1 and (best is None or w.t < best.t):
                if not self.occluded(x, w.t + 2, w.hwnd):
                    best = w
        return best

    def occluded(self, px, py, hwnd):
        for w in self.wins:
            if w.hwnd == hwnd:
                return False
            if w.l <= px < w.r and w.t <= py < w.b:
                return True
        return False

    def land(self, surf, y):
        impact = self.vy
        kind = self.air_kind
        self.mode, self.surf, self.y = 'ground', surf, y
        self.vx = self.vy = 0.0
        self.surf_rect = window_rect(surf) if surf != 'floor' else None
        self.next_occl = time.time() + 0.3
        if self.hops > 0:
            self.set_act('land', 0.07)
        elif kind == 'thrown' and impact > 2000 * self.k:
            self.set_act('dizzy', 2.4)
            self.say(random.choice(DIZZY_LINES), secs=2.2, prio=0, sound='dizzy')
        else:
            self.set_act('land', 0.18)
            if impact > 1400 * self.k:
                self.sound('thud')
        if self.first_landing:
            self.first_landing = False
            if not self.jail_until:  # no cheery hello from inside the cell
                self.set_act('wave', 1.6)
        if kind == 'float' and self.spell:  # Levitate / Teleport end when he touches down
            spell = self.spell
            self.end_spell()
            if spell == 'teleport':
                self.say(random.choice(TELEPORT_LINES), secs=2.2, prio=0, kind='magic', voice=False)

    def surface_rect(self, hwnd):
        try:
            if (not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd)
                    or user32.IsZoomed(hwnd) or is_cloaked(hwnd)):
                return None
        except ctypes.ArgumentError:
            return None
        return window_rect(hwnd)

    def follow_surface(self, now):
        if self.surf == 'floor':
            self.y = self.work[3]
            self.lo, self.hi = self.work[0] + self.half, self.work[2] - self.half
            self.x = clamp(self.x, self.lo, self.hi)
            return True
        rc = self.surface_rect(self.surf)
        if rc is None or rc[1] < self.mon[1] + 20:
            self.fall(random.choice(FALL_LINES) if random.random() < 0.6 else None)
            return False
        l, t, r, b = rc
        if self.surf_rect:
            ol, ot, orr, ob = self.surf_rect
            if r - l == orr - ol:
                self.x += l - ol  # ride along when the window moves
        self.surf_rect = rc
        self.y = t
        self.lo, self.hi = l + self.edge_in, r - self.edge_in
        if not self.leaving:
            self.x = clamp(self.x, min(self.lo, self.hi), max(self.lo, self.hi))
        if now >= self.next_occl:
            self.next_occl = now + 0.3
            if self.occluded(self.x, t + 2, self.surf):
                self.fall()
                return False
        return True

    def tick_ground(self, now, dt):
        if not self.follow_surface(now):
            return
        sleepy = self.user_idle > self.SLEEP_AFTER or now < self.nap_until
        if sleepy and self.act in ('idle', 'walk', 'sit', 'look', 'type', 'jail'):
            self.set_act('sleep', 1e9)
            self.slept_at = now
        elif self.act == 'sleep' and not sleepy:
            self.wake_up(now)
        if self.act == 'walk':
            self.do_walk(dt)
            if self.mode != 'ground':
                return
        if self.act == 'sleep' and now >= self.next_z:
            self.next_z = now + 1.4
            self.spawn('z')
        if now >= self.act_until:
            self.end_act(now)

    def do_walk(self, dt):
        nx = self.x + self.facing * self.walk_speed * dt
        if self.surf != 'floor' and self.surf_rect:
            l, t, r, b = self.surf_rect
            if self.leaving:
                self.x = nx
                if self.x < l - 2 or self.x > r + 2:
                    self.fall(vx=self.facing * self.walk_speed)
                return
            if self.occluded(nx, t + 2, self.surf):
                self.facing = -self.facing
                return
            if nx < self.lo or nx > self.hi:
                if random.random() < 0.35:
                    self.leaving = True
                    self.x = nx
                else:
                    self.facing = -self.facing
                return
        elif nx < self.lo or nx > self.hi:
            self.facing = -self.facing
            return
        self.x = nx

    def set_act(self, name, dur):
        self.act, self.act_until = name, time.time() + dur
        if name == 'walk':
            self.leaving = False
            mid = (self.lo + self.hi) / 2
            self.facing = random.choice((-1, 1)) if abs(self.x - mid) < (self.hi - self.lo) / 3 else (1 if self.x < mid else -1)

    def end_act(self, now):
        if self.act == 'crouch' and self.pending_jump:
            tx, ty = self.pending_jump
            self.pending_jump = None
            dx, dy = tx - self.x, ty - self.y
            T = clamp(0.5 + math.hypot(dx, dy) / (2600 * self.k), 0.55, 1.15)
            self.launch(dx / T, (dy - 0.5 * self.G * T * T) / T, 'jump')
            return
        if self.act == 'land' and self.hops > 0:
            self.hops -= 1
            self.launch(0, -self.hop_v, 'hop')
            return
        if (self.cfg.get('magic') and not self.jail_until and now >= self.good_until and not self.spell
                and now >= self.frog_until and self.claude_state != 'waiting' and now - self.last_spell > 60
                and random.random() < (0.06 if self.current_hat() == 'wizard' else 0.012)):
            if self.cast():
                return
        self.set_act(*self.pick_act(now))

    def pick_act(self, now):
        if self.jail_until:
            return 'jail', 1e9
        working = self.claude_state == 'working' and now - self.claude_last < 40
        r = random.random()
        if working and r < 0.5:
            return 'type', random.uniform(3, 7)
        if r < 0.42:
            return 'walk', random.uniform(2, 7)
        if r < 0.72:
            return 'idle', random.uniform(1.5, 4)
        if r < 0.88:
            return 'sit', random.uniform(4, 10)
        return 'look', random.uniform(1.5, 3)

    def wake_up(self, now):
        self.nap_until = 0.0
        slept = now - (self.slept_at or now)
        self.slept_at = None
        self.set_act('wave', 1.4)
        if slept > 60:
            self.say(random.choice(WAKE_LINES), secs=3, prio=1, sound='yawn')

    def celebrate(self, hops=2):
        if self.mode == 'ground' and self.act != 'sleep' and not self.jail_until and not self.spell:
            self.hops = hops - 1
            self.launch(0, -self.hop_v, 'hop')
        self.spawn('spark', 3)

    def alert(self):
        self.spawn('bang')
        if self.mode == 'ground':
            if self.act == 'sleep':
                self.wake_up(time.time())
            self.set_act('wave', 2.2)

    def jump_to(self, tx, ty):
        self.pending_jump = (tx, ty)
        self.set_act('crouch', 0.22)

    # ---- user, apps, windows ---------------------------------------------
    def check_user(self, now):
        idle = idle_seconds()
        if self.user_idle > self.SLEEP_AFTER and idle < 2:
            self.active_since = now  # just came back from a break
        self.user_idle = idle
        if idle < self.SLEEP_AFTER and now - self.active_since > 90 * 60 and now - self.last_break_nag > 60 * 60:
            self.last_break_nag = now
            self.say(f"You've been at it for {fmt_span(now - self.active_since)}. Stretch break? ☕",
                     title='Break time', secs=8, prio=2, sound='chime')
            self.alert()

    def check_foreground(self, now):
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return
        cls = class_name(hwnd)
        pid = window_pid(hwnd)
        # fullscreen apps (games, videos): get out of the way. Maximized windows don't count
        # (with an auto-hiding taskbar they cover the whole monitor too).
        if (self.cfg['hide_fullscreen'] and pid != self.own_pid and cls not in SHELL_CLASSES
                and not user32.IsZoomed(hwnd)):
            rc = window_rect(hwnd)
            mi = monitor_info((rc[0] + rc[2]) / 2, (rc[1] + rc[3]) / 2) if rc else None
            full = bool(rc and mi and rc[0] <= mi[1][0] and rc[1] <= mi[1][1]
                        and rc[2] >= mi[1][2] and rc[3] >= mi[1][3])
            self.set_hidden(full)
        elif not self.cfg['hide_fullscreen'] or user32.IsZoomed(hwnd):
            self.set_hidden(False)
        if hwnd == self.fg_hwnd:
            return
        self.fg_hwnd = hwnd
        if pid == self.own_pid or cls in SHELL_CLASSES or self.hidden:
            return
        exe = process_name(pid)
        if exe in SHELL_EXES:
            return
        behaving = bool(self.jail_until) or now < self.good_until
        if exe != self.fg_exe:
            self.fg_exe = exe
            if (self.cfg['comments'] and not behaving and exe in APP_LINES and now - self.last_comment > 90
                    and random.random() < 0.4):
                self.last_comment = now
                self.deed('comment', exe)
                self.say(random.choice(APP_LINES[exe]), secs=3.5, prio=0)
                if exe == 'spotify.exe':
                    self.spawn('note', 2)
        if (self.cfg['hop'] and not behaving and not self.spell and self.mode == 'ground'
                and self.act not in ('sleep', 'crouch', 'dizzy') and now >= self.frog_until
                and now - self.last_hop > 20 and random.random() < 0.4 and self.surf != hwnd):
            self.wins = list_windows(self.own_pid)
            target = next((w for w in self.wins if w.hwnd == hwnd), None)
            if target and not target.maxed and target.t > self.mon[1] + 40 and target.r - target.l > 200:
                lo, hi = target.l + self.edge_in * 2, target.r - self.edge_in * 2
                tx = clamp(self.x + random.uniform(-120, 120) * self.k, lo, hi)
                if not self.occluded(tx, target.t + 2, hwnd):
                    self.last_hop = now
                    self.deed('hop', exe)
                    self.jump_to(tx, target.t)

    def set_hidden(self, hidden):
        if hidden == self.hidden:
            return
        self.hidden = hidden
        if hidden:
            self.win.withdraw()
            self.bwin.withdraw()
        else:
            self.win.deiconify()
            if self.bubble_on:
                self.bwin.deiconify()
            self.geom = self.bgeom = None
            self.keep_on_top()

    # ---- mouse -----------------------------------------------------------
    def on_press(self, e):
        self.press_pos = (e.x_root, e.y_root)
        self.dragging = False
        self.grab = (e.x_root - self.x, e.y_root - self.y)
        self.drag_hist = [(time.time(), e.x_root, e.y_root)]

    def on_drag(self, e):
        if self.press_pos is None:
            return
        if not self.dragging:
            if abs(e.x_root - self.press_pos[0]) + abs(e.y_root - self.press_pos[1]) < 6 * self.k:
                return
            self.dragging = True
            self.cancel_spell()
            self.mode, self.surf, self.surf_rect = 'drag', None, None
            self.pending_jump, self.hops, self.nap_until = None, 0, 0.0
            self.sound('whee')
            if random.random() < 0.3:
                self.say(random.choice(PICKUP_LINES), secs=1.6, prio=0, voice=False)
        now = time.time()
        self.x, self.y = e.x_root - self.grab[0], e.y_root - self.grab[1]
        self.drag_hist.append((now, e.x_root, e.y_root))
        while len(self.drag_hist) > 2 and now - self.drag_hist[0][0] > 0.1:
            self.drag_hist.pop(0)

    def on_release(self, e):
        if self.press_pos is None:
            return
        self.press_pos = None
        if self.dragging:
            self.dragging = False
            (t0, x0, y0), (t1, x1, y1) = self.drag_hist[0], self.drag_hist[-1]
            dt = max(0.016, t1 - t0)
            lim = 2600 * self.k
            vx, vy = clamp((x1 - x0) / dt, -lim, lim), clamp((y1 - y0) / dt, -lim, lim)
            if time.time() - t1 > 0.08:
                vx = vy = 0.0  # held still before letting go
            thrown = math.hypot(vx, vy) > 700 * self.k
            if thrown:
                self.deed('thrown')
            self.launch(vx, vy, 'thrown' if thrown else 'fall')
            return
        self.click_job = self.root.after(260, self.on_click)

    def on_click(self):
        self.click_job = None
        if self.mode != 'ground':
            return
        now = time.time()
        if self.act == 'sleep':
            self.wake_up(now)
            self.say('Huh? Oh, hi!', secs=2, prio=1)
            return
        if self.jail_until:
            self.rattle()
            self.sound('boop')
            lines = JAIL_CLICK_LINES + (["Can I have my hat back?"] if self.current_hat() != 'none' else [])
            self.say(random.choice(lines), secs=2.2, prio=0, voice=False)
            return
        if self.spell:
            return  # busy doing magic
        if now < self.frog_until:
            self.sound('ribbit')
            self.say('Ribbit?', secs=1.6, prio=0, voice=False)
            self.launch(0, -self.hop_v * 0.85, 'hop')
            return
        self.sound('boop')
        if now < self.good_until:
            self.say(random.choice(GOOD_CLICK_LINES), secs=2.2, prio=0, kind='done', voice=False)
        elif self.current_hat() == 'crown' and random.random() < 0.3:
            self.say('Yes, Your Majesty?', secs=2.2, prio=0, kind='royal', voice=False)
        elif random.random() < 0.45:
            self.say(random.choice(CLICK_LINES), secs=2.2, prio=0, voice=False)
        self.launch(0, -self.hop_v * 0.85, 'hop')

    def on_double(self, e):
        if self.click_job:
            self.root.after_cancel(self.click_job)
            self.click_job = None
        self.press_pos = None
        self.status_report()

    def on_hover(self, e):
        """Wiggle the mouse back and forth over him to pet him."""
        now = time.time()
        if self.last_mx is not None:
            d = e.x - self.last_mx
            if abs(d) >= 2:
                dirn = 1 if d > 0 else -1
                if dirn != self.last_mdir:
                    self.pet_moves.append(now)
                self.last_mdir = dirn
        self.last_mx = e.x
        self.pet_moves = [t for t in self.pet_moves if now - t < 1.5]
        if (len(self.pet_moves) >= 5 and self.mode == 'ground' and self.act not in ('pet', 'crouch')
                and not self.spell):
            self.pet_moves = []
            if self.act == 'sleep':
                self.wake_up(now)
            self.set_act('pet', 1.8)
            self.spawn('heart', 3)
            self.sound('purr')
            if random.random() < 0.4:
                self.say(random.choice(PET_LINES), secs=1.8, prio=0, voice=False)

    # ---- right-click menu --------------------------------------------------
    def show_menu(self, e):
        style = dict(tearoff=0, font=('Segoe UI', 10), bg='#FFFDF9', fg='#2B1D17', activebackground='#D97757',
                     activeforeground='#FFFFFF', bd=1, relief='flat', activeborderwidth=0)
        m = tk.Menu(self.root, **style)
        self._menu_vars = []
        state = {'working': 'Claude is working', 'waiting': 'Claude needs you!', 'done': 'Claude finished'}.get(
            self.claude_state, 'All quiet')
        m.add_command(label=f'♥  Clawd  ·  {state}', state='disabled', font=('Segoe UI', 10, 'bold'))
        m.add_separator()
        m.add_command(label="📋  What's up?", command=self.status_report, accelerator='double-click')
        m.add_command(label='👋  Say hi', command=lambda: (self.say(random.choice(CLICK_LINES), secs=2.5),
                                                          self.set_act('wave', 1.6) if self.mode == 'ground' else None))
        m.add_separator()
        proj = self.cfg.get('project')
        proj_menu = tk.Menu(m, **style)
        if proj:
            proj_menu.add_command(label='Change folder...', command=self.pick_project)
            proj_menu.add_command(label='Stop watching', command=lambda: self.set_project(None))
            m.add_cascade(label=f'📁  Project: {os.path.basename(proj.rstrip(chr(92) + "/"))}', menu=proj_menu)
        else:
            m.add_command(label='📁  Watch a project folder...', command=self.pick_project)
        set_menu = tk.Menu(m, **style)
        for group in ((('follow_claude', 'Follow Claude Code sessions'),),
                      (('hop', 'Hop onto windows'), ('comments', 'Comment on apps'),
                       ('hide_fullscreen', 'Hide during fullscreen')),
                      (('sounds', 'Sounds'), ('blips', 'Talking blips')),
                      (('autostart', 'Start with Windows'),)):
            if set_menu.index('end') is not None:
                set_menu.add_separator()
            for key, label in group:
                var = tk.BooleanVar(value=bool(self.cfg.get(key)))
                self._menu_vars.append(var)
                set_menu.add_checkbutton(label=label, variable=var,
                                         command=lambda k=key, v=var: self.set_option(k, v.get()))
        m.add_cascade(label='⚙  Settings', menu=set_menu)
        hat_menu = tk.Menu(m, **style)
        hat_var = tk.StringVar(value=self.current_hat())
        self._menu_vars.append(hat_var)
        hat_menu.add_radiobutton(label='No hat', variable=hat_var, value='none', command=lambda: self.set_hat('none'))
        for key in HAT_ORDER:
            hat_menu.add_radiobutton(label=HATS[key][0], variable=hat_var, value=key,
                                     command=lambda k=key: self.set_hat(k))
        hat_menu.add_separator()
        if self.owner:
            hat_menu.add_radiobutton(label=HATS['crown'][0], variable=hat_var, value='crown',
                                     command=lambda: self.set_hat('crown'))
        else:
            hat_menu.add_command(label='Crown ♛  (owner only)', state='disabled')
        m.add_cascade(label='🎩  Hats', menu=hat_menu)
        magic_menu = tk.Menu(m, **style)
        magic_menu.add_command(label='Surprise me!', command=lambda: self.cast(asked=True))
        magic_menu.add_separator()
        for key, label in SPELLS.items():
            magic_menu.add_command(label=label, command=lambda k=key: self.cast(k, asked=True))
        magic_menu.add_separator()
        magic_var = tk.BooleanVar(value=bool(self.cfg.get('magic')))
        self._menu_vars.append(magic_var)
        magic_menu.add_checkbutton(label='Do magic on his own', variable=magic_var,
                                   command=lambda: self.set_option('magic', magic_var.get()))
        if self.jail_until:
            m.add_cascade(label='✨  Magic  (not in time-out)', menu=magic_menu, state='disabled')
        else:
            m.add_cascade(label='✨  Magic', menu=magic_menu)
        size_menu = tk.Menu(m, **style)
        size_var = tk.StringVar(value=self.cfg.get('size', 'medium'))
        self._menu_vars.append(size_var)
        for name in SIZES:
            size_menu.add_radiobutton(label=name.title(), variable=size_var, value=name,
                                      command=lambda n=name: self.set_option('size', n))
        m.add_cascade(label='📏  Size', menu=size_menu)
        m.add_separator()
        if self.act == 'sleep':
            m.add_command(label='☀  Wake up', command=lambda: self.wake_up(time.time()))
        else:
            m.add_command(label='💤  Nap time (10 min)', command=self.nap)
        if self.jail_until:
            m.add_command(label=f'🔓  Let him out  ({fmt_clock(self.jail_until - time.time())} left)',
                          command=lambda: self.release(early=True))
            m.add_command(label='⏱  Add 5 minutes', command=self.extend_jail)
        else:
            m.add_command(label='🔒  Time out...', command=self.open_timeout_dialog)
        m.add_command(label='✖  Quit', command=self.quit)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def set_option(self, key, value):
        self.cfg[key] = value
        save_config(self.cfg)
        if key == 'size':
            self.apply_size()
        elif key == 'follow_claude':
            self.claude.enabled = value
        elif key == 'autostart':
            def work():
                ok = set_autostart(value)
                msg = (("I'll start when Windows does." if value else "Okay, I won't start with Windows.")
                       if ok else "Hmm, I couldn't change the startup setting.")
                self.events.put(('say', msg, None))
            threading.Thread(target=work, daemon=True).start()

    def nap(self):
        self.nap_until = time.time() + 600
        self.say('Zzz... wake me if you need me.', secs=2.5, prio=1, sound='yawn')

    def current_hat(self):
        h = self.cfg.get('hat')
        if h is None:
            h = 'crown' if self.owner else 'none'
        if h == 'crown' and not self.owner:
            return 'none'  # the crown is not for everyone
        return h if h in HATS else 'none'

    def set_hat(self, name):
        self.cfg['hat'] = name
        save_config(self.cfg)
        if name == 'crown':
            self.say('A crown fit for royalty.', secs=3, prio=1, kind='royal', sound='royal')
            self.spawn('spark', 3)
        elif name != 'none':
            self.say(random.choice(['How do I look?', 'Looking sharp!', 'Ooh, fancy.']), secs=2.5, prio=1)
        self.next_royal = time.time() + 3

    def pick_project(self):
        folder = filedialog.askdirectory(title='Which project should Clawd watch?',
                                         initialdir=self.cfg.get('project') or str(pathlib.Path.home()))
        if folder:
            self.set_project(os.path.normpath(folder))

    def set_project(self, folder):
        self.cfg['project'] = folder
        save_config(self.cfg)
        self.project.set_folder(folder)
        if folder:
            self.say(f"Got it! I'll keep an eye on {os.path.basename(folder)}.", title='Project', secs=4, prio=2)
            self.celebrate(1)
        else:
            self.say('Okay, not watching a project anymore.', secs=3, prio=1)

    # ---- timers (spells wearing off, time-out, best behaviour) ---------------
    def tick_timers(self, now):
        if self.jail_until:
            if now >= self.jail_until:
                self.release()
            elif (now >= self.next_reflect and self.act == 'jail' and self.mode == 'ground'
                  and not (self.bubble_on and self.bubble_prio >= 2)):
                self.reflect(now)
        if self.good_until and now >= self.good_until:
            self.good_until = 0.0
            self.say('Best behavior: complete. Back to my usual self!', secs=4, prio=1)
        if self.frog_until and now >= self.frog_until:
            self.frog_until = 0.0
            self.poof()
            self.say(random.choice(UNFROG_LINES), secs=3, prio=1, sound='poof')
        if self.temp_hat and not self.temp_cast_hat and now >= self.temp_hat_until:
            self.temp_hat = None
            self.poof(at_head=True)

    def deed(self, kind, detail=''):
        """Remember something he did, so a time-out gives him something to reflect on."""
        if self.jail_until:
            return
        now = time.time()
        self.deeds.append((now, kind, detail))
        if len(self.deeds) > 400:
            self.deeds = [d for d in self.deeds if now - d[0] < 1800][-300:]

    def later(self, secs, fn):
        """Run fn after a moment, unless the spell it belongs to was interrupted in the meantime."""
        token = self.spell_token

        def run():
            if token == self.spell_token:
                try:
                    fn()
                except Exception:
                    log.exception('spell step')
        self.root.after(int(secs * 1000), run)

    # ---- magic -----------------------------------------------------------------
    def cast(self, name=None, asked=False):
        """Cast a spell (a random one if no name). Returns False if he can't right now."""
        now = time.time()
        why = None
        if self.jail_until:
            why = 'No magic in time-out.'
        elif now < self.frog_until:
            why = "I can't do magic as a frog. Ribbit."
        elif self.spell:
            why = 'One spell at a time!'
        elif self.mode != 'ground' or self.hidden:
            why = 'Let me land first!'
        if why:
            if asked:
                self.say(why, secs=2, prio=1, voice=False)
            return False
        if self.act == 'sleep':
            self.wake_up(now)
        if name not in SPELLS:
            names = list(SPELL_WEIGHTS)
            name = random.choices(names, weights=[SPELL_WEIGHTS[n] for n in names])[0]
        self.spell_token += 1
        self.spell, self.last_spell = name, now
        self.deed('spell', name)
        if self.temp_hat == 'wizard' or (not self.temp_hat and self.shown_hat(now) not in ('wizard', 'crown')):
            self.temp_hat, self.temp_cast_hat = 'wizard', True  # every wizard needs the hat
        self.pending_jump, self.hops = None, 0
        self.set_act('cast', 30)  # the spell itself decides when this ends
        self.say(random.choice(INCANTATIONS), title='Clawd the Wizard', secs=2, prio=1, kind='magic',
                 sound='charge')
        self.later(1.0, getattr(self, 'spell_' + name))
        return True

    def end_spell(self):
        self.spell = None
        if self.temp_cast_hat:  # keep the wizard hat on a moment, then poof it away
            self.temp_cast_hat, self.temp_hat_until = False, time.time() + 3
        if self.mode == 'ground' and self.act in ('cast', 'cast_up'):
            self.set_act('idle', 1.2)

    def finish_spell(self, lines=None):
        self.end_spell()
        if lines:
            self.say(random.choice(lines), secs=2, prio=0, kind='magic', voice=False)

    def cancel_spell(self):
        self.spell_token += 1  # stops any steps still waiting to happen
        if self.vanished:
            self.vanish(False)
        if self.mode == 'spell':
            self.launch(0, 0, 'fall')
        if self.spell:
            self.end_spell()

    def wand_tip(self):
        body = (self.last_pose or {}).get('body', 'normal')
        _, by0, bx1, _ = BODY_RECTS[body]
        return self.sx0 + (bx1 + 6.5) * self.s, self.sy0 + (by0 + 3 - 7.5) * self.s

    def poof(self, at_head=False):
        y = self.sy0 + (2 if at_head else 6) * self.s
        self.burst(('puff',), 7, self.CW / 2, y, speed=(50, 110), life=(0.25, 0.4))

    def vanish(self, on):
        self.vanished = on
        self.cv.itemconfig(self.sprite, state='hidden' if on else 'normal')

    def spell_starfall(self):
        self.set_act('cast_up', 30)
        x, y = self.wand_tip()
        self.burst(MAGIC_STARS, 6, x, y, speed=(20, 60), life=(0.6, 1.0), g=60)
        self.sound('magic')
        now, k = time.time(), self.k
        for _ in range(16):  # stars raining down all around him (starting above the top, so they fall in)
            img = self.pimgs[random.choice(MAGIC_STARS)]
            sx = random.uniform(self.s, self.CW - self.s)
            sy = random.uniform(-70, 2) * k
            item = self.cv.create_image(sx, sy, image=img, anchor='center')
            self.particles.append([item, sx, sy, random.uniform(-8, 8) * k, random.uniform(10, 40) * k,
                                   now + random.uniform(1.6, 2.0), 140 * k])
        self.later(1.6, lambda: self.finish_spell(TADA_LINES if random.random() < 0.5 else None))

    def spell_teleport(self):
        self.poof()
        self.sound('poof')
        self.vanish(True)
        self.mode = 'spell'  # frozen while he's gone
        self.later(0.5, self._teleport_arrive)

    def _teleport_arrive(self):
        work = self.work
        lo, hi = work[0] + self.half + 30 * self.k, work[2] - self.half - 30 * self.k
        x = random.uniform(lo, hi)
        for _ in range(6):
            if abs(x - self.x) > (hi - lo) * 0.25:
                break
            x = random.uniform(lo, hi)
        self.x = x
        self.y = work[1] + (work[3] - work[1]) * random.uniform(0.12, 0.4)
        self.vanish(False)
        self.launch(0, 0, 'float')  # drifts down onto whatever is below; the spell ends when he lands
        self.render(time.time(), 0.001)
        self.poof()
        self.sound('poof')

    def spell_levitate(self):
        self.sound('magic')
        self.burst(MAGIC_STARS, 8, self.CW / 2, self.sy0 + 11 * self.s, speed=(30, 80), life=(0.6, 1.0), g=40)
        self.launch(0, -260 * self.k, 'float')  # the spell ends when he lands

    def spell_rainbow(self):
        self.set_act('cast_up', 30)
        self.rainbow_until = time.time() + 6
        x, y = self.wand_tip()
        self.burst(MAGIC_STARS, 12, x, y, speed=(50, 120), life=(0.7, 1.2), g=60)
        self.sound('magic')
        self.later(1.3, lambda: self.finish_spell(RAINBOW_LINES))

    def spell_hattrick(self):
        self.set_act('cast_up', 30)
        now = time.time()
        skip = {self.shown_hat(now), self.current_hat(), 'wizard'}
        self.temp_hat = random.choice([h for h in HAT_ORDER if h not in skip])
        self.temp_cast_hat, self.temp_hat_until = False, now + 15
        self.poof(at_head=True)
        self.sound('poof')
        self.later(1.0, lambda: self.finish_spell(HAT_TRICK_LINES))

    def spell_frog(self):
        self.poof()
        self.sound('poof')
        self.frog_until = time.time() + 7
        self.deed('frog')
        self.temp_hat, self.temp_cast_hat = None, False
        self.end_spell()
        self.set_act('idle', 1.5)
        self.say(random.choice(FROG_LINES), secs=2.5, prio=1, sound='ribbit', voice=False)
        self.later(2.0, lambda: self.launch(0, -self.hop_v, 'hop') if self.mode == 'ground' else None)

    # ---- time-out ----------------------------------------------------------------
    def open_timeout_dialog(self):
        if self.jail_dialog is not None:
            try:
                self.jail_dialog.lift()
                self.jail_dialog.focus_force()
                return
            except tk.TclError:
                self.jail_dialog = None
        d = self.jail_dialog = tk.Toplevel(self.root)
        d.title('Time out for Clawd')
        d.resizable(False, False)
        d.attributes('-topmost', True)
        d.configure(bg='#FFFDF9')
        pad = round(12 * self.k)
        f = tk.Frame(d, padx=pad, pady=pad, bg='#FFFDF9')
        f.pack()
        tk.Label(f, text='What did Clawd do?', font=self.font_title, bg='#FFFDF9', fg='#C15F3C').pack(anchor='w')
        tk.Label(f, text="Optional. He'll think about it while he sits in time-out.", font=self.font_body,
                 bg='#FFFDF9', fg='#6B5E57').pack(anchor='w', pady=(0, pad // 2))
        reason = tk.StringVar()
        entry = tk.Entry(f, textvariable=reason, width=42, font=self.font_body)
        entry.pack(fill='x', ipady=round(2 * self.k))
        row = tk.Frame(f, bg='#FFFDF9')
        row.pack(fill='x', pady=(pad, 0))

        def close():
            self.jail_dialog = None
            d.destroy()

        def go(minutes):
            text = reason.get()
            close()
            self.send_to_jail(minutes, text)

        for minutes in (1, 5, 15):
            tk.Button(row, text=f'{minutes} min', width=7, default='active' if minutes == 5 else 'normal',
                      command=lambda m=minutes: go(m)).pack(side='left', padx=(0, pad // 2))
        tk.Button(row, text='Cancel', width=7, command=close).pack(side='right')
        d.bind('<Return>', lambda ev: go(5))
        d.bind('<Escape>', lambda ev: close())
        d.protocol('WM_DELETE_WINDOW', close)
        d.update_idletasks()
        w, h = d.winfo_reqwidth(), d.winfo_reqheight()
        x = int(clamp(self.x - w / 2, self.mon[0] + 8, self.mon[2] - w - 8))
        y = int(clamp(self.y - GH * self.s - h - 40 * self.k, self.mon[1] + 8, self.mon[3] - h - 8))
        d.geometry(f'+{x}+{y}')
        d.focus_force()
        entry.focus_set()

    def send_to_jail(self, minutes, reason=''):
        now = time.time()
        self.cancel_spell()
        self.frog_until = self.rainbow_until = self.good_until = 0.0
        self.temp_hat, self.temp_cast_hat = None, False
        self.pending_jump, self.hops = None, 0
        self.jail_start, self.jail_until = now, now + minutes * 60
        self.jail_reason = clean_text(reason, 80).strip(' ."\'')
        self.cfg.update(jail_until=self.jail_until, jail_start=self.jail_start, jail_reason=self.jail_reason)
        save_config(self.cfg)
        self.build_reflections(now)
        self.next_reflect = now + min(12.0, minutes * 60 * 0.2)
        if self.mode == 'ground':
            self.set_act('jail', 1e9)
        self.spawn('drop')
        if self.jail_reason:
            line = f'Okay... I\'ll think about "{self.jail_reason}".'
        else:
            line = "Okay... I'll think about what I did."
        hat = self.current_hat()
        if hat == 'crown':
            line += ' Even royalty does time.'
        elif hat != 'none':
            line += ' (They took my hat.)'
        self.say(line, title=f'Time out · {minutes} min', secs=4, prio=3, kind='thought', sound='clank')
        self.root.after(700, lambda: self.sound('sad') if self.jail_until else None)

    def build_reflections(self, now):
        """Work out what to think about in time-out: what he was told he did, or what he remembers doing."""
        recent = [d for d in self.deeds if now - d[0] < 20 * 60]
        count = Counter(d[1] for d in recent)

        def top_app(kind):
            apps = Counter(d[2] for d in recent if d[1] == kind and d[2])
            return app_name(apps.most_common(1)[0][0]) if apps else 'that'

        mins = max(1, round((now - min((d[0] for d in recent), default=now)) / 60))
        specific, promise = [], None
        if self.jail_reason:
            q = f'"{self.jail_reason}"'
            specific = [f"{q}... yeah. That wasn't my finest moment.",
                        f"Would a good buddy do {q}? ...No. No, they would not.",
                        f"I keep thinking about {q}. I can do better than that."]
            promise = f'I thought a lot about {q}. I\'ll do better.'
        else:
            def note(kind, text):
                nonlocal promise
                specific.append(text)
                if promise is None and kind in PROMISES:
                    promise = PROMISES[kind]

            n = count['hop']
            if n:
                note('hop', f"I jumped on your {top_app('hop')} window{'' if n == 1 else f' {n} times'}. "
                            "Maybe I was in the way.")
            n = count['talk']
            if n >= 4:
                note('talk', f"I said {n} things in {mins} minute{'s' if mins != 1 else ''}. "
                             "That's... a lot of things.")
            if count['comment']:
                note('comment', f"Maybe you didn't need my opinion on {top_app('comment')}.")
            n = count['sound']
            if n >= 6:
                note('sound', f'{n} beeps. I hear them now. ...Beep. Sorry.')
            n = count['spell']
            if n:
                note('spell', f"I cast {n} spell{'s' if n != 1 else ''}. Magic is a big responsibility.")
            if count['frog']:
                note('frog', 'The frog thing. I know. I KNOW.')
            if count['thrown'] >= 2:
                specific.append(f"Although... you did throw me {count['thrown']} times. Just saying.")
            if not specific:
                specific.append("I'm not even sure what I did. That's probably part of the problem.")
        self.reflections = specific[:4] + random.sample(REFLECT_GENERIC, len(REFLECT_GENERIC))
        self.jail_promise = promise or PROMISE_DEFAULT
        self.reflect_final_said = False

    def reflect(self, now):
        left = self.jail_until - now
        gap = clamp((self.jail_until - (self.jail_start or now)) / 5, 12, 45)
        if left < gap * 1.5:  # near the end: make up his mind
            if self.reflect_final_said:
                self.next_reflect = self.jail_until + 1
                return
            text, self.reflect_final_said = REFLECT_FINAL, True
        else:
            if not self.reflections:
                self.reflections = random.sample(REFLECT_GENERIC, len(REFLECT_GENERIC))
            text = self.reflections.pop(0)
        self.say(text, title='Reflecting...', secs=6, prio=2, kind='thought', voice=False)
        self.next_reflect = now + gap

    def extend_jail(self):
        if not self.jail_until:
            return
        self.jail_until += 300
        self.cfg['jail_until'] = self.jail_until
        save_config(self.cfg)
        self.say(random.choice(['Fair enough...', 'Five more minutes. Okay.', '(sigh) ...okay.']), secs=2.5,
                 prio=2, kind='thought', sound='sad')

    def release(self, early=False):
        if not self.jail_until:
            return
        now = time.time()
        served = now - (self.jail_start or now)
        self.jail_until = 0.0
        self.cfg.update(jail_until=None, jail_start=None, jail_reason='')
        save_config(self.cfg)
        self.reflections = []
        self.jail_reason = ''
        # coming out a better buddy: a halo, and on best behaviour for a while
        self.good_until = now + clamp(3 * served, 600, 3600)
        head = 'Already? Thank you!' if early else "I'm free!"
        self.say(f'{head} {self.jail_promise or PROMISE_DEFAULT}', title='Out of time-out', secs=6, prio=3,
                 kind='done', sound='free')
        self.spawn('spark', 3)
        self.spawn('heart')
        if self.mode == 'ground':
            self.launch(0, -self.hop_v, 'hop')  # hop out of the cell
        self.root.after(2600, lambda: self.sound('halo') if self.good_until else None)

    def rattle(self):
        for i, dx in enumerate((2, -4, 4, -4, 2)):
            self.root.after(45 * i, lambda d=dx: self.cv.move('jail', d * self.k, 0))

    # ---- events from watchers / the local API ------------------------------
    def drain_events(self, now):
        for _ in range(50):
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                return
            try:
                self.handle_event(ev, now)
            except Exception:
                log.exception('event %r', ev[:1])

    def handle_event(self, ev, now):
        kind = ev[0]
        if kind == 'claude':
            if self.cfg['follow_claude']:
                self.on_claude(ev[1], now)
        elif kind == 'say':
            self.say(ev[1], title=ev[2], prio=2)
            self.alert()
        elif kind == 'hook':
            self.on_hook(ev[1])
        elif kind == 'saves':
            self.on_saves(ev[1], ev[2], now)
        elif kind == 'commit':
            self.say(f'New commit: "{clean_text(ev[1], 90)}"', title=f'{ev[2]}', secs=5, prio=2,
                     kind='done', sound='coin')
            self.celebrate()
        elif kind == 'dirty':
            n = ev[1]
            if n >= 15 and now - self.last_dirty_nag > 45 * 60 and self.claude_state != 'working':
                self.last_dirty_nag = now
                self.say(f'{n} uncommitted changes in {ev[2]}... maybe time to commit?', title='Heads up',
                         secs=5, prio=1)

    def on_claude(self, ev, now):
        k, proj = ev['kind'], ev['project']
        self.claude_last = now
        if k == 'prompt':
            self.claude_state = 'working'
            self.claude_info = dict(project=proj, activity='thinking', at=now)
            self.say(first_sentence(ev.get('detail', ''), 110), title=f'New task · {proj}', secs=4, prio=2,
                     kind='task', sound='task')
            self.celebrate(1)
        elif k == 'tool':
            self.claude_state = 'working'
            self.claude_info = dict(project=proj, activity=ev['detail'], at=now)
            if now - self.last_tool_say > 9 and not (self.bubble_on and self.bubble_prio >= 2):
                self.last_tool_say = now
                self.say(ev['detail'], title=f'Claude · {proj}', secs=3.2, prio=1, voice=False)
        elif k in ('ask', 'plan', 'waiting'):
            self.claude_state = 'waiting'
            self.claude_info = dict(project=proj, activity='waiting for you', at=now)
            if k == 'waiting' and now - self.last_hook_alert < 90:
                return  # the Claude Code hook already told us about this one
            msg = {'ask': 'Claude has a question for you!',
                   'plan': 'Claude has a plan ready for you to look at.',
                   'waiting': f"Claude's been on {ev.get('tool', 'a tool')} for a bit... might need your OK?"}[k]
            self.say(msg, title=f'Claude needs you · {proj}', secs=8, prio=3, kind='alert', sound='alert')
            self.alert()
        elif k == 'done':
            self.claude_state = 'done'
            self.claude_info = dict(project=proj, activity='finished', at=now)
            snippet = first_sentence(ev.get('detail') or '', 140) or random.choice(DONE_LINES)
            self.say(snippet, title=f'✓ Claude finished · {proj}', secs=7, prio=3, kind='done', sound='finish')
            self.celebrate()

    def on_hook(self, data):
        name = data.get('hook_event_name') or data.get('event') or ''
        proj = os.path.basename(str(data.get('cwd') or '').rstrip('/\\')) or 'Claude Code'
        now = time.time()
        if name == 'Notification':
            self.last_hook_alert = self.claude_last = now
            self.claude_state = 'waiting'
            self.claude_info = dict(project=proj, activity='waiting for you', at=now)
            self.say(data.get('message') or 'Claude needs you!', title=f'Claude needs you · {proj}', secs=8,
                     prio=3, kind='alert', sound='alert')
            self.alert()
        elif name == 'Stop' and not self.cfg['follow_claude']:
            self.claude_state = 'done'
            self.say(random.choice(DONE_LINES), title=f'✓ Claude finished · {proj}', secs=5, prio=3,
                     kind='done', sound='finish')
            self.celebrate()
        elif data.get('message'):
            self.say(data['message'], title=proj, prio=2)

    def on_saves(self, count, fname, now):
        self.save_times = [t for t in self.save_times if now - t < 600] + [now]
        if now - self.claude_last < 30:
            return  # Claude is the one saving; it already gets reported
        if len(self.save_times) >= 8 and now - self.last_roll_say > 30 * 60:
            self.last_roll_say = now
            self.say(f"You're on a roll! {len(self.save_times)} saves in 10 minutes.", secs=4, prio=1)
            self.spawn('spark', 2)
        elif now - self.last_save_say > 120 and not self.bubble_on and random.random() < 0.35:
            self.last_save_say = now
            self.say(f'Saved {clean_text(fname, 40)}. Nice!', secs=2.5, prio=0, voice=False)

    def status_text(self):
        now = time.time()
        lines = []
        info = self.project.snapshot()
        if info:
            name = info['name'] + (f" ({info['branch']})" if info.get('branch') else '')
            lines.append(f'Project: {name}')
            if info.get('git'):
                d = info.get('dirty', 0)
                lines.append(f"{d} uncommitted change{'s' if d != 1 else ''}" if d else "Everything's committed ✓")
                if info.get('subject'):
                    lines.append(f'Last commit: "{clean_text(info["subject"], 60)}" ({fmt_ago(now - info["commit_time"])})')
            if info.get('saves'):
                lines.append(f"{info['saves']} file saves since I woke up")
        else:
            lines.append('No project picked yet. Right-click me > Watch a project folder.')
        ci = self.claude_info
        if ci:
            lines.append(f"Claude ({ci['project']}): {ci['activity']}, {fmt_ago(now - ci['at'])}")
        elif self.cfg['follow_claude']:
            lines.append('No Claude Code activity since I woke up.')
        if self.user_idle < self.SLEEP_AFTER and now - self.active_since > 15 * 60:
            lines.append(f"You've been at it for {fmt_span(now - self.active_since)}.")
        if self.jail_until:
            why = f' for "{self.jail_reason}"' if self.jail_reason else ''
            lines.append(f'Me: in time-out{why}, {fmt_clock(self.jail_until - now)} to go.')
        elif now < self.good_until:
            lines.append(f'Me: on my best behavior for {fmt_span(self.good_until - now + 59)} more.')
        return '\n'.join(lines)

    def status_report(self):
        royal = self.current_hat() == 'crown'
        self.say(self.status_text(), title='Royal report ♛' if royal else "Clawd's report", secs=10, prio=4,
                 wrap=False, kind='royal' if royal else None)
        if self.mode == 'ground' and self.act != 'sleep':
            self.set_act('wave', 1.6)

    # ---- speech bubble -----------------------------------------------------
    TYPE_CPS = 60  # how fast the bubble types out, in characters per second
    KIND_COLORS = {'alert': '#D64545', 'done': '#2F8F57', 'task': '#C15F3C', 'royal': '#B8860B',
                   'thought': '#5B6E9A', 'magic': '#7E57C2'}
    KIND_BORDERS = {'alert': '#B23A3A', 'royal': '#B8860B', 'magic': '#7E57C2'}

    def sound(self, name):
        if time.time() < self.good_until and name not in IMPORTANT_SOUNDS:
            return  # on best behaviour: only the sounds that matter
        if self.cfg.get('sounds'):
            self.sfx.play(name)
            if name not in IMPORTANT_SOUNDS:
                self.deed('sound', name)

    def say(self, text, title=None, secs=None, prio=1, wrap=True, kind=None, sound=None, voice=True):
        """Show a speech bubble. sound = an effect to play; otherwise he babbles (if voice)."""
        text = clean_text(text) if wrap else '\n'.join(clean_text(t, 400) for t in str(text).split('\n'))
        if not text.strip():
            return
        if prio == 0 and kind is None:
            self.deed('talk')
        msg = dict(text=text, title=clean_text(title, 60) if title else None, prio=prio, kind=kind,
                   sound=sound, voice=voice, secs=secs or clamp(2.5 + len(text) / 18, 3, 9))
        if self.bubble_on and time.time() < self.bubble_until and prio < self.bubble_prio:
            self.bqueue.append(msg)
            self.bqueue.sort(key=lambda b: -b['prio'])
            del self.bqueue[4:]
            return
        self.show_bubble(msg)

    def next_bubble(self):
        if self.bqueue:
            self.show_bubble(self.bqueue.pop(0))
        else:
            self.bubble_on = self.btyping = False
            self.bwin.withdraw()

    def show_bubble(self, msg):
        c, k = self.bcv, self.k
        c.delete('all')
        text, title = msg['text'], msg['title']
        pad, maxw = round(10 * k), round(250 * k)
        y = pad
        boxes = []
        if title:
            t1 = c.create_text(pad, y, text=title, anchor='nw', font=self.font_title, width=maxw,
                               fill=self.KIND_COLORS.get(msg['kind'], '#C15F3C'))
            boxes.append(c.bbox(t1))
            y = boxes[-1][3] + round(2 * k)
        t2 = c.create_text(pad, y, text=text, anchor='nw', font=self.font_body, fill='#2B1D17', width=maxw)
        boxes.append(c.bbox(t2))
        bw, tu = max(2, round(2 * k)), max(3, round(4 * k))
        W = max(max(b[2] for b in boxes) + pad, 8 * tu)
        yb = boxes[-1][3] + pad
        H = yb + 3 * tu
        self.bborder = border = self.KIND_BORDERS.get(msg['kind'], '#3A2620')
        # rounded pixel box: border, then paper
        for x0, y0, x1, y1, fill in ((2 * bw, 0, W - 2 * bw, yb, border), (bw, bw, W - bw, yb - bw, border),
                                     (0, 2 * bw, W, yb - 2 * bw, border),
                                     (2 * bw, bw, W - 2 * bw, yb - bw, '#FFFDF9'),
                                     (bw, 2 * bw, W - bw, yb - 2 * bw, '#FFFDF9')):
            c.create_rectangle(x0, y0, x1, y1, fill=fill, width=0, tags='box')
        c.tag_lower('box')
        c.config(width=W, height=H)
        self.bsize, self.byb, self.bbw, self.btu = (W, H), yb, bw, tu
        self.btail_x, self.bgeom = None, None
        # type the text out word by word (the box is already sized for all of it)
        c.itemconfig(t2, text='')
        now = time.time()
        self.btext_item, self.bfull, self.btyped = t2, text, ''
        self.btyping, self.btype_start = True, now
        self.bubble_on, self.bubble_prio, self.bkind = True, msg['prio'], msg['kind']
        self.bubble_until = now + len(text) / self.TYPE_CPS + msg['secs']
        if msg['sound']:
            self.sound(msg['sound'])
        elif msg['voice'] and self.cfg.get('blips') and now >= self.good_until:
            self.sound('babble_s' if len(text) < 40 else 'babble_m' if len(text) < 110 else 'babble_l')
        if not self.hidden:
            self.bwin.deiconify()
            self.keep_on_top()
        self.place_bubble()

    def type_bubble(self, now):
        if not self.btyping:
            return
        n = int((now - self.btype_start) * self.TYPE_CPS)
        if n >= len(self.bfull):
            cut, self.btyping = self.bfull, False
        else:
            cut = self.bfull[:n]
            i = max(cut.rfind(' '), cut.rfind('\n'))
            cut = cut[:i] if i > 0 else ''
        if cut != self.btyped:
            self.btyped = cut
            self.bcv.itemconfig(self.btext_item, text=cut)

    def draw_tail(self, tx):
        c, yb, bw, tu = self.bcv, self.byb, self.bbw, self.btu
        c.delete('tail')
        if self.bkind == 'thought':  # thought bubble: a trail of little puffs instead of a point
            for x, y, r in ((tx - tu, yb + tu * 0.2, 1.2 * tu), (tx + tu * 0.4, yb + tu * 1.9, 0.75 * tu)):
                for rr, fill in ((r, self.bborder), (r - bw, '#FFFDF9')):
                    c.create_rectangle(x - rr, y - rr * 0.8, x + rr, y + rr * 0.8, fill=fill, width=0, tags='tail')
            return
        for i in range(3):
            hw = (3 - i) * tu
            c.create_rectangle(tx - hw, yb + i * tu - (bw if i == 0 else 0), tx + hw, yb + (i + 1) * tu,
                               fill=self.bborder, width=0, tags='tail')
        for i in range(3):
            hw = (3 - i) * tu
            c.create_rectangle(tx - hw + bw, yb + i * tu - bw, tx + hw - bw, yb + (i + 1) * tu - bw,
                               fill='#FFFDF9', width=0, tags='tail')

    def place_bubble(self):
        if not self.bubble_on or self.hidden:
            return
        W, H = self.bsize
        mon = self.mon
        head = self.y - (GH - min(0, self.top_row)) * self.s - 2 * self.k  # just above his hat / halo
        bx = int(clamp(self.x - W / 2, mon[0] + 4, mon[2] - W - 4))
        by = int(max(mon[1] + 2, head - H))
        tx = int(clamp(self.x - bx, 3 * self.btu + self.bbw, W - 3 * self.btu - self.bbw))
        if tx != self.btail_x:
            self.btail_x = tx
            self.draw_tail(tx)
        g = f'+{bx}+{by}'
        if g != self.bgeom:
            self.bgeom = g
            self.bwin.geometry(g)

    # ---- drawing -------------------------------------------------------------
    def frame(self, pose):
        key = tuple(sorted(pose.items()))
        img = self.frames.get(key)
        if img is None:
            img = self.frames[key] = render_pose(pose, self.s)
        return img

    def look_dir(self, now):
        cx, cy = cursor_pos()
        dx, dy = cx - self.x, cy - (self.y - 6 * self.s)
        if abs(dx) < 600 * self.k and abs(dy) < 450 * self.k:
            return (0 if abs(dx) < 18 * self.k else sign(dx), 0 if abs(dy) < 30 * self.k else sign(dy))
        if now >= self.next_glance:
            self.glance = random.choice([(0, 0), (0, 0), (-1, 0), (1, 0), (0, -1), (1, -1), (-1, -1)])
            self.next_glance = now + (random.uniform(0.5, 1.2) if self.act == 'look' else random.uniform(1.5, 4))
        return self.glance

    def current_pose(self, now):
        p = self._pose(now)
        if self.jail_until:
            p['stripes'] = True  # time-out jumpsuit
        if now < self.rainbow_until:
            p['tint'] = int(now * 10) % RAINBOW_STEPS
        return p

    def _pose(self, now):
        p = dict(body='normal', eyes='open', look=(0, 0), arms='down', legs='stand', blush=False)
        flap = 'walkA' if int(now * 10) % 2 else 'walkB'
        if self.mode == 'drag':
            p.update(eyes='wide', arms='up', legs=flap)
            return p
        if self.mode == 'air' and self.air_kind == 'float':  # magic: arms up, drifting
            p.update(arms='up', legs='tuck', eyes='happy', look=(sign(self.vx), 0))
            return p
        if self.mode == 'air':
            if self.vy < 0:
                p.update(body='stretch', arms='up', legs='tuck', look=(sign(self.vx), -1),
                         eyes='happy' if self.air_kind == 'hop' else 'open')
            else:
                p.update(arms='up', legs=flap, look=(sign(self.vx), 1 if self.vy > 900 * self.k else 0),
                         eyes='wide' if self.air_kind in ('fall', 'thrown') else 'open')
            return p
        if now >= self.next_blink:
            self.blink_until, self.next_blink = now + 0.13, now + random.uniform(2.2, 5.5)
        eyes = 'blink' if now < self.blink_until else 'open'
        a = self.act
        if a == 'walk':
            p.update(legs='walkA' if int(now * 7) % 2 else 'walkB', look=(self.facing, 0), eyes=eyes)
        elif a in ('land', 'crouch'):
            p.update(body='squash', eyes='closed' if a == 'land' else 'open', look=self.look_dir(now))
        elif a == 'sit':
            p.update(body='sit', legs='sit', eyes=eyes, look=self.look_dir(now))
        elif a == 'sleep':
            p.update(body='sit', legs='sit', eyes='closed')
        elif a == 'type':
            p.update(arms='typeA' if int(now * 8) % 2 else 'typeB', eyes='blink' if eyes == 'blink' else 'down')
        elif a == 'wave':
            p.update(arms='wave1' if int(now * 5) % 2 else 'wave2', eyes='happy')
        elif a == 'pet':
            p.update(eyes='happy', blush=True, body='squash' if int(now * 4) % 2 else 'normal')
        elif a == 'dizzy':
            p.update(eyes='dizzy', body='sit', legs='sit')
        elif a == 'cast':  # waving the wand, concentrating
            p.update(arms='wave1' if int(now * 6) % 2 else 'wave2', eyes='closed')
        elif a == 'cast_up':
            p.update(arms='up', eyes='happy')
        elif a == 'jail':  # sitting in the cell, thinking it over
            thinking = self.bubble_on and self.bkind == 'thought'
            p.update(body='sit', legs='sit', eyes='closed' if thinking else 'blink' if eyes == 'blink' else 'down')
        else:
            p.update(eyes=eyes, look=self.look_dir(now))
        return p

    def spawn(self, name, n=1):
        img = self.pimgs.get(name)
        if img is None or self.hidden:
            return
        for i in range(n):
            x = self.CW / 2 + random.uniform(-6, 6) * self.s
            y = self.sy0 + random.uniform(0, 2) * self.s + i * 2 * self.s
            item = self.cv.create_image(x, y, image=img, anchor='s')
            self.particles.append([item, x, y, random.uniform(-14, 14) * self.k,
                                   -random.uniform(30, 50) * self.k, time.time() + random.uniform(1.1, 1.7), 0.0])

    def burst(self, names, n, x, y, speed=(40, 120), life=(0.6, 1.2), g=0.0):
        """Throw n particles out from (x, y) in every direction (stars, puffs)."""
        if self.hidden:
            return
        now, k = time.time(), self.k
        for _ in range(n):
            img = self.pimgs.get(random.choice(names))
            if img is None:
                continue
            a, v = random.uniform(0, 2 * math.pi), random.uniform(*speed) * k
            item = self.cv.create_image(x, y, image=img, anchor='center')
            self.particles.append([item, x, y, math.cos(a) * v, math.sin(a) * v - 20 * k,
                                   now + random.uniform(*life), g * k])

    def shown_hat(self, now):
        if self.jail_until or now < self.frog_until:
            return 'none'  # no hats in time-out, and frogs don't wear hats
        return self.temp_hat or self.current_hat()

    def place_hat(self, pose, now):
        hat = self.shown_hat(now)
        if hat == 'none':
            if self.cur_hat_img is not None:
                self.cur_hat_img = None
                self.cv.itemconfig(self.hat_item, state='hidden')
            return
        lx = pose['look'][0]
        flip = lx < 0 or (lx == 0 and self.facing < 0)
        img = self.hat_imgs.get((hat, flip))
        if img is None:
            img = self.hat_imgs[(hat, flip)] = make_hat_image(hat, self.s, flip)
        _, rows, dx = HATS[hat]
        bx0, by0, bx1, _ = BODY_RECTS[pose['body']]
        gx = (bx0 + bx1 + 1) / 2 + (-dx if flip else dx) - len(rows[0]) / 2
        gy = by0 + 1 - len(rows)  # bottom row of the hat sits on the top row of his head
        self.cv.coords(self.hat_item, self.sx0 + gx * self.s, self.sy0 + gy * self.s)
        if img is not self.cur_hat_img:
            self.cur_hat_img = img
            self.cv.itemconfig(self.hat_item, image=img, state='normal')
        if hat == 'crown' and self.mode == 'ground' and now >= self.next_royal:
            self.next_royal = now + random.uniform(6, 12)
            self.spawn('spark')

    def place_wand(self, pose, now):
        show = bool(self.spell) and not self.vanished and now >= self.frog_until
        if not show:
            if self.cur_wand is not None:
                self.cur_wand = None
                self.cv.itemconfig(self.wand_item, state='hidden')
            return
        _, by0, bx1, _ = BODY_RECTS[pose['body']]
        self.cv.coords(self.wand_item, self.sx0 + (bx1 + 2) * self.s, self.sy0 + (by0 - 6) * self.s)
        img = self.wand_imgs[int(now * 6) % 2]
        if img is not self.cur_wand:
            self.cur_wand = img
            self.cv.itemconfig(self.wand_item, image=img, state='normal')

    def place_halo(self, pose, now):
        show = now < self.good_until and not self.jail_until and not self.vanished and now >= self.frog_until
        if show != self.halo_on:
            self.halo_on = show
            self.cv.itemconfig(self.halo_item, state='normal' if show else 'hidden')
        if not show:
            return
        bx0, by0, bx1, _ = BODY_RECTS[pose['body']]
        hat = self.shown_hat(now)
        top = by0 + 1 - (len(HATS[hat][1]) if hat != 'none' else 1)  # top of his head, or of his hat
        bob = round(math.sin(now * 2.4) * 0.6)
        gx = (bx0 + bx1 + 1) / 2 - len(HALO[0]) / 2
        self.cv.coords(self.halo_item, self.sx0 + gx * self.s, self.sy0 + (top - 4 + bob) * self.s)

    def update_jail(self, now):
        show = bool(self.jail_until)
        if show != self.jail_shown:
            self.jail_shown, self.jail_sec = show, None
            self.cv.itemconfig('jail', state='normal' if show else 'hidden')
        if show:
            sec = int(self.jail_until - now)
            if sec != self.jail_sec:
                self.jail_sec = sec
                self.cv.itemconfig(self.jail_text, text=fmt_clock(self.jail_until - now))

    def update_think(self, now):
        state = None
        if (not self.bubble_on and self.mode == 'ground' and self.act != 'sleep' and not self.jail_until
                and not self.spell and now >= self.frog_until):
            if self.claude_state == 'working' and now - self.claude_last < 90:
                state = 'dots'
            elif self.claude_state == 'waiting' and now - self.claude_last < 900:
                state = 'bang'
        if state != self.think_state:
            self.think_state, self.think_phase = state, -1
            self.cv.itemconfig('think', state='hidden' if state is None else 'normal')
            if state == 'dots':
                self.cv.itemconfig('thinkbang', state='hidden')
            elif state == 'bang':
                self.cv.itemconfig('thinkdot', state='hidden')
        if state == 'dots':
            phase = int(now * 3) % 4
            if phase != self.think_phase:
                self.think_phase = phase
                for i, item in enumerate(self.think_dots):
                    self.cv.itemconfig(item, fill='#3A2620' if i < phase else '#D8CFC8')

    def render(self, now, dt):
        pose = self.last_pose = self.current_pose(now)
        img = self.frog_img if now < self.frog_until else self.frame(pose)
        if img is not self.cur_img:
            self.cur_img = img
            self.cv.itemconfig(self.sprite, image=img)
        self.place_hat(pose, now)
        self.place_wand(pose, now)
        self.place_halo(pose, now)
        self.update_jail(now)
        # the highest thing he has on (sprite rows; negative = above his sprite), so the bubble clears it
        by0 = BODY_RECTS[pose['body']][1]
        hat = self.shown_hat(now)
        top = by0 + 1 - len(HATS[hat][1]) if hat != 'none' else by0
        if self.halo_on:
            top -= 4
        if self.jail_until:
            top = min(top, -2)
        self.top_row = top
        self.update_think(now)
        g = f'+{int(self.x - self.CW / 2)}+{int(self.y - self.CH)}'
        if g != self.geom:
            self.geom = g
            self.win.geometry(g)
        if self.mode == 'air' and self.air_kind == 'float' and now >= self.next_trail:  # sparkly trail
            self.next_trail = now + 0.12
            self.burst(MAGIC_STARS, 1, self.CW / 2 + random.uniform(-5, 5) * self.s, self.CH - self.s,
                       speed=(10, 30), life=(0.4, 0.7), g=60)
        for p in self.particles[:]:
            p[4] += p[6] * dt
            p[1] += p[3] * dt
            p[2] += p[4] * dt
            if now > p[5] or (p[2] < 4 and p[4] < 0) or p[2] > self.CH + 8 or not -8 < p[1] < self.CW + 8:
                self.cv.delete(p[0])
                self.particles.remove(p)
            else:
                self.cv.coords(p[0], p[1], p[2])
        if self.bubble_on:
            if now >= self.bubble_until:
                self.next_bubble()
            else:
                self.type_bubble(now)
                self.place_bubble()


# --------------------------------------------------------------------------
def preview(path):
    """Render a sheet of every pose and hat to a PNG (for checking the art)."""
    root = tk.Tk()
    root.withdraw()
    s = 8
    poses = [dict(), dict(eyes='blink'), dict(look=(1, 0)), dict(look=(-1, -1)),
             dict(legs='walkA', look=(1, 0)), dict(legs='walkB', look=(1, 0)),
             dict(body='sit', legs='sit'), dict(body='sit', legs='sit', eyes='closed'),
             dict(arms='typeA', eyes='down'), dict(arms='typeB', eyes='down'),
             dict(arms='wave1', eyes='happy'), dict(arms='wave2', eyes='happy'),
             dict(eyes='happy', blush=True), dict(body='squash', eyes='closed'),
             dict(body='stretch', arms='up', legs='tuck', eyes='happy'), dict(arms='up', legs='walkA', eyes='wide'),
             dict(eyes='dizzy', body='sit', legs='sit'), dict(eyes='wide')]
    cols = 6
    cw, ch, hat_ch = (GW + 4) * s, (GH + 4) * s, (GH + 13) * s
    hats = HAT_ORDER + ['crown']
    pose_rows, hat_rows = -(-len(poses) // cols), -(-len(hats) // cols)
    pcw, pch = cw // 2, 6 * 6  # particle cells
    pcols = cols * 2
    part_rows = -(-len(PARTICLES) // pcols)
    magic_rows = 2
    W = cols * cw
    H = pose_rows * ch + hat_rows * hat_ch + magic_rows * hat_ch + part_rows * pch + 4 * s
    sheet = tk.PhotoImage(width=W, height=H)
    sheet.put('#F3EEE8', to=(0, 0, W, H))
    keep = []

    def paste(img, x, y):
        keep.append(img)
        sheet.tk.call(sheet, 'copy', img, '-to', int(x), int(y))

    def with_hat(x0, y0, pose, hat):
        body = pose.get('body', 'normal')
        hx0, hy0, hx1, _ = BODY_RECTS[body]
        if hat != 'none':
            rows, dx = HATS[hat][1], HATS[hat][2]
            paste(make_hat_image(hat, s), x0 + ((hx0 + hx1 + 1) / 2 + dx - len(rows[0]) / 2) * s,
                  y0 + (hy0 + 1 - len(rows)) * s)
        return hx0, hy0, hx1

    for i, p in enumerate(poses):
        paste(render_pose(p, s), (i % cols) * cw + 2 * s, (i // cols) * ch + 2 * s)
    top = pose_rows * ch
    for i, name in enumerate(hats):
        x0, y0 = (i % cols) * cw + 2 * s, top + (i // cols) * hat_ch + 10 * s
        pose = dict(eyes='happy' if name == 'crown' else 'open')
        paste(render_pose(pose, s), x0, y0)
        with_hat(x0, y0, pose, name)
    # magic and time-out
    mtop = top + hat_rows * hat_ch

    def cell(i):
        return (i % cols) * cw + 2 * s, mtop + (i // cols) * hat_ch + 10 * s

    x0, y0 = cell(0)  # casting, with the wand
    pose = dict(arms='wave1', eyes='closed')
    paste(render_pose(pose, s), x0, y0)
    _, hy0, hx1 = with_hat(x0, y0, pose, 'wizard')
    paste(make_grid_image(WAND[0], MAGIC_COLORS, s), x0 + (hx1 + 2) * s, y0 + (hy0 - 6) * s)
    for j, step in enumerate((2, 4, 6)):  # Rainbow
        x0, y0 = cell(1 + j)
        paste(render_pose(dict(arms='up', eyes='happy', tint=step), s), x0, y0)
    x0, y0 = cell(4)  # the frog
    paste(make_grid_image(FROG, MAGIC_COLORS, s), x0, y0)
    x0, y0 = cell(5)  # floating
    paste(render_pose(dict(arms='up', legs='tuck', eyes='happy'), s), x0, y0)
    x0, y0 = cell(6)  # time-out: jumpsuit, behind bars
    paste(render_pose(dict(body='sit', legs='sit', eyes='down', stripes=True), s), x0, y0)
    for rx0, ry0, rx1, ry1, fill in jail_rects(s):
        sheet.put(fill, to=(int(x0 + rx0), int(y0 + ry0), int(x0 + rx1), int(y0 + ry1)))
    x0, y0 = cell(7)  # thinking it over
    paste(render_pose(dict(body='sit', legs='sit', eyes='closed', stripes=True), s), x0, y0)
    x0, y0 = cell(8)  # out, with a halo
    pose = dict(eyes='happy', blush=True)
    paste(render_pose(pose, s), x0, y0)
    hx0, hy0, hx1 = with_hat(x0, y0, pose, 'none')
    paste(make_grid_image(HALO, MAGIC_COLORS, s), x0 + ((hx0 + hx1 + 1) / 2 - len(HALO[0]) / 2) * s,
          y0 + (hy0 - 4) * s)
    x0, y0 = cell(9)  # halo over a hat
    pose = dict(eyes='happy')
    paste(render_pose(pose, s), x0, y0)
    hx0, hy0, hx1 = with_hat(x0, y0, pose, 'party')
    paste(make_grid_image(HALO, MAGIC_COLORS, s), x0 + ((hx0 + hx1 + 1) / 2 - len(HALO[0]) / 2) * s,
          y0 + (hy0 + 1 - len(HATS['party'][1]) - 4) * s)
    ptop = mtop + magic_rows * hat_ch
    sheet.put('#2B2D31', to=(0, ptop, W, H))
    for i, (name, (color, prow)) in enumerate(PARTICLES.items()):
        paste(make_pixel_image(color, prow, 6), (i % pcols) * pcw + 2 * s, ptop + (i // pcols) * pch + 2 * s)
    sheet.write(path, format='png')
    root.destroy()


def make_icon(path):
    """Write the app icon (Clawd in his wizard hat) as a Windows .ico with several sizes."""
    import struct
    root = tk.Tk()
    root.withdraw()
    rows, dx = HATS['wizard'][1], HATS['wizard'][2]
    bx0, by0, bx1, _ = BODY_RECTS['normal']
    hat_gx = (bx0 + bx1 + 1) / 2 + dx - len(rows[0]) / 2
    hat_gy = by0 + 1 - len(rows)          # negative: the hat pokes out above his sprite
    top = min(0, hat_gy)
    art_w, art_h = GW, GH - top           # in sprite pixels
    pngs = []
    tmp = pathlib.Path(tempfile.mkdtemp())
    for size in (256, 128, 64, 48, 32):
        s = max(1, int(size * 0.94) // max(art_w, art_h))
        ox, oy = (size - art_w * s) // 2, (size - art_h * s) // 2
        img = tk.PhotoImage(width=size, height=size)
        body = render_pose(dict(eyes='happy'), s)
        hat = make_hat_image('wizard', s)
        img.tk.call(img, 'copy', body, '-to', ox, oy + (-top) * s)
        img.tk.call(img, 'copy', hat, '-to', int(ox + hat_gx * s), oy + (hat_gy - top) * s)
        f = tmp / f'{size}.png'
        img.write(str(f), format='png')
        pngs.append((size, f.read_bytes()))
    root.destroy()
    offset = 6 + 16 * len(pngs)
    out = [struct.pack('<HHH', 0, 1, len(pngs))]
    for size, data in pngs:
        out.append(struct.pack('<BBBBHHII', size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    out += [data for _, data in pngs]
    pathlib.Path(path).write_bytes(b''.join(out))


def main():
    if len(sys.argv) > 1 and sys.argv[1] == '--version':
        print(f'Clawd {__version__}')
        return
    if len(sys.argv) > 2 and sys.argv[1] == '--icon':
        return make_icon(sys.argv[2])
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > 512_000:
            LOG_PATH.unlink()
    except OSError:
        pass
    logging.basicConfig(filename=LOG_PATH, level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if len(sys.argv) > 2 and sys.argv[1] == '--preview':
        return preview(sys.argv[2])
    make_dpi_aware()
    cfg = load_config()
    if already_running(int(cfg['port'])):
        return
    log.info('Clawd starting (pid %s)', os.getpid())
    Clawd(cfg).run()


if __name__ == '__main__':
    main()
