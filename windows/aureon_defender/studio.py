"""Aureon Studio: make the laptop look good without multi-GB theming apps.

Everything is a per-user (HKCU) setting Windows already supports, applied directly, with a snapshot taken
first so `restore()` puts the machine back exactly as it was. Nothing needs admin rights.

  theme       light/dark for apps and for Windows itself
  accent      accent colour on Start, taskbar and title bars
  transparency, taskbar alignment (left/centre), seconds on the taskbar clock
  time/date   12h/24h, short date pattern
  wallpaper   the aureon pond (assets/nocturne.jpg), cover-cropped to your screen: the one wallpaper aureon ships
  fonts       install .ttf/.otf for the current user; widgets use any installed family
  widgets     desktop clock/date/stats/shield (see widget.py)
"""
import ctypes
import json
import os
import shutil
from pathlib import Path

from .core import user_dir

PERSONALIZE = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
ADVANCED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced"
DWM = r"Software\Microsoft\Windows\DWM"
INTL = r"Control Panel\International"
DESKTOP = r"Control Panel\Desktop"
FONTS = r"Software\Microsoft\Windows NT\CurrentVersion\Fonts"


# ---------------- registry backends ----------------
class WinReg:
    """Real HKCU."""
    def get(self, key, name):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                return winreg.QueryValueEx(k, name)
        except OSError:
            return None

    def set(self, key, name, value, kind):
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, name, 0, kind, value)

    def delete(self, key, name):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, name)
        except OSError:
            pass


class MemReg:
    """In-memory registry for tests and previews."""
    def __init__(self, data=None):
        self.data = data or {}

    def get(self, key, name):
        return self.data.get((key, name))

    def set(self, key, name, value, kind):
        self.data[(key, name)] = (value, kind)

    def delete(self, key, name):
        self.data.pop((key, name), None)


REG_SZ, REG_DWORD = 1, 4


def broadcast(area):
    """Tell Explorer and apps a setting changed (WM_SETTINGCHANGE)."""
    if os.name != "nt":
        return
    res = ctypes.c_ulong()
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, area, 0x0002, 2000, ctypes.byref(res))


def hex_to_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def abgr_dword(hexcolor):
    r, g, b = hex_to_rgb(hexcolor)
    return 0xFF000000 | (b << 16) | (g << 8) | r


class Studio:
    def __init__(self, reg=None, backup=None, apply_wallpaper=None, live=True):
        self.reg = reg or WinReg()
        self.backup_path = backup or (user_dir() / "studio_backup.json")
        self.apply_wallpaper_fn = apply_wallpaper or self._spi_wallpaper
        self.live = live                  # broadcast changes (off in tests)

    # ---------- snapshot / restore ----------
    def _remember(self, key, name):
        b = self._load_backup()
        k = f"{key}|{name}"
        if k not in b:                     # first change wins: that's the original value
            cur = self.reg.get(key, name)
            b[k] = list(cur) if cur else None
            self.backup_path.write_text(json.dumps(b, indent=1), encoding="utf-8")

    def _load_backup(self):
        try:
            return json.loads(self.backup_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _set(self, key, name, value, kind):
        self._remember(key, name)
        self.reg.set(key, name, value, kind)

    def restore(self):
        b = self._load_backup()
        for k, v in b.items():
            key, name = k.split("|", 1)
            if v is None:
                self.reg.delete(key, name)
            else:
                self.reg.set(key, name, v[0], v[1])
        wp = b.get(f"{DESKTOP}|WallPaper")
        if wp and wp[0]:
            self.apply_wallpaper_fn(wp[0])
        self.backup_path.unlink(missing_ok=True)
        self._refresh("ImmersiveColorSet", "intl", "TraySettings", "WindowsThemeElement")
        return len(b)

    def _refresh(self, *areas):
        if self.live:
            for a in areas:
                broadcast(a)

    # ---------- settings ----------
    def set_theme(self, apps="dark", system="dark"):
        self._set(PERSONALIZE, "AppsUseLightTheme", 0 if apps == "dark" else 1, REG_DWORD)
        self._set(PERSONALIZE, "SystemUsesLightTheme", 0 if system == "dark" else 1, REG_DWORD)
        self._refresh("ImmersiveColorSet", "WindowsThemeElement")

    def set_accent(self, hexcolor, on_taskbar=True, on_titlebars=True):
        v = abgr_dword(hexcolor)
        self._set(DWM, "AccentColor", v, REG_DWORD)
        self._set(DWM, "ColorizationColor", 0xC4000000 | (v & 0x00FFFFFF), REG_DWORD)
        self._set(DWM, "ColorPrevalence", 1 if on_titlebars else 0, REG_DWORD)
        self._set(PERSONALIZE, "ColorPrevalence", 1 if on_taskbar else 0, REG_DWORD)
        self._refresh("ImmersiveColorSet")

    def set_transparency(self, on=True):
        self._set(PERSONALIZE, "EnableTransparency", 1 if on else 0, REG_DWORD)
        self._refresh("ImmersiveColorSet")

    def set_taskbar(self, align="center", seconds=False):
        self._set(ADVANCED, "TaskbarAl", 1 if align == "center" else 0, REG_DWORD)
        self._set(ADVANCED, "ShowSecondsInSystemClock", 1 if seconds else 0, REG_DWORD)
        self._refresh("TraySettings")

    def set_time_format(self, hours=24, date="yyyy-MM-dd"):
        short, long_ = ("HH:mm", "HH:mm:ss") if hours == 24 else ("h:mm tt", "h:mm:ss tt")
        self._set(INTL, "sShortTime", short, REG_SZ)
        self._set(INTL, "sTimeFormat", long_, REG_SZ)
        self._set(INTL, "iTime", "1" if hours == 24 else "0", REG_SZ)
        self._set(INTL, "sShortDate", date, REG_SZ)
        self._refresh("intl")

    def set_wallpaper(self, path, style="fill"):
        styles = {"fill": ("10", "0"), "fit": ("6", "0"), "stretch": ("2", "0"), "center": ("0", "0"), "span": ("22", "0")}
        ws, tile = styles[style]
        self._set(DESKTOP, "WallpaperStyle", ws, REG_SZ)
        self._set(DESKTOP, "TileWallpaper", tile, REG_SZ)
        self._remember(DESKTOP, "WallPaper")
        self.apply_wallpaper_fn(str(path))

    @staticmethod
    def _spi_wallpaper(path):
        """Make the desktop actually show `path`.

        1. The file is copied to Pictures\\aureon: Windows' wallpaper renderer can't read some AppData folders
           (a black desktop with no error), but always reads the user's Pictures.
        2. IDesktopWallpaper sets it on every monitor and repaints now; SystemParametersInfo is only a fallback,
           because it can update the registry without Explorer redrawing.
        """
        if os.name != "nt":
            return
        import subprocess
        src = Path(path)
        dst_dir = wallpaper_dir()
        dst = src if dst_dir in src.parents else dst_dir / src.name
        if dst != src:
            shutil.copy2(src, dst)
        ps1 = Path(__file__).parent / "wallpaper.ps1"
        ok = False
        if ps1.exists():
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(ps1),
                                "-Path", str(dst), "-Position", "Fill"], capture_output=True, text=True, timeout=60, creationflags=0x08000000)
            ok = r.returncode == 0
        if not ok:
            ctypes.windll.user32.SystemParametersInfoW(20, 0, str(dst), 0x01 | 0x02)   # SPI_SETDESKWALLPAPER
        return str(dst)

    def install_font(self, src):
        """Per-user font install (no admin)."""
        src = Path(src)
        if src.suffix.lower() not in (".ttf", ".otf", ".ttc"):
            raise ValueError("fonts must be .ttf, .otf or .ttc")
        dst_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Microsoft/Windows/Fonts"
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / src.name
        shutil.copy(src, dst)
        name = f"{src.stem} ({'OpenType' if src.suffix.lower() == '.otf' else 'TrueType'})"
        self.reg.set(FONTS, name, str(dst), REG_SZ)       # fonts are additive; not part of restore
        if self.live and os.name == "nt":
            ctypes.windll.gdi32.AddFontResourceW(str(dst))
            broadcast("fonts")
            ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001D, 0, 0, 0x0002, 2000, None)  # WM_FONTCHANGE
        return str(dst)

    def current(self):
        def v(k, n, default=None):
            r = self.reg.get(k, n)
            return r[0] if r else default
        acc = v(DWM, "AccentColor")
        return {
            "apps": "light" if v(PERSONALIZE, "AppsUseLightTheme", 1) else "dark",
            "system": "light" if v(PERSONALIZE, "SystemUsesLightTheme", 0) else "dark",
            "accent": "#%02x%02x%02x" % (acc & 0xFF, (acc >> 8) & 0xFF, (acc >> 16) & 0xFF) if acc is not None else None,
            "transparency": bool(v(PERSONALIZE, "EnableTransparency", 1)),
            "taskbar": "center" if v(ADVANCED, "TaskbarAl", 1) else "left",
            "seconds": bool(v(ADVANCED, "ShowSecondsInSystemClock", 0)),
            "time": v(INTL, "sShortTime"), "date": v(INTL, "sShortDate"),
            "wallpaper": v(DESKTOP, "WallPaper"),
            "has_backup": self.backup_path.exists(),
        }

    def apply_preset(self, name, width=None, height=None, out_dir=None):
        p = PRESETS[name]
        w, h = (width, height) if width else screen_size()
        out = Path(out_dir) if out_dir else wallpaper_dir()
        out.mkdir(parents=True, exist_ok=True)
        img = out / f"{name.lower().replace(' ', '-')}-{w}x{h}.jpg"
        generate_wallpaper(p["wallpaper"], p["palette"], w, h, img, seed=preset_seed(name))
        self.set_theme(p["mode"], p["mode"])
        self.set_accent(p["accent"], on_taskbar=p.get("accent_taskbar", False), on_titlebars=True)
        self.set_transparency(True)
        self.set_taskbar(p.get("taskbar", "center"), p.get("seconds", False))
        self.set_wallpaper(img)
        widget_cfg = dict(WIDGET_DEFAULT, **p["widget"])
        (user_dir() / "widget.json").write_text(json.dumps(widget_cfg, indent=1), encoding="utf-8")
        return {"wallpaper": str(img), "widget": widget_cfg}


def wallpaper_dir():
    """Pictures\\aureon (Windows' wallpaper renderer can always read it). Respects a moved/OneDrive Pictures folder."""
    pics = None
    if os.name == "nt":
        try:
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x27, None, 0, buf) == 0:   # CSIDL_MYPICTURES
                pics = Path(buf.value)
        except OSError:
            pics = None
    d = (pics or Path.home() / "Pictures") / "aureon"
    d.mkdir(parents=True, exist_ok=True)
    return d


def screen_size():
    if os.name == "nt":
        u = ctypes.windll.user32
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        return u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    return 1920, 1080


# ---------------- presets ----------------
# Nocturne: one wallpaper (the pond), one look. Colours are sampled from that image:
# lotus ivory for the clock and accent, blush for the date, warm grey for stats, sage when the shield is on.
NOCTURNE = {"bg": "#0B0A09", "surface": "#16120E", "ivory": "#E3CDB4", "text": "#F4EADD",
            "blush": "#C59E82", "dim": "#BDB3A7", "sage": "#9DB397", "ember": "#DA7660"}

WIDGET_DEFAULT = {"enabled": True, "position": "top-left", "font": "Sitka Display", "mono": "Cascadia Mono",
                  "color": NOCTURNE["text"], "dim": NOCTURNE["dim"], "date_color": NOCTURNE["blush"],
                  "shield_color": NOCTURNE["sage"], "alert_color": NOCTURNE["ember"], "clock_size": 128,
                  "show_seconds": False, "hours": 12, "show_date": True, "show_stats": True, "show_shield": True,
                  "opacity": 0.95}

# Palette order: [background, surface, accent, text].
PRESETS = {
    "Nocturne": {"mode": "dark", "accent": NOCTURNE["ivory"], "accent_taskbar": False, "taskbar": "center",
                 "wallpaper": "image:nocturne",
                 "palette": [NOCTURNE["bg"], NOCTURNE["surface"], NOCTURNE["ivory"], NOCTURNE["text"]],
                 "widget": {k: WIDGET_DEFAULT[k] for k in ("font", "color", "dim", "date_color", "shield_color", "hours", "clock_size", "position")}},
}
DEFAULT_PRESET = "Nocturne"


def preset_seed(name):
    return PRESETS[name].get("seed") or sum(ord(c) for c in name) % 97 + 3


PRESET_GROUPS = {"aureon": ["Nocturne"]}


# ---------------- wallpaper ----------------
ASSETS = Path(__file__).parent / "assets"


def generate_wallpaper(style, palette, w, h, out, seed=7):
    """The pond, cover-cropped to w x h. `style` is "image:<name>" for a picture in assets/; palette and seed are
    kept for callers that pass them, and unused."""
    from PIL import Image
    name = style.split(":", 1)[1] if style.startswith("image:") else "nocturne"
    src = ASSETS / f"{name}.jpg"
    if not src.exists():
        raise FileNotFoundError(f"no wallpaper named {name!r}")
    with Image.open(src) as im:
        im = im.convert("RGB")
        scale = max(w / im.width, h / im.height)
        im = im.resize((max(w, round(im.width * scale)), max(h, round(im.height * scale))), Image.LANCZOS)
        x, y = (im.width - w) // 2, (im.height - h) // 2
        im.crop((x, y, x + w, y + h)).save(out, quality=92)
    return out


# ---------------- reliable wallpaper apply ----------------
def write_theme(wallpaper, current_theme=None, out=None, name="aureon"):
    """A .theme copy of the current theme with this wallpaper on every monitor.

    Windows only redraws reliably through its own theme path. Per-monitor entries (Wallpaper1, Wallpaper2...)
    are dropped: an OEM tool (e.g. ASUS OLED Care's pixel shifter) can leave one pointing at a file that no longer
    exists, and then every wallpaper change fails with "file not found" and the desktop stays black.
    """
    import re as _re
    src = Path(current_theme or os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Themes\Custom.theme"))
    text = src.read_text(encoding="utf-8", errors="ignore") if src.exists() else "[Theme]\nDisplayName=aureon\n\n[Control Panel\\Desktop]\n"
    lines, out_lines, in_desktop, wrote = text.splitlines(), [], False, False
    for line in lines:
        s = line.strip()
        if s.startswith("["):
            if in_desktop and not wrote:
                out_lines += [f"Wallpaper={wallpaper}", "MultimonBackgrounds=0", "PicturePosition=4"]
                wrote = True
            in_desktop = s.lower() == "[control panel\\desktop]"
        if in_desktop and _re.match(r"(?i)^(wallpaper\d*|multimonbackgrounds|pictureposition|wallpaperwriteback)\s*=", s):
            continue
        if s.lower().startswith("displayname="):
            line = f"DisplayName={name}"
        out_lines.append(line)
    if in_desktop and not wrote:
        out_lines += [f"Wallpaper={wallpaper}", "MultimonBackgrounds=0", "PicturePosition=4"]
        wrote = True
    if not wrote:
        out_lines += ["", "[Control Panel\\Desktop]", f"Wallpaper={wallpaper}", "MultimonBackgrounds=0", "PicturePosition=4"]
    out = Path(out or (user_dir() / "aureon.theme"))
    out.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return out


def apply_theme_file(theme):
    """Apply a .theme like double-clicking it, then close the Settings window it opens."""
    import subprocess
    import time
    if os.name != "nt":
        return False
    os.startfile(str(theme))
    for _ in range(40):
        time.sleep(0.25)
        r = subprocess.run(["tasklist", "/fi", "imagename eq SystemSettings.exe", "/fo", "csv", "/nh"], capture_output=True, text=True,
                           creationflags=0x08000000).stdout
        if "SystemSettings.exe" in r:
            time.sleep(1.5)
            subprocess.run(["taskkill", "/im", "SystemSettings.exe"], capture_output=True, creationflags=0x08000000)
            break
    return True


def current_wallpaper():
    if os.name != "nt":
        return None
    buf = ctypes.create_unicode_buffer(520)
    ctypes.windll.user32.SystemParametersInfoW(0x73, 520, buf, 0)
    return buf.value or None
