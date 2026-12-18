"""
SDCO Camera Link - Desktop
Capture photos from your Android phone over Wi-Fi, see the live camera view,
and save every photo straight into a folder on this computer.

Copyrights: Arif SDCO SDC Bannu
"""
import io
import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from tkinter import BooleanVar, filedialog

import customtkinter as ctk
import numpy as np
from PIL import Image, ImageDraw, ImageOps

import scanner

APP_NAME = "SDCO Camera Link"
COPYRIGHT = "Copyrights: Arif SDCO SDC Bannu"
DEFAULT_PORT = 8765
DISCOVERY_PORT = 45454

# Photo size. Without A4, the longest side is capped (photos are only ever made
# smaller, never enlarged, and keep their shape). With A4 on, the page is exactly
# 1240 x 1754 (Low, 150 dpi) or 2480 x 3508 (High, 300 dpi).
RESOLUTIONS = ["Low", "High"]
RES_HINT = {"Low": "2048 × 1536", "High": "4080 × 3060"}
A4_HINT = {"Low": "1240 × 1754 (150 dpi)", "High": "2480 × 3508 (300 dpi)"}
FORMATS = ["BMP", "JPEG"]
# Target file sizes (MB). JPEG keeps the Low/High resolution and its quality is tuned;
# BMP is uncompressed, so its resolution is lowered to land near the target.
SIZE_MB = {("BMP", "Low"): 5, ("BMP", "High"): 8, ("JPEG", "Low"): 3.5, ("JPEG", "High"): 5}
FILTER_CHOICES = ["Original"] + scanner.FILTERS
FILTER_LABEL = {"Original": "Normal", "Lighten": "Lighten", "Magic Color": "Magic", "Enhance": "Enhance"}
EXTENSION = {"BMP": ".bmp", "JPEG": ".jpg"}

# iOS system colours (light appearance)
BG = "#F2F2F7"
CARD = "#FFFFFF"
LABEL = "#000000"
SECONDARY = "#8E8E93"
FILL = "#E9E9EE"
FILL_HOVER = "#DCDCE1"
BLUE = "#007AFF"
BLUE_DOWN = "#0062CC"
GREEN = "#34C759"
ORANGE = "#FF9500"
RED = "#FF3B30"
TRAY = "#1C1C1E"

if sys.platform.startswith("win"):
    FONT_FAMILY = "Segoe UI"
elif sys.platform == "darwin":
    FONT_FAMILY = "SF Pro Text"
else:
    FONT_FAMILY = "Helvetica"


# ----------------------------------------------------------------- settings
def settings_path():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, APP_NAME, "settings.json")


def load_settings():
    data = {
        "folder": os.path.join(os.path.expanduser("~"), "Pictures", "Camera Link"),
        "prefix": "IMG",
        "host": "",
        "code": "",
        "resolution": "High",
        "format": "BMP",
        "a4": False,
        "autocrop": True,
        "filter": "Lighten",
    }
    try:
        with open(settings_path(), "r", encoding="utf-8") as f:
            data.update(json.load(f))
    except (OSError, ValueError):
        pass
    return data


def save_settings(data):
    try:
        os.makedirs(os.path.dirname(settings_path()), exist_ok=True)
        with open(settings_path(), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except OSError:
        pass


# ---------------------------------------------------------------- network
def local_broadcast_addrs():
    addrs = {"255.255.255.255"}
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip.startswith("127."):
                continue
            p = ip.split(".")
            if len(p) == 4:
                addrs.add(".".join(p[:3] + ["255"]))
    except OSError:
        pass
    return addrs


def discover_phones(timeout=1.8):
    """Broadcast on the LAN and collect replies from Camera Link phones."""
    found = {}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.25)
        s.bind(("", 0))
        for _ in range(2):
            for addr in local_broadcast_addrs():
                try:
                    s.sendto(b"SDCO_DISCOVER", (addr, DISCOVERY_PORT))
                except OSError:
                    pass
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, (ip, _) = s.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            parts = data.decode("utf-8", "ignore").split("|")
            if len(parts) >= 3 and parts[0] == "SDCO_HERE":
                try:
                    port = int(parts[2])
                except ValueError:
                    port = DEFAULT_PORT
                found[ip] = (parts[1], port)
    finally:
        s.close()
    return found


def parse_host(text):
    text = text.strip().replace("http://", "").rstrip("/")
    if ":" in text:
        host, port = text.rsplit(":", 1)
        try:
            return host, int(port)
        except ValueError:
            return host, DEFAULT_PORT
    return text, DEFAULT_PORT


class PhoneClient:
    def __init__(self, host, port, code):
        self.base = f"http://{host}:{port}"
        self.code = code
        self.headers = {"X-Pair-Code": code, "X-Client-Name": socket.gethostname()}

    def url(self, path, **params):
        params["code"] = self.code
        return f"{self.base}{path}?{urllib.parse.urlencode(params)}"

    def get(self, path, timeout=5, **params):
        req = urllib.request.Request(self.url(path, **params), headers=self.headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), r.headers.get("Content-Type", "")

    def open_stream(self):
        req = urllib.request.Request(self.url("/stream"), headers=self.headers)
        return urllib.request.urlopen(req, timeout=6)


def safe_folder_name(text):
    """A name that is valid as a Windows folder; empty -> a dated default."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text or "").strip().rstrip(". ")
    return text[:80] or default_session_name()


def default_session_name():
    return f"Scan_{datetime.now():%Y%m%d_%H%M}"


def jpeg_to_size(im, target, kwargs):
    """Encode as JPEG with the highest quality (40-95) that stays within ~target bytes."""
    def enc(q):
        b = io.BytesIO()
        im.save(b, "JPEG", quality=q, **kwargs)
        return b.getvalue()
    best = enc(95)
    if len(best) <= target * 1.05:
        return best
    lo, hi = 40, 95
    best = None
    while lo <= hi:
        mid = (lo + hi) // 2
        data = enc(mid)
        if len(data) <= target * 1.05:
            best, lo = data, mid + 1
        else:
            hi = mid - 1
    return best if best is not None else enc(40)


def safe_prefix(text):
    text = re.sub(r"[^A-Za-z0-9 _\-]", "", text or "").strip()
    return text or "IMG"


# --------------------------------------------------------------------- app
class App(ctk.CTk):
    def __init__(self):
        ctk.set_appearance_mode("light")
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1220x800")
        self.minsize(1000, 680)
        self.configure(fg_color=BG)
        icon = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))),
                            "app.ico")
        if sys.platform.startswith("win") and os.path.exists(icon):
            try:
                self.iconbitmap(icon)
            except Exception:
                pass

        self.settings = load_settings()
        self.ui_queue = queue.Queue()
        self.client = None
        self.session = 0
        self.connected = False
        self.connecting = False
        self.link_ok = True
        self.capturing = False
        self.found = {}
        self.thumbs = []
        self.saved_count = 0
        self.preview_size = (900, 560)
        self.frame_lock = threading.Lock()
        self.latest_frame = None
        self.frame_new = False
        self._toast_job = None
        self._preview_img = None
        self._quad_n = None        # smoothed paper outline (0..1 coordinates) for the live view
        self._quad_miss = 0
        self._frame_i = 0
        self.paper_now = False
        self._thumb_t = 0.0
        self._thumb_imgs = {}      # filter name -> PIL thumbnail (made on the stream thread)
        self._thumb_new = False
        self.filter_btns = {}
        self._raw = None           # newest decoded frame, waiting for the effects thread
        self._raw_event = threading.Event()
        self._disp_size = (900, 560)
        self._last_detect = 0.0

        self._build()
        threading.Thread(target=self._effects_loop, daemon=True).start()
        self.bind("<space>", self._key_capture)
        self.bind("<Return>", self._key_capture)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(25, self._tick)

    # ------------------------------------------------------------ helpers
    @staticmethod
    def F(size, weight="normal"):
        return ctk.CTkFont(family=FONT_FAMILY, size=size, weight=weight)

    def ui(self, fn):
        self.ui_queue.put(fn)

    def _section(self, parent, title):
        ctk.CTkLabel(parent, text=title.upper(), font=self.F(12), text_color=SECONDARY,
                     anchor="w").pack(fill="x", padx=14, pady=(18, 6))
        card = ctk.CTkFrame(parent, fg_color=CARD, corner_radius=14)
        card.pack(fill="x")
        return card

    def _field_label(self, card, text):
        ctk.CTkLabel(card, text=text, font=self.F(13), text_color=SECONDARY,
                     anchor="w").pack(fill="x", padx=16, pady=(12, 4))

    def _entry(self, card, placeholder, value=""):
        e = ctk.CTkEntry(card, placeholder_text=placeholder, height=40, corner_radius=10,
                         border_width=0, fg_color=FILL, text_color=LABEL, font=self.F(15))
        e.pack(fill="x", padx=16)
        if value:
            e.insert(0, value)
        return e

    def _button(self, parent, text, cmd, primary=True, height=44):
        return ctk.CTkButton(
            parent, text=text, command=cmd, height=height, corner_radius=height // 2,
            fg_color=BLUE if primary else FILL,
            hover_color=BLUE_DOWN if primary else FILL_HOVER,
            text_color="white" if primary else BLUE, font=self.F(15, "bold"))

    # -------------------------------------------------------------- build
    def _build(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        side = ctk.CTkScrollableFrame(self, width=330, fg_color=BG, corner_radius=0)
        side.grid(row=0, column=0, sticky="ns", padx=(20, 6), pady=(18, 0))
        main = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        main.grid(row=0, column=1, sticky="nsew", padx=(6, 20), pady=(18, 0))
        ctk.CTkLabel(self, text=COPYRIGHT, font=self.F(12), text_color=SECONDARY).grid(
            row=1, column=0, columnspan=2, pady=(8, 10))

        # --- sidebar
        ctk.CTkLabel(side, text="Camera Link", font=self.F(30, "bold"), text_color=LABEL,
                     anchor="w").pack(fill="x", padx=14)
        ctk.CTkLabel(side, text="Capture from your Android phone over Wi-Fi",
                     font=self.F(13), text_color=SECONDARY, anchor="w").pack(fill="x", padx=14)

        phone = self._section(side, "Phone")
        self.find_btn = self._button(phone, "Find Phones", self.find_phones, primary=False, height=38)
        self.find_btn.pack(fill="x", padx=16, pady=(14, 8))
        self.device_menu = ctk.CTkOptionMenu(
            phone, values=["No phones found yet"], command=self._pick_device, height=38,
            corner_radius=10, fg_color=FILL, button_color=FILL, button_hover_color=FILL_HOVER,
            text_color=LABEL, dropdown_fg_color=CARD, dropdown_text_color=LABEL,
            dropdown_hover_color=FILL, font=self.F(14), dropdown_font=self.F(14),
            dynamic_resizing=False)
        self.device_menu.pack(fill="x", padx=16)
        self._field_label(phone, "IP address (shown on the phone)")
        self.ip_entry = self._entry(phone, "e.g. 192.168.1.20", self.settings.get("host", ""))
        self._field_label(phone, "Pairing code")
        self.code_entry = self._entry(phone, "6-digit code", self.settings.get("code", ""))
        self.connect_btn = self._button(phone, "Connect", self.toggle_connect)
        self.connect_btn.pack(fill="x", padx=16, pady=16)

        save = self._section(side, "Save To")
        self.folder_label = ctk.CTkLabel(save, text=self.settings["folder"], font=self.F(13),
                                         text_color=LABEL, anchor="w", justify="left",
                                         wraplength=290)
        self.folder_label.pack(fill="x", padx=16, pady=(14, 8))
        row = ctk.CTkFrame(save, fg_color="transparent")
        row.pack(fill="x", padx=16)
        self._button(row, "Change…", self.choose_folder, primary=False, height=36).pack(
            side="left", expand=True, fill="x", padx=(0, 5))
        self._button(row, "Open Folder", self.open_folder, primary=False, height=36).pack(
            side="left", expand=True, fill="x", padx=(5, 0))
        self._field_label(save, "File name prefix")
        self.prefix_entry = self._entry(save, "IMG", self.settings.get("prefix", "IMG"))
        self.prefix_entry.bind("<KeyRelease>", lambda e: self.settings.__setitem__(
            "prefix", self.prefix_entry.get()))
        self.name_hint = ctk.CTkLabel(save, text="", font=self.F(12), text_color=SECONDARY,
                                      anchor="w")
        self.name_hint.pack(fill="x", padx=16, pady=(6, 0))
        self._field_label(save, "Session folder (new one every connection)")
        self.session_entry = self._entry(save, "Scan_YYYYMMDD_HHMM", "")
        self.session_hint = ctk.CTkLabel(save, text="Rename it any time while scanning.",
                                         font=self.F(12), text_color=SECONDARY, anchor="w")
        self.session_hint.pack(fill="x", padx=16, pady=(6, 14))
        self._update_name_hint()

        ctk.CTkLabel(side, text="Tip: press Space to capture. Photos taken with the phone's\n"
                                "own shutter button are saved here too.",
                     font=self.F(12), text_color=SECONDARY, justify="left",
                     anchor="w").pack(fill="x", padx=14, pady=(14, 20))

        # --- main column
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(1, weight=1)

        status = ctk.CTkFrame(main, fg_color=CARD, corner_radius=16, height=52)
        status.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        self.status_dot = ctk.CTkLabel(status, text="●", font=self.F(16), text_color=SECONDARY)
        self.status_dot.pack(side="left", padx=(16, 6), pady=12)
        self.status_text = ctk.CTkLabel(status, text="Not connected", font=self.F(15, "bold"),
                                        text_color=LABEL)
        self.status_text.pack(side="left")
        self.fps_label = ctk.CTkLabel(status, text="", font=self.F(13), text_color=SECONDARY)
        self.fps_label.pack(side="right", padx=16)

        camera_card = ctk.CTkFrame(main, fg_color=TRAY, corner_radius=24)
        camera_card.grid(row=1, column=0, sticky="nsew")
        camera_card.grid_columnconfigure(0, weight=1)
        camera_card.grid_rowconfigure(0, weight=1)

        self.preview = ctk.CTkFrame(camera_card, fg_color="#000000", corner_radius=20)
        self.preview.grid(row=0, column=0, sticky="nsew", padx=10, pady=(10, 0))
        self._blank = ctk.CTkImage(light_image=Image.new("RGB", (1, 1), "black"), size=(1, 1))
        self.preview_label = ctk.CTkLabel(
            self.preview, text="No live view\nConnect to your phone to begin",
            font=self.F(16), text_color=SECONDARY, image=self._blank)
        self.preview_label.place(relx=0.5, rely=0.5, anchor="center")
        self.preview.bind("<Configure>", self._preview_resized)

        self.toast = ctk.CTkLabel(self.preview, text="", font=self.F(14, "bold"),
                                  text_color="white", fg_color="#2C2C2E", corner_radius=16,
                                  height=34)

        # ---- controls in the corners of the live view
        s = self.settings
        if s.get("resolution") not in RESOLUTIONS:
            s["resolution"] = "High"
        if s.get("format") not in FORMATS:
            s["format"] = "BMP"
        if not s.get("filter_v2"):                      # older versions had other filters
            s["filter"] = "Lighten"
            s["filter_v2"] = True
        if s.get("filter") not in FILTER_CHOICES:
            s["filter"] = "Lighten"

        # top-left: image format (BMP / JPEG)
        self.fmt_seg = self._pill_segment(FORMATS, s["format"], self._format_changed)
        self.fmt_seg.place(x=14, y=14, anchor="nw")

        # top-right: photo size (Low / High)
        self.res_seg = self._pill_segment(RESOLUTIONS, s["resolution"], self._resolution_changed)
        self.res_seg.place(relx=1.0, x=-14, y=14, anchor="ne")

        # bottom-left: A4 and Auto-crop switches
        opts = ctk.CTkFrame(self.preview, fg_color="#2C2C2E", corner_radius=17)
        self.a4_var = BooleanVar(value=bool(s.get("a4")))
        self.crop_var = BooleanVar(value=bool(s.get("autocrop", True)))
        for text, var, cmd in (("A4", self.a4_var, self._a4_toggled),
                               ("Auto-crop", self.crop_var, self._autocrop_toggled)):
            ctk.CTkSwitch(opts, text=text, variable=var, command=cmd, width=40,
                          switch_width=38, switch_height=20, progress_color=GREEN,
                          fg_color="#48484A", button_color="white", button_hover_color="#F2F2F7",
                          text_color="white", font=self.F(12, "bold")).pack(
                side="left", padx=(12, 4), pady=7)
        ctk.CTkFrame(opts, width=8, height=1, fg_color="#2C2C2E").pack(side="left")
        opts.place(x=14, rely=1.0, y=-14, anchor="sw")

        # top-centre: phone flash toggle + flip camera
        cam = ctk.CTkFrame(self.preview, fg_color="#2C2C2E", corner_radius=17)
        self.flash_var = BooleanVar(value=False)
        ctk.CTkSwitch(cam, text="Flash", variable=self.flash_var, command=self._flash_toggled,
                      width=40, switch_width=38, switch_height=20, progress_color="#FFD60A",
                      fg_color="#48484A", button_color="white", button_hover_color="#F2F2F7",
                      text_color="white", font=self.F(12, "bold")).pack(
            side="left", padx=(12, 6), pady=7)
        ctk.CTkFrame(cam, width=1, height=18, fg_color="#48484A").pack(side="left", pady=8)
        ctk.CTkButton(cam, text="⟲  Flip camera", command=self.flip_camera, width=104, height=26,
                      corner_radius=13, fg_color="#2C2C2E", hover_color="#3A3A3C",
                      text_color="white", font=self.F(12, "bold")).pack(
            side="left", padx=(6, 6), pady=4)
        cam.place(relx=0.5, y=14, anchor="n")

        # bottom-right: filter thumbnails (Lighten, Magic Color, Enhance)
        flt = ctk.CTkFrame(self.preview, fg_color="#2C2C2E", corner_radius=12)
        for name in FILTER_CHOICES:
            btn = ctk.CTkButton(
                flt, text=FILTER_LABEL[name], image=self._blank, compound="top", width=46,
                height=64, corner_radius=8, fg_color="#1C1C1E", hover_color="#3A3A3C",
                border_width=2, border_color="#1C1C1E", text_color="white", text_color_disabled="white",
                font=self.F(8, "bold"), command=lambda n=name: self._filter_clicked(n))
            btn.pack(side="left", padx=(5, 0), pady=5)
            self.filter_btns[name] = btn
        ctk.CTkFrame(flt, width=5, height=1, fg_color="#2C2C2E").pack(side="left")
        flt.place(relx=1.0, x=-14, rely=1.0, y=-14, anchor="se")
        self._mark_filter()

        tray = ctk.CTkFrame(camera_card, fg_color=TRAY, height=118)
        tray.grid(row=1, column=0, sticky="ew", padx=10, pady=10)
        tray.grid_columnconfigure((0, 2), weight=1, uniform="side")
        tray.grid_columnconfigure(1, weight=0)

        self.thumb_row = ctk.CTkFrame(tray, fg_color=TRAY)
        self.thumb_row.grid(row=0, column=0, sticky="w", padx=8)
        ctk.CTkLabel(self.thumb_row, text="Recent photos appear here", font=self.F(12),
                     text_color=SECONDARY).pack(side="left")

        ring = ctk.CTkFrame(tray, width=82, height=82, corner_radius=41, fg_color="white")
        ring.grid(row=0, column=1, pady=14)
        ring.grid_propagate(False)
        self.shutter = ctk.CTkButton(ring, text="", width=66, height=66, corner_radius=33,
                                     fg_color="white", hover_color="#E5E5EA", border_width=3,
                                     border_color=TRAY, command=self.capture)
        self.shutter.place(relx=0.5, rely=0.5, anchor="center")

        info = ctk.CTkFrame(tray, fg_color=TRAY)
        info.grid(row=0, column=2, sticky="e", padx=12)
        self.count_label = ctk.CTkLabel(info, text="0 saved", font=self.F(17, "bold"),
                                        text_color="white", anchor="e")
        self.count_label.pack(fill="x")
        self.last_label = ctk.CTkLabel(info, text="PHOTO", font=self.F(12, "bold"),
                                       text_color="#FFD60A", anchor="e")
        self.last_label.pack(fill="x")

    # ---------------------------------------------------------- UI loop
    def _tick(self):
        while True:
            try:
                fn = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as exc:  # keep the UI alive
                print("UI error:", exc)
        img = None
        with self.frame_lock:
            if self.frame_new:
                img, self.frame_new = self.latest_frame, False
        if img is not None and self.connected:
            pil, size = img
            self._preview_img = ctk.CTkImage(light_image=pil, size=size)
            self.preview_label.configure(image=self._preview_img, text="")
        if self._thumb_new:
            with self.frame_lock:
                thumbs, self._thumb_new = dict(self._thumb_imgs), False
            for name, pil in thumbs.items():
                btn = self.filter_btns.get(name)
                if btn is not None:
                    ci = ctk.CTkImage(light_image=pil, size=pil.size)
                    btn.configure(image=ci)
                    btn.image_ref = ci
        self.after(25, self._tick)

    def _preview_resized(self, event):
        self.preview_size = (max(50, event.width - 8), max(50, event.height - 8))

    def show_toast(self, text, ms=2400):
        self.toast.configure(text=f"   {text}   ")
        self.toast.place(relx=0.5, y=62, anchor="n")
        self.toast.lift()
        if self._toast_job:
            self.after_cancel(self._toast_job)
        self._toast_job = self.after(ms, self.toast.place_forget)

    def _set_status(self, text, color):
        self.status_text.configure(text=text)
        self.status_dot.configure(text_color=color)

    def _key_capture(self, _event):
        w = self.focus_get()
        if w is not None and w.winfo_class() in ("Entry", "TEntry"):
            return
        self.capture()

    # --------------------------------------------------------- discovery
    def find_phones(self):
        self.find_btn.configure(state="disabled", text="Searching…")

        def work():
            try:
                found = discover_phones()
            except OSError:
                found = {}
            self.ui(lambda: self._found(found))
        threading.Thread(target=work, daemon=True).start()

    def _found(self, found):
        self.find_btn.configure(state="normal", text="Find Phones")
        self.found = {f"{name}  ({ip})": (ip, port) for ip, (name, port) in found.items()}
        if not self.found:
            self.device_menu.configure(values=["No phones found yet"])
            self.device_menu.set("No phones found yet")
            self.show_toast("No phones found - type the IP shown on the phone")
            return
        labels = list(self.found)
        self.device_menu.configure(values=labels)
        self.device_menu.set(labels[0])
        self._pick_device(labels[0])
        self.show_toast(f"Found {len(labels)} phone(s)")

    def _pick_device(self, label):
        if label not in self.found:
            return
        ip, port = self.found[label]
        self.ip_entry.delete(0, "end")
        self.ip_entry.insert(0, ip if port == DEFAULT_PORT else f"{ip}:{port}")
        self.code_entry.focus_set()

    # -------------------------------------------------------- connection
    def toggle_connect(self):
        if self.connected or self.connecting:
            self.disconnect()
            return
        host_text = self.ip_entry.get().strip()
        code = self.code_entry.get().strip().replace(" ", "")
        if not host_text:
            self.show_toast("Enter the phone's IP address")
            return
        if not code:
            self.show_toast("Enter the pairing code shown on the phone")
            return
        host, port = parse_host(host_text)
        self.session += 1
        sid = self.session
        self.connecting = True
        self._set_status("Connecting…", ORANGE)
        self.connect_btn.configure(text="Cancel", fg_color=FILL, text_color=RED,
                                   hover_color=FILL_HOVER)

        def work():
            client = PhoneClient(host, port, code)
            try:
                _, body, _ = client.get("/pair", timeout=5)
                info = json.loads(body.decode("utf-8") or "{}")
            except urllib.error.HTTPError as e:
                msg = "Wrong pairing code" if e.code == 403 else f"Phone error ({e.code})"
                self.ui(lambda: self._connect_failed(sid, msg))
                return
            except Exception:
                self.ui(lambda: self._connect_failed(
                    sid, "Phone not reachable - same Wi-Fi? App open?"))
                return
            self.ui(lambda: self._on_connected(sid, client, info.get("name", "Android phone"),
                                               host_text, code))
        threading.Thread(target=work, daemon=True).start()

    def _connect_failed(self, sid, msg):
        if sid != self.session:
            return
        self.connecting = False
        self._set_status("Not connected", SECONDARY)
        self._reset_connect_btn()
        self.show_toast(msg, 3500)

    def _reset_connect_btn(self):
        self.connect_btn.configure(text="Connect", fg_color=BLUE, text_color="white",
                                   hover_color=BLUE_DOWN)

    def _on_connected(self, sid, client, name, host_text, code):
        if sid != self.session:
            return
        self.connecting = False
        self.connected = True
        self.link_ok = True
        self.client = client
        self.phone_name = name
        self.settings["host"] = host_text
        self.settings["code"] = code
        save_settings(self.settings)
        self._set_status(f"Connected · {name}", GREEN)
        self.connect_btn.configure(text="Disconnect", fg_color=FILL, text_color=RED,
                                   hover_color=FILL_HOVER)
        self.preview_label.configure(text="Starting live view…")
        self._new_session_folder()
        self.show_toast(f"Connected to {name}")
        threading.Thread(target=self._stream_loop, args=(sid, client), daemon=True).start()
        threading.Thread(target=self._poll_loop, args=(sid, client), daemon=True).start()

    def disconnect(self, message=None):
        self.session += 1
        self.connected = False
        self.connecting = False
        self.client = None
        self._set_status("Not connected", SECONDARY)
        self.fps_label.configure(text="")
        self._reset_connect_btn()
        self.preview_label.configure(image=self._blank,
                                     text="No live view\nConnect to your phone to begin")
        if message:
            self.show_toast(message, 3500)

    # ----------------------------------------------------------- streams
    def _stream_loop(self, sid, client):
        while self.session == sid:
            try:
                with client.open_stream() as r:
                    buf = b""
                    latest = None
                    frames, t0 = 0, time.time()
                    while self.session == sid:
                        chunk = r.read1(65536)
                        if not chunk:
                            break
                        buf += chunk
                        while True:
                            head_end = buf.find(b"\r\n\r\n")
                            if head_end < 0:
                                break
                            m = re.search(rb"Content-Length:\s*(\d+)", buf[:head_end], re.I)
                            if not m:
                                buf = buf[head_end + 4:]
                                continue
                            n, start = int(m.group(1)), head_end + 4
                            if len(buf) < start + n:
                                break
                            latest = buf[start:start + n]
                            buf = buf[start + n:]
                            frames += 1
                        if latest is not None:
                            self._on_frame(latest)      # only the newest frame is processed
                            latest = None
                        if len(buf) > 8_000_000:
                            buf = b""
                        now = time.time()
                        if now - t0 >= 1.0:
                            fps = frames / (now - t0)
                            frames, t0 = 0, now
                            found = self.paper_now and self.settings.get("autocrop", True)
                            label = f"{'Paper detected · ' if found else ''}{fps:.0f} fps"
                            self.ui(lambda t=label: self.fps_label.configure(text=t))
            except Exception:
                pass
            if self.session == sid:
                time.sleep(1.0)

    def _on_frame(self, jpg):
        """Stream thread: decode only. Heavy effects run on another thread, so the
        stream is always read at full speed and the picture never falls behind."""
        try:
            im = Image.open(io.BytesIO(jpg))
            im.draft("RGB", (self.preview_size[0] * 2, self.preview_size[1] * 2))  # fast JPEG decode
            im = im.convert("RGB")
        except Exception:
            return
        w, h = self.preview_size
        scale = min(w / im.width, h / im.height)
        if scale <= 0:
            return
        size = (max(1, int(im.width * scale)), max(1, int(im.height * scale)))
        im = im.resize(size, Image.BILINEAR)
        with self.frame_lock:
            self._raw = im
        self._raw_event.set()

    def _effects_loop(self):
        while True:
            self._raw_event.wait(1.0)
            self._raw_event.clear()
            with self.frame_lock:
                im, self._raw = self._raw, None
            if im is None:
                continue
            size = im.size
            try:
                out = self._preview_effects(im)
            except Exception:
                out = im                                # never let an effect break the live view
            with self.frame_lock:
                self.latest_frame = (out, size)
                self.frame_new = True

    def _poll_loop(self, sid, client):
        """Fetch photos taken with the phone's own shutter, and watch the link."""
        fails = 0
        while self.session == sid:
            got = False
            try:
                status, body, _ = client.get("/pending", timeout=8)
                if fails >= 3:
                    self.ui(lambda: self._link_restored(sid))
                fails = 0
                if status == 200 and body:
                    self._save_photo(body, "phone")
                    got = True
            except urllib.error.HTTPError as e:
                if e.code == 403:
                    self.ui(lambda: self.disconnect("Pairing code changed on the phone")
                            if sid == self.session else None)
                    return
                fails += 1
            except Exception:
                fails += 1
            if fails == 3:
                self.ui(lambda: self._link_lost(sid))
            if not got:
                time.sleep(1.0)

    def _link_lost(self, sid):
        if sid == self.session:
            self.link_ok = False
            self._set_status("Reconnecting…", ORANGE)

    def _link_restored(self, sid):
        if sid == self.session:
            self.link_ok = True
            self._set_status(f"Connected · {self.phone_name}", GREEN)

    # ----------------------------------------------------------- capture
    def capture(self):
        if not self.connected or self.client is None:
            self.show_toast("Connect to your phone first")
            return
        if self.capturing:
            return
        self.capturing = True
        self.preview.configure(fg_color="white")
        self.after(120, lambda: self.preview.configure(fg_color="#000000"))
        self.show_toast("Capturing…")
        client = self.client

        def work():
            try:
                status, body, _ = client.get("/capture", timeout=30)
                if status == 200 and body:
                    self._save_photo(body, "desktop")
                else:
                    self.ui(lambda: self.show_toast("Capture failed"))
            except Exception:
                self.ui(lambda: self.show_toast("Capture failed - check the connection"))
            finally:
                self.ui(lambda: setattr(self, "capturing", False))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------- corner controls
    def _pill_segment(self, values, current, command):
        seg = ctk.CTkSegmentedButton(
            self.preview, values=list(values), command=command, height=30, corner_radius=15,
            border_width=2, fg_color="#2C2C2E", selected_color="#FFD60A",
            selected_hover_color="#FFD60A", unselected_color="#2C2C2E",
            unselected_hover_color="#3A3A3C", text_color="white", font=self.F(12, "bold"))
        seg.set(current)
        self._color_seg(seg, current)
        return seg

    @staticmethod
    def _color_seg(seg, selected):
        # black text on the yellow selected pill, white on the others
        try:
            for name, btn in seg._buttons_dict.items():
                btn.configure(text_color="black" if name == selected else "white")
        except Exception:
            pass

    def _res_hint(self, value):
        return A4_HINT[value] if self.settings.get("a4") else RES_HINT[value]

    def _update_name_hint(self):
        ext = EXTENSION.get(self.settings.get("format"), ".bmp")
        self.name_hint.configure(text=f"Saved as PREFIX_YYYYMMDD_HHMMSS{ext}")

    def _format_changed(self, value):
        self.settings["format"] = value
        save_settings(self.settings)
        self._color_seg(self.fmt_seg, value)
        self._update_name_hint()
        if value == "BMP":
            self.show_toast("Format: BMP · Low ≈ 5 MB, High ≈ 8 MB", 3200)
        else:
            self.show_toast("Format: JPEG · Low ≈ 3.5 MB, High ≈ 5 MB", 3200)

    def _resolution_changed(self, value):
        self.settings["resolution"] = value
        save_settings(self.settings)
        self._color_seg(self.res_seg, value)
        fmt = self.settings.get("format", "BMP")
        mb = SIZE_MB[(fmt, value)]
        if fmt == "BMP":
            self.show_toast(f"Photo size: {value} · BMP ≈ {mb:g} MB")
        else:
            self.show_toast(f"Photo size: {value} · {self._res_hint(value)} · ≈ {mb:g} MB", 3200)

    def _a4_toggled(self):
        self.settings["a4"] = bool(self.a4_var.get())
        save_settings(self.settings)
        if self.settings["a4"]:
            self.show_toast(f"A4 on · Low {A4_HINT['Low']}, High {A4_HINT['High']}", 3600)
        else:
            self.show_toast("A4 off · normal photo size")

    def _autocrop_toggled(self):
        self.settings["autocrop"] = bool(self.crop_var.get())
        save_settings(self.settings)
        if not self.settings["autocrop"]:
            self._quad_n = None
            self.paper_now = False
        self.show_toast("Auto-crop " + ("on · paper border is detected" if self.settings["autocrop"]
                                        else "off · whole photo is kept"))

    def _filter_clicked(self, name):
        # tapping the selected filter again goes back to Normal
        self.settings["filter"] = "Original" if self.settings.get("filter") == name else name
        save_settings(self.settings)
        self._mark_filter()
        flt = self.settings["filter"]
        self.show_toast("Normal view · no filter" if flt == "Original" else f"Filter: {flt}")

    def _mark_filter(self):
        cur = self.settings.get("filter", "Original")
        for name, btn in self.filter_btns.items():
            btn.configure(border_color="#FFD60A" if name == cur else "#1C1C1E")

    # ------------------------------------------------- live view effects
    def _smooth_quad(self, q, w, h):
        dims = np.array([w, h], np.float32)
        if q is not None:
            qn = q / dims
            if self._quad_n is not None and np.abs(self._quad_n - qn).max() < 0.15:
                self._quad_n = self._quad_n * 0.5 + qn * 0.5       # steady outline
            else:
                self._quad_n = qn
            self._quad_miss = 0
        else:
            self._quad_miss += 1
            if self._quad_miss > 6:
                self._quad_n = None
        return None if self._quad_n is None else self._quad_n * dims

    def _make_thumbs(self, arr, quad):
        """Small previews (Normal + the three filters) of the cropped page, ~2x a second."""
        now = time.time()
        if now - self._thumb_t < 0.5:
            return
        self._thumb_t = now
        try:
            tw, th = 30, 40
            if quad is not None:
                rw, rh = scanner.rectified_size(quad)
                k = 120.0 / max(rw, rh)
                base = scanner.warp(arr, quad, max(8, int(rw * k)), max(8, int(rh * k)))
            else:
                base = arr
            base = scanner.fit_on_canvas(base, tw * 3, th * 3)
            out = {}
            for name in FILTER_CHOICES:
                f = scanner.apply_filter(base, name)
                out[name] = Image.fromarray(f).resize((tw, th), Image.LANCZOS)
            with self.frame_lock:
                self._thumb_imgs = out
                self._thumb_new = True
        except Exception:
            pass

    def _preview_effects(self, im):
        """Filter + green paper outline for the live view. Works on a reduced copy
        (at most 640 px wide) so it stays fast; the screen scales it back up."""
        flt = self.settings.get("filter", "Original")
        border = bool(self.settings.get("autocrop", True))
        if im.width > 640:
            im = im.resize((640, max(1, round(im.height * 640 / im.width))), Image.BILINEAR)
        arr = np.array(im)
        fw, fh = arr.shape[1], arr.shape[0]
        quad = None
        if border:
            now = time.time()
            if now - self._last_detect > 0.2 or self._quad_n is None:   # detect ~5x a second
                self._last_detect = now
                quad = self._smooth_quad(scanner.find_paper(arr, work=320), fw, fh)
            elif self._quad_n is not None:
                quad = self._quad_n * np.array([fw, fh], np.float32)
            self.paper_now = quad is not None
        self._make_thumbs(arr, quad)
        if flt == "Original" and quad is None:
            return im
        if flt != "Original":
            arr = scanner.apply_filter(arr, flt)
        out = Image.fromarray(arr)
        if quad is not None:
            pts = [(float(x), float(y)) for x, y in quad]
            green = (52, 199, 89)
            ov = Image.new("RGBA", out.size, (0, 0, 0, 0))
            d = ImageDraw.Draw(ov)
            d.polygon(pts, fill=green + (46,))
            d.line(pts + [pts[0]], fill=green + (255,), width=2, joint="curve")
            for x, y in pts:
                d.ellipse([x - 5, y - 5, x + 5, y + 5], fill=(255, 255, 255, 255),
                          outline=green + (255,), width=2)
            out = Image.alpha_composite(out.convert("RGBA"), ov).convert("RGB")
        return out

    # ------------------------------------------------------- saving
    def _save_photo(self, data, source):
        s = self.settings
        fmt = s.get("format") if s.get("format") in FORMATS else "BMP"
        opts = dict(autocrop=bool(s.get("autocrop", True)), a4=bool(s.get("a4")),
                    filt=s.get("filter", "Original"), size=s.get("resolution", "High"),
                    fmt=fmt)
        if opts["filt"] != "Original" or opts["a4"] or opts["autocrop"]:
            self.ui(lambda: self.show_toast("Processing photo…", 5000))

        note = ""
        exif = None
        try:
            src = Image.open(io.BytesIO(data))
            exif = src.getexif()
            rgb = np.array(ImageOps.exif_transpose(src).convert("RGB"))
            out, info = scanner.process_photo(rgb, **opts)
            im = Image.fromarray(out)
            if opts["autocrop"] or opts["a4"]:
                note = "paper cropped" if info["paper"] else "paper not found"
        except Exception:
            # could not process: keep the phone's original picture untouched
            try:
                im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
                note = "saved without processing"
            except Exception:
                self.ui(lambda: self.show_toast("Could not read the photo from the phone", 4000))
                return

        folder = self.session_dir()
        ext = EXTENSION[fmt]
        try:
            os.makedirs(folder, exist_ok=True)
            base = f"{safe_prefix(s.get('prefix'))}_{datetime.now():%Y%m%d_%H%M%S}"
            path = os.path.join(folder, base + ext)
            i = 2
            while os.path.exists(path):
                path = os.path.join(folder, f"{base}_{i}{ext}")
                i += 1
            if fmt == "BMP":
                im.save(path, "BMP")
            else:
                kwargs = dict(subsampling=0)
                if exif:
                    try:
                        exif[274] = 1                      # pixels are already upright
                        kwargs["exif"] = exif.tobytes()
                    except Exception:
                        pass
                data_out = jpeg_to_size(im, SIZE_MB[("JPEG", opts["size"])] * 1e6, kwargs)
                with open(path, "wb") as f:
                    f.write(data_out)
        except OSError as e:
            msg = e.strerror or str(e)
            self.ui(lambda: self.show_toast(f"Could not save: {msg}", 4000))
            return
        try:
            note = (note + ", " if note else "") + f"{os.path.getsize(path) / 1e6:.1f} MB"
        except OSError:
            pass
        thumb = ImageOps.fit(im, (128, 128))
        self.ui(lambda: self._photo_saved(path, thumb, source, note))

    def _photo_saved(self, path, thumb, source, note=""):
        self.saved_count += 1
        self.count_label.configure(text=f"{self.saved_count} saved")
        self.last_label.configure(text=os.path.basename(path))
        extra = ", ".join(x for x in ("from phone shutter" if source == "phone" else "", note) if x)
        self.show_toast(f"Saved {os.path.basename(path)}" + (f" · {extra}" if extra else ""), 3200)
        if not self.thumbs:
            for child in self.thumb_row.winfo_children():
                child.destroy()
        img = ctk.CTkImage(light_image=thumb, size=(58, 58))
        btn = ctk.CTkButton(self.thumb_row, image=img, text="", width=62, height=62,
                            corner_radius=12, fg_color="#2C2C2E", hover_color="#3A3A3C",
                            command=lambda p=path: self._open_path(p))
        btn.image_ref = img
        btn.pack(side="left", padx=4)
        self.thumbs.append(btn)
        if len(self.thumbs) > 4:
            self.thumbs.pop(0).destroy()

    # ---------------------------------------------------------- controls
    def _flash_toggled(self):
        if not self.connected:
            self.flash_var.set(False)
        self._control(flash="on" if self.flash_var.get() else "off")

    def flip_camera(self):
        self._control(lens="toggle")

    def _control(self, **params):
        client = self.client
        if not self.connected or client is None:
            self.show_toast("Connect to your phone first")
            return

        def work():
            try:
                client.get("/control", timeout=5, **params)
            except Exception:
                self.ui(lambda: self.show_toast("Phone did not respond"))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ folder
    def choose_folder(self):
        folder = filedialog.askdirectory(initialdir=self.settings["folder"],
                                         title="Choose where photos are saved")
        if folder:
            self.settings["folder"] = os.path.normpath(folder)
            self.folder_label.configure(text=self.settings["folder"])
            save_settings(self.settings)

    def session_dir(self):
        """<save folder>/<session folder name typed in the sidebar> (name is read at save time)."""
        name = safe_folder_name(self.session_entry.get())
        path = os.path.join(self.settings["folder"], name)
        os.makedirs(path, exist_ok=True)
        return path

    def _new_session_folder(self):
        """Every connection starts a fresh folder; the name can be changed while scanning."""
        self.session_entry.delete(0, "end")
        self.session_entry.insert(0, default_session_name())
        self.saved_count = 0
        self.count_label.configure(text="0 saved")
        try:
            self.session_dir()
        except OSError:
            pass

    def open_folder(self):
        try:
            path = self.session_dir() if self.connected else self.settings["folder"]
            os.makedirs(path, exist_ok=True)
        except OSError:
            path = self.settings["folder"]
        self._open_path(path)

    @staticmethod
    def _open_path(path):
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # noqa
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except OSError:
            pass

    def _on_close(self):
        self.session += 1
        self.settings["prefix"] = self.prefix_entry.get()
        save_settings(self.settings)
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
