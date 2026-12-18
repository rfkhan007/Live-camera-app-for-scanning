"""
Scanner engine for SDCO Camera Link:
  * intelligent paper border detection (several cues, scored candidates, line-fitted corners)
  * perspective correction (crop + straighten), optionally onto an A4 page
  * CamScanner-style filters: Lighten, Magic Color, Enhance
  * size limiting (BMP files are kept near 5 MB / 8 MB)

All images are numpy uint8 arrays in RGB order, shape (height, width, 3).

Copyrights: Arif SDCO SDC Bannu
"""
import math

import cv2
import numpy as np

# A4 portrait (width, height) in pixels: Low = 150 dpi, High = 300 dpi (JPEG)
A4_PIXELS = {"Low": (1240, 1754), "High": (2480, 3508)}
# Longest side when A4 is off (photos are only ever shrunk, never enlarged) (JPEG)
LIMITS = {"Low": 2048, "High": 4080}
# BMP is uncompressed (3 bytes per pixel), so its size is capped by lowering the resolution.
BMP_TARGET_BYTES = {"Low": 5_000_000, "High": 8_000_000}
# JPEG keeps the Low/High resolution; its quality is tuned to land near these sizes.
JPEG_TARGET_BYTES = {"Low": 3_500_000, "High": 5_000_000}

FILTERS = ["Lighten", "Magic Color", "Enhance"]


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


def rectified_size(quad):
    q = order_points(quad)
    w = max(np.linalg.norm(q[1] - q[0]), np.linalg.norm(q[2] - q[3]))
    h = max(np.linalg.norm(q[3] - q[0]), np.linalg.norm(q[2] - q[1]))
    return max(1, int(round(w))), max(1, int(round(h)))


# -------------------------------------------------- paper detection
def _edge_map(small):
    """Edges of all three colour channels (catches colour-only boundaries too)."""
    edges = np.zeros(small.shape[:2], np.uint8)
    for ch in range(3):
        c = cv2.GaussianBlur(small[..., ch], (5, 5), 0)
        edges |= cv2.Canny(c, 30, 90)
    return edges


def _candidate_masks(small, gray, edges):
    """Several different 'what could be paper' masks. A wrong mask is harmless:
    every candidate is scored afterwards and the best one wins."""
    sh, sw = gray.shape
    side = max(sh, sw)
    k = max(3, int(side / 70)) | 1
    kern = np.ones((k, k), np.uint8)
    masks = []

    # 1) brighter than its surroundings (both polarities, Otsu)
    _, m = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    masks += [m, 255 - m]

    # 2) "whiteness": paper keeps all of R, G and B high, coloured surfaces do not
    whiteness = cv2.GaussianBlur(small.min(axis=2), (5, 5), 0)
    _, m = cv2.threshold(whiteness, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    masks.append(m)

    # 3) low colour saturation and not dark
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    sat, val = hsv[..., 1], hsv[..., 2]
    masks.append(((sat < 60) & (val > np.percentile(val, 40))).astype(np.uint8) * 255)

    # 4) locally brighter than the wider neighbourhood (light paper on a light desk)
    bg = cv2.GaussianBlur(gray, (0, 0), side / 8.0)
    masks.append(((gray.astype(np.int16) - bg.astype(np.int16)) > 4).astype(np.uint8) * 255)

    # 5) regions completely enclosed by edges (the sheet's outline closes around it)
    ec = cv2.dilate(edges, np.ones((3, 3), np.uint8))
    ec = cv2.morphologyEx(ec, cv2.MORPH_CLOSE, kern)
    n, lab = cv2.connectedComponents(255 - ec, connectivity=4)
    border = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
    keep = np.ones(n, np.uint8)
    keep[border] = 0
    keep[0] = 0
    enclosed = keep[lab] * 255
    union = cv2.bitwise_or(cv2.dilate(enclosed.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=2), ec)
    cs, _ = cv2.findContours(union, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(union)
    cv2.drawContours(filled, cs, -1, 255, -1)                # fill the holes (text, photos, ink)
    masks.append(filled)

    out = []
    for m in masks:
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, kern)
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, kern)
        out.append(m)
    return out


def _refine_quad(quad, contour_pts, tol):
    """Replace the corners by the intersections of lines fitted to the contour along
    each side. This is exact even when the sheet has rounded or curled corners."""
    lines = []
    for i in range(4):
        a, b = quad[i], quad[(i + 1) % 4]
        ab = b - a
        length = float(np.linalg.norm(ab))
        if length < 10:
            return quad
        u = ab / length
        nrm = np.array([-u[1], u[0]])
        rel = contour_pts - a
        along, dist = rel @ u, np.abs(rel @ nrm)
        sel = (along > 0.12 * length) & (along < 0.88 * length) & (dist < tol)
        if int(sel.sum()) < 8:
            return quad
        vx, vy, x0, y0 = cv2.fitLine(contour_pts[sel].astype(np.float32),
                                     cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
        lines.append((np.array([x0, y0]), np.array([vx, vy])))
    out = []
    for i in range(4):
        p1, d1 = lines[i - 1]
        p2, d2 = lines[i]
        mat = np.array([d1, -d2]).T
        if abs(np.linalg.det(mat)) < 1e-3:
            return quad
        t = np.linalg.solve(mat, p2 - p1)
        out.append(p1 + d1 * t[0])
    out = np.array(out, np.float32)
    if np.max(np.linalg.norm(out - quad, axis=1)) > tol * 3:
        return quad
    return out


def _contour_to_quad(c, diag):
    hull = cv2.convexHull(c)
    peri = cv2.arcLength(hull, True)
    quad = None
    for eps in (0.012, 0.02, 0.03, 0.045, 0.07, 0.10):
        approx = cv2.approxPolyDP(hull, eps * peri, True)
        if len(approx) == 4:
            quad = approx.reshape(4, 2).astype(np.float32)
            break
        if len(approx) < 4:
            break
    if quad is None:                                   # fall back to the best-fitting rectangle
        box = cv2.boxPoints(cv2.minAreaRect(hull))
        if cv2.contourArea(hull) / (cv2.contourArea(box) + 1e-6) > 0.85:
            quad = box.astype(np.float32)
    if quad is None:
        return None
    quad = order_points(quad)
    quad = _refine_quad(quad, c.reshape(-1, 2).astype(np.float32), 0.03 * diag)
    return order_points(quad)


def _score_quad(quad, mask, edge_d, gray, ctx, gray_s=None):
    if gray_s is None:
        gray_s = gray
    """0 = not a sheet of paper. Higher = more convincing."""
    sh, sw, area, diag = ctx
    q = quad.astype(np.float32)
    frac = cv2.contourArea(q) / area
    if not (0.10 <= frac <= 0.97) or not _angles_ok(q, 52, 128):
        return 0.0
    lens = [np.linalg.norm(q[(i + 1) % 4] - q[i]) for i in range(4)]
    if min(lens) < 0.18 * max(lens):
        return 0.0
    near = sum(1 for x, y in q if (x < 0.015 * sw or x > 0.985 * sw) and (y < 0.015 * sh or y > 0.985 * sh))
    if near >= 3:                                       # just the whole frame
        return 0.0

    # 1) does the outline follow real edges in the picture?
    pts = []
    for i in range(4):
        a, b = q[i], q[(i + 1) % 4]
        t = np.linspace(0.05, 0.95, 60)[:, None]
        pts.append(a + (b - a) * t)
    allp = np.vstack(pts).round().astype(int)
    inside = (allp[:, 0] >= 0) & (allp[:, 0] < sw) & (allp[:, 1] >= 0) & (allp[:, 1] < sh)
    if inside.sum() < 0.7 * len(allp):
        return 0.0
    p = allp[inside]
    support = float((edge_d[p[:, 1], p[:, 0]] > 0).mean())
    if support < 0.40:
        return 0.0
    # a real boundary has a consistent brightness step across it (random texture does not)
    centre = q.mean(axis=0)
    d = max(3.0, 0.015 * diag)
    steps = []
    for i in range(4):
        a, b = q[i], q[(i + 1) % 4]
        t = np.linspace(0.1, 0.9, 40)[:, None]
        line = a + (b - a) * t
        n = np.array([-(b - a)[1], (b - a)[0]], np.float32)
        n /= np.linalg.norm(n) + 1e-9
        if np.dot(n, centre - (a + b) / 2) < 0:
            n = -n
        pin = (line + n * d).round().astype(int)
        pout = (line - n * d).round().astype(int)
        ok = ((pin[:, 0] >= 0) & (pin[:, 0] < sw) & (pin[:, 1] >= 0) & (pin[:, 1] < sh) &
              (pout[:, 0] >= 0) & (pout[:, 0] < sw) & (pout[:, 1] >= 0) & (pout[:, 1] < sh))
        if ok.sum() < 20:
            steps.append(0.0)       # side leaves the picture: no evidence either way
            continue
        diff = gray_s[pin[ok, 1], pin[ok, 0]].astype(np.float32) - gray_s[pout[ok, 1], pout[ok, 0]].astype(np.float32)
        steps.append(abs(float(np.median(diff))))
    good = sum(1 for v in steps if v >= 7.0)
    if good < 2:
        return 0.0
    step_factor = float(np.clip(np.mean(steps) / 30.0, 0.0, 1.0)) ** 0.5

    # 2) is the inside really filled by what this mask calls paper?
    poly = np.zeros((sh, sw), np.uint8)
    cv2.fillConvexPoly(poly, q.round().astype(np.int32), 1)
    fill = float((mask[poly > 0] > 0).mean())
    if fill < 0.55:
        return 0.0

    # 3) paper is normally brighter than what surrounds it
    r = max(3, int(0.03 * max(sh, sw))) | 1
    ring = cv2.dilate(poly, np.ones((r, r), np.uint8)) - poly
    if ring.sum() > 0:
        contrast = (float(gray[poly > 0].mean()) - float(gray[ring > 0].mean())) / 255.0
    else:
        contrast = 0.0
    contrast_factor = 0.7 + 0.6 * float(np.clip(contrast * 5.0, 0.0, 1.0))

    # 4) pages are usually A4 / Letter-like (a mild preference only)
    rw, rh = rectified_size(q)
    asp = max(rw, rh) / max(1.0, min(rw, rh))
    aspect_factor = 0.55 + 0.45 * math.exp(-((asp - 1.414) / 0.38) ** 2)

    return (frac ** 0.6) * (support ** 1.0) * step_factor * (fill ** 1.5) * contrast_factor * aspect_factor


def find_paper_scored(rgb, work=480, min_score=0.12):
    """Returns (quad, score). quad has 4 float32 (x, y) points (top-left, top-right,
    bottom-right, bottom-left) in the pixel coordinates of `rgb`, or None."""
    h, w = rgb.shape[:2]
    scale = work / float(max(h, w)) if max(h, w) > work else 1.0
    small = cv2.resize(rgb, (max(1, int(w * scale)), max(1, int(h * scale))),
                       interpolation=cv2.INTER_AREA) if scale < 1 else rgb
    sh, sw = small.shape[:2]
    area = float(sh * sw)
    diag = math.hypot(sh, sw)
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_RGB2GRAY), (5, 5), 0)
    gray_s = cv2.GaussianBlur(gray, (0, 0), 1.5)
    edges = _edge_map(small)
    edge_d = cv2.dilate(edges, np.ones((5, 5), np.uint8))
    ctx = (sh, sw, area, diag)

    best, best_score = None, 0.0
    for mask in _candidate_masks(small, gray, edges):
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        for c in sorted(contours, key=cv2.contourArea, reverse=True)[:4]:
            if cv2.contourArea(c) < 0.08 * area:
                continue
            quad = _contour_to_quad(c, diag)
            if quad is None:
                continue
            score = _score_quad(quad, mask, edge_d, gray, ctx, gray_s)
            if score > best_score:
                best, best_score = quad, score
    if best is None or best_score < min_score:
        return None, 0.0
    return (best / scale).astype(np.float32), best_score


def find_paper(rgb, work=480):
    """Convenience wrapper: just the 4 corners (or None)."""
    return find_paper_scored(rgb, work)[0]


def warp(rgb, quad, out_w, out_h, inset=0.015):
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


def bmp_size_bytes(w, h):
    """File size of a 24-bit BMP (rows are padded to 4 bytes, 54-byte header)."""
    return 54 + ((w * 3 + 3) // 4 * 4) * h


def fit_bmp_budget(rgb, target):
    """Reduce the resolution (keeping the shape) until a 24-bit BMP is about `target` bytes."""
    h, w = rgb.shape[:2]
    if bmp_size_bytes(w, h) <= target * 1.04:
        return rgb
    s = math.sqrt((target - 54) / (3.0 * w * h))
    nw, nh = max(1, int(w * s)), max(1, int(h * s))
    while bmp_size_bytes(nw, nh) > target * 1.04 and nw > 8:
        nw, nh = nw - 1, max(1, int(nh * (nw - 1) / nw))
    return cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA)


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
    """Vivid colours on a clean, evenly lit page."""
    return _saturate(_stretch(_no_shadow(rgb)), 1.3)


def filter_enhance(rgb):
    """Local contrast plus sharpening."""
    base = _clahe_l(rgb, 2.2)
    blur = cv2.GaussianBlur(base, (0, 0), 1.4)
    return cv2.addWeighted(base, 1.6, blur, -0.6, 0)


def apply_filter(rgb, name):
    fn = {"Lighten": filter_lighten, "Magic Color": filter_magic, "Enhance": filter_enhance}.get(name)
    return rgb if fn is None else fn(rgb)


# ------------------------------------------------------------ pipeline
def process_photo(rgb, autocrop=True, a4=False, filt="None", size="High", fmt="JPEG"):
    """Full pipeline for a captured photo. Returns (rgb_image, info_dict).

    fmt="BMP" lowers the resolution until the file is about 5 MB (Low) / 8 MB (High);
    fmt="JPEG" keeps the Low/High resolution (quality is tuned when saving)."""
    info = {"paper": False, "a4": bool(a4), "reduced": False}
    quad = find_paper(rgb, work=800) if autocrop else None
    if quad is not None:
        info["paper"] = True
        rw, rh = rectified_size(quad)
        if a4:
            pw, ph = A4_PIXELS[size]
            out_w, out_h = (ph, pw) if rw > rh else (pw, ph)       # landscape sheet stays landscape
        else:
            s = min(1.0, LIMITS[size] / float(max(rw, rh)))
            out_w, out_h = max(1, int(round(rw * s))), max(1, int(round(rh * s)))
        if fmt == "BMP":                                            # never build more than we keep
            s = math.sqrt(BMP_TARGET_BYTES[size] / (3.0 * out_w * out_h))
            if s < 1.0:
                out_w, out_h = max(1, int(out_w * s)), max(1, int(out_h * s))
        out = warp(rgb, quad, out_w, out_h)
    elif a4:
        pw, ph = A4_PIXELS[size]
        h, w = rgb.shape[:2]
        out = fit_on_canvas(rgb, *((ph, pw) if w > h else (pw, ph)))
    else:
        out = shrink_to(rgb, LIMITS[size])
    if fmt == "BMP":
        before = out.shape[:2]
        out = fit_bmp_budget(out, BMP_TARGET_BYTES[size])
        info["reduced"] = out.shape[:2] != before
    return apply_filter(out, filt), info
