# -*- coding: utf-8 -*-
"""The locked Smooth-Dis quadratic guide: moveTo(220,356) quadTo(480,500,740,356)."""

import math
import os

P0 = (220.0, 356.0)
P1 = (480.0, 500.0)
P2 = (740.0, 356.0)
SCALE = 2.0


def _point(t):
    u = 1.0 - t
    x = u * u * P0[0] + 2 * u * t * P1[0] + t * t * P2[0]
    y = u * u * P0[1] + 2 * u * t * P1[1] + t * t * P2[1]
    dx = 2 * u * (P1[0] - P0[0]) + 2 * t * (P2[0] - P1[0])
    dy = 2 * u * (P1[1] - P0[1]) + 2 * t * (P2[1] - P1[1])
    return x, y, dx, dy


def _samples(steps=800):
    pts = []
    length = 0.0
    prev = None
    for index in range(steps + 1):
        x, y, dx, dy = _point(index / float(steps))
        if prev is not None:
            length += math.hypot(x - prev[0], y - prev[1])
        pts.append((length, x, y, dx, dy))
        prev = (x, y)
    return pts, length


def guide_length():
    return _samples()[1]


def at_distance(distance):
    pts, length = _samples()
    distance = max(0.0, min(length, distance))
    for index in range(1, len(pts)):
        if pts[index][0] >= distance:
            left, right = pts[index - 1], pts[index]
            span = max(1e-6, right[0] - left[0])
            mix = (distance - left[0]) / span
            x = left[1] + (right[1] - left[1]) * mix
            y = left[2] + (right[2] - left[2]) * mix
            dx = left[3] + (right[3] - left[3]) * mix
            dy = left[4] + (right[4] - left[4]) * mix
            return x, y, dx, dy
    last = pts[-1]
    return last[1], last[2], last[3], last[4]


def place(distance, normal=24.0):
    """Center on the guide, offset along the normal, in 1920x1080 pixels."""
    x, y, dx, dy = at_distance(distance)
    norm = math.hypot(dx, dy) or 1.0
    tx, ty = dx / norm, dy / norm
    cx = (x - ty * normal) * SCALE
    cy = (y + tx * normal) * SCALE
    rotation = math.degrees(math.atan2(ty, tx))
    return cx, cy, rotation


def studio_window(count, selected):
    """Five Hulu slots. Focus starts at the left, centers, then the window scrolls."""
    count = max(0, int(count))
    if count <= 0:
        return 0, 0, 0
    selected = max(0, min(count - 1, int(selected)))
    visible = min(5, count)
    if count <= 5:
        return 0, selected, visible
    if selected <= 2:
        return 0, selected, visible
    if selected >= count - 3:
        start = count - 5
        return start, selected - start, visible
    return selected - 2, 2, visible


def render_guide(dest):
    """Smooth anti-aliased stroke of the locked quadratic, doubled for 1080p."""
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    pts, _length = _samples(900)
    xy = [(x * SCALE, y * SCALE) for _dist, x, y, _dx, _dy in pts]
    try:
        draw.line(xy, fill=(122, 123, 114, 150), width=3, joint="curve")
    except TypeError:
        draw.line(xy, fill=(122, 123, 114, 150), width=3)
    folder = os.path.dirname(dest)
    if folder:
        os.makedirs(folder, exist_ok=True)
    image.save(dest)
    return dest


def _serif(px):
    from PIL import ImageFont

    font_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "skins",
        "Default",
        "fonts",
        "NotoSerifDisplay-Regular.ttf",
    )
    try:
        if os.path.isfile(font_path):
            return ImageFont.truetype(font_path, max(8, int(px)))
    except Exception:
        pass
    return ImageFont.load_default()


def _rotate(plate, rotation):
    from PIL import Image

    resampling = getattr(Image, "Resampling", None)
    rotate_filter = getattr(resampling, "BICUBIC", None) if resampling is not None else None
    if rotate_filter is None:
        rotate_filter = getattr(Image, "BICUBIC", 3)
    return plate.rotate(-rotation, expand=True, resample=rotate_filter)


def _save(image, dest):
    folder = os.path.dirname(dest)
    if folder:
        os.makedirs(folder, exist_ok=True)
    image.save(dest)
    return dest, image.size


def genre_caption(label):
    text = (label or "").strip()
    return "Action" if text.lower() == "action/adventure" else text


def guide_slots(labels, selected):
    """Up to six tangent slots on the locked guide. Labels are never ellipsized."""
    from resources.lib.pillowcompat import text_bbox

    captions = [genre_caption(label) for label in labels]
    count_all = len(captions)
    if count_all <= 0:
        return []
    length = guide_length()
    selected = max(0, min(count_all - 1, int(selected)))
    for count in range(min(6, count_all), 0, -1):
        start = 0 if count_all <= count else max(0, min(selected - 2, count_all - count))
        for font in range(17, 10, -1):
            face = _serif(font)
            widths = []
            for index in range(count):
                box = text_bbox(captions[start + index], face)
                widths.append(max(46.0, math.ceil(box[2] - box[0]) + 12))
            if sum(widths) + 8 * (count - 1) + 24 > length:
                continue
            gap = 0 if count == 1 else (length - 24 - sum(widths)) / (count - 1)
            cursor = (length - widths[0]) / 2 if count == 1 else 12
            slots = []
            for index in range(count):
                distance = cursor + widths[index] / 2.0
                cx, cy, rotation = place(distance)
                slots.append(
                    {
                        "index": start + index,
                        "cx": cx,
                        "cy": cy,
                        "rotation": rotation,
                        "width": widths[index],
                        "font": font,
                    }
                )
                cursor += widths[index] + gap
            return slots
    return []


def render_label(text, dest, rotation=0.0, color=(242, 237, 226, 255), font_px=28):
    """A transparent wordmark, rotated to the guide tangent. No clipping."""
    from PIL import Image, ImageDraw

    from resources.lib.pillowcompat import text_bbox

    text = (text or "").strip() or " "
    font = _serif(font_px)
    box = text_bbox(text, font)
    width = max(8, box[2] - box[0] + 16)
    height = max(8, box[3] - box[1] + 12)
    plate = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(plate).text((8 - box[0], 6 - box[1]), text, font=font, fill=color)
    return _save(_rotate(plate, rotation), dest)


def render_logo(path, dest, rotation=0.0, color=(242, 237, 226, 255), max_height=72, max_width=280):
    """Tint a transparent wordmark and rotate it onto the guide. No clipping."""
    from PIL import Image

    mark = Image.open(path).convert("RGBA")
    scale = min(max_height / float(mark.height), max_width / float(mark.width))
    mark = mark.resize((max(1, int(mark.width * scale)), max(1, int(mark.height * scale))), _bicubic())
    _red, _green, _blue, alpha = mark.split()
    tinted = Image.new("RGBA", mark.size, color)
    tinted.putalpha(alpha)
    return _save(_rotate(tinted, rotation), dest)


def render_mark_circle(logo_path, dest, diameter=768):
    """Focused brand or studio wordmark, centered in the arc circle."""
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (diameter, diameter), (0, 0, 0, 0))
    margin = max(24, diameter // 28)
    ImageDraw.Draw(image).ellipse(
        (margin, margin, diameter - 1 - margin, diameter - 1 - margin),
        fill=(8, 9, 8, 255),
    )
    mark = Image.open(logo_path).convert("RGBA")
    limit_w, limit_h = int(diameter * 0.72), int(diameter * 0.42)
    scale = min(limit_w / float(mark.width), limit_h / float(mark.height), 1.0)
    mark = mark.resize((max(1, int(mark.width * scale)), max(1, int(mark.height * scale))), _bicubic())
    from resources.lib.pillowcompat import composite

    composite(image, mark, ((diameter - mark.width) // 2, (diameter - mark.height) // 2))
    _save(image, dest)
    return dest


def _bicubic():
    from PIL import Image

    resampling = getattr(Image, "Resampling", None)
    found = getattr(resampling, "BICUBIC", None) if resampling is not None else None
    return found if found is not None else getattr(Image, "BICUBIC", 3)
