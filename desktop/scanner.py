"""
Scanner engine for SDCO Camera Link:
  * automatic paper border detection
  * perspective correction (crop + straighten), optionally onto an A4 page
  * CamScanner-style filters (Lighten, Magic Color, ...)

All images are numpy uint8 arrays in RGB order, shape (height, width, 3).

Copyrights: Arif SDCO SDC Bannu
"""
import cv2
import numpy as np

# A4 portrait (width, height) in pixels: Low = 150 dpi, High = 300 dpi
A4_PIXELS = {"Low": (1240, 1754), "High": (2480, 3508)}
# Longest side when A4 is off (photos are only ever shrunk, never enlarged)
LIMITS = {"Low": 2048, "High": 4080}

FILTERS = ["Original", "Lighten", "Magic Color", "Enhance", "Gray", "Black & White", "No Shadow"]


# ------------------------------------------------------------ geometry
def order_points(pts):
    """Return 4 points ordered top-left, top-right, bottom-right, bottom-left."""
    pts = np.asarray(pts, np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)],
                     pts[np.argmax(s)], pts[np.argmax(d)]], np.float32)


def _angles_ok(q, lo=50.0, hi=130.0):
    for i in range(4):
        a = q[i - 1] - q[i]
        b = q[(i + 1) % 4] - q[i]
        cosang = float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))
        ang = np.degrees(np.arccos(np.clip(cosang, -1.0, 1.0)))
        if not lo <= ang <= hi:
            return False
    return True


def find_paper(rgb, min_frac=0.10, max_frac=0.97):
    """Find the biggest sheet-of-paper-like quadrilateral.

    Returns 4 float32 (x, y) points (top-left, top-right, bottom-right, bottom-left)
    in the pixel coordinates of `rgb`, or None when no paper is found.
    """
    h, w = rgb.shape[:2]
    scale = 480.0 / max(h, w) if max(h, w) > 480 else 1.0
    small = cv2.resize(rgb, (max(1, int(w * scale)), max(1, int(h * scale))),
                       interpolation=cv2.INTER_AREA) if scale < 1 else rgb
    sh, sw = small.shape[:2]
    img_area = float(sh * sw)

    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_RGB2GRAY), (5, 5), 0)

    masks = []
    # (1) the paper is usually brighter than what is under it
    _, bright = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    k = max(3, int(max(sh, sw) / 60)) | 1
    kernel = np.ones((k, k), np.uint8)
    bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, kernel)
    bright = cv2.morphologyEx(bright, cv2.MORPH_OPEN, kernel)
    masks.append(bright)
    # (2) outline of the sheet from its edges (works on light desks as well)
    edges = cv2.Canny(gray, 25, 75)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2)
    k2 = max(5, int(max(sh, sw) / 50)) | 1
    # closing joins gaps where the sheet edge is faint (e.g. shadowed side)
    masks.append(cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((k2, k2), np.uint8)))

    best, best_score = None, 0.0
    for mask in masks:
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours, key=cv2.contourArea, reverse=True)[:6]:
            if cv2.contourArea(c) < min_frac * img_area:
                continue
            hull = cv2.convexHull(c)
            peri = cv2.arcLength(hull, True)
            quad = None
            for eps in (0.02, 0.03, 0.045, 0.07):
                approx = cv2.approxPolyDP(hull, eps * peri, True)
                if len(approx) == 4:
                    quad = approx.reshape(4, 2).astype(np.float32)
                    break
            if quad is None:
                continue
            quad = order_points(quad)
            frac = cv2.contourArea(quad) / img_area
            if not (min_frac <= frac <= max_frac) or not _angles_ok(quad):
                continue
            if frac > best_score:
                best, best_score = quad, frac
    if best is None:
        return None
    return (best / scale).astype(np.float32)


def rectified_size(quad):
    q = order_points(quad)
    w = max(np.linalg.norm(q[1] - q[0]), np.linalg.norm(q[2] - q[3]))
    h = max(np.linalg.norm(q[3] - q[0]), np.linalg.norm(q[2] - q[1]))
    return max(1, int(round(w))), max(1, int(round(h)))


def warp(rgb, quad, out_w, out_h, inset=0.022):
    """Straighten the quadrilateral into an out_w x out_h picture."""
    q = order_points(quad)
    centre = q.mean(axis=0)
    q = centre + (q - centre) * (1.0 - inset)          # trim the dark edge fringe
    dst = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], np.float32)
    m = cv2.getPerspectiveTransform(q, dst)
    return cv2.warpPerspective(rgb, m, (out_w, out_h), flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_REPLICATE)


def fit_on_canvas(rgb, out_w, out_h):
    """Place the whole picture on a white canvas, keeping its shape (nothing is cut off)."""
    h, w = rgb.shape[:2]
    s = min(out_w / w, out_h / h)
    nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
    resized = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
    canvas = np.full((out_h, out_w, 3), 255, np.uint8)
    x, y = (out_w - nw) // 2, (out_h - nh) // 2
    canvas[y:y + nh, x:x + nw] = resized
    return canvas


def shrink_to(rgb, limit):
    h, w = rgb.shape[:2]
    s = limit / float(max(h, w))
    if s >= 1.0:
        return rgb
    return cv2.resize(rgb, (max(1, int(round(w * s))), max(1, int(round(h * s)))),
                      interpolation=cv2.INTER_AREA)


# ------------------------------------------------------------- filters
def _background(rgb):
    """Estimate the lighting/paper colour without the ink (used to remove shadows)."""
    h, w = rgb.shape[:2]
    s = 256.0 / max(h, w) if max(h, w) > 256 else 1.0
    small = cv2.resize(rgb, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
    side = max(small.shape[:2])
    k = max(3, int(round(side / 16))) | 1
    bg = cv2.morphologyEx(small, cv2.MORPH_CLOSE,
                          cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    bg = cv2.GaussianBlur(bg, (0, 0), max(1.0, side / 30.0))
    return cv2.resize(bg, (w, h), interpolation=cv2.INTER_LINEAR)


def _no_shadow(rgb):
    bg = _background(rgb).astype(np.float32) + 1.0
    return np.clip(rgb.astype(np.float32) / bg * 255.0, 0, 255).astype(np.uint8)


def _clahe_l(rgb, clip):
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
    lab[..., 0] = cv2.createCLAHE(clipLimit=clip, tileGridSize=(8, 8)).apply(lab[..., 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)


def _stretch(rgb, lo_pct=1.0, hi_pct=99.5):
    sample = rgb[::6, ::6]
    lo, hi = np.percentile(sample, [lo_pct, hi_pct])
    if hi - lo < 20:
        return rgb
    return np.clip((rgb.astype(np.float32) - lo) * (255.0 / (hi - lo)), 0, 255).astype(np.uint8)


def _saturate(rgb, factor):
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV).astype(np.float32)
    hsv[..., 1] = np.clip(hsv[..., 1] * factor, 0, 255)
    return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2RGB)


def filter_lighten(rgb):
    """Brighter, cleaner pages with the colours kept (CamScanner's 'Lighten')."""
    even = cv2.addWeighted(rgb, 0.5, _no_shadow(rgb), 0.5, 0)       # soften uneven light
    out = _clahe_l(even, 1.6).astype(np.float32) / 255.0
    out = np.power(out, 0.72)                                        # lift shadows and mid-tones
    out = np.clip((out - 0.5) * 1.08 + 0.5 + 0.04, 0.0, 1.0)
    return _saturate((out * 255).astype(np.uint8), 1.1)


def filter_magic(rgb):
    return _saturate(_stretch(_no_shadow(rgb)), 1.3)


def filter_enhance(rgb):
    base = _clahe_l(rgb, 2.2)
    blur = cv2.GaussianBlur(base, (0, 0), 1.4)
    return cv2.addWeighted(base, 1.6, blur, -0.6, 0)


def filter_gray(rgb):
    g = cv2.cvtColor(_stretch(_no_shadow(rgb)), cv2.COLOR_RGB2GRAY)
    return cv2.cvtColor(g, cv2.COLOR_GRAY2RGB)


def filter_bw(rgb):
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    block = max(15, int(max(g.shape) / 40)) | 1
    bw = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 12)
    bw = cv2.medianBlur(bw, 3)
    return cv2.cvtColor(bw, cv2.COLOR_GRAY2RGB)


def apply_filter(rgb, name):
    fn = {
        "Lighten": filter_lighten,
        "Magic Color": filter_magic,
        "Enhance": filter_enhance,
        "Gray": filter_gray,
        "Black & White": filter_bw,
        "No Shadow": _no_shadow,
    }.get(name)
    return rgb if fn is None else fn(rgb)


# ------------------------------------------------------------ pipeline
def process_photo(rgb, autocrop=True, a4=False, filt="Original", size="High"):
    """Full pipeline for a captured photo. Returns (rgb_image, info_dict)."""
    info = {"paper": False, "a4": bool(a4)}
    quad = find_paper(rgb) if autocrop else None
    if quad is not None:
        info["paper"] = True
        rw, rh = rectified_size(quad)
        if a4:
            pw, ph = A4_PIXELS[size]
            out_w, out_h = (ph, pw) if rw > rh else (pw, ph)       # landscape sheet stays landscape
        else:
            out_w, out_h = rw, rh
            s = min(1.0, LIMITS[size] / float(max(rw, rh)))
            out_w, out_h = max(1, int(round(rw * s))), max(1, int(round(rh * s)))
        out = warp(rgb, quad, out_w, out_h)
    elif a4:
        pw, ph = A4_PIXELS[size]
        h, w = rgb.shape[:2]
        out = fit_on_canvas(rgb, *((ph, pw) if w > h else (pw, ph)))
    else:
        out = shrink_to(rgb, LIMITS[size])
    return apply_filter(out, filt), info
