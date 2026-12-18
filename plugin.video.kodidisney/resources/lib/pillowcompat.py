# -*- coding: utf-8 -*-
"""Pillow calls that still work on Kodi's script.module.pil (Pillow 6 through 10)."""


def lanczos(image_module):
    """Image.Resampling.LANCZOS, then Image.LANCZOS, then Image.ANTIALIAS."""
    resampling = getattr(image_module, "Resampling", None)
    if resampling is not None and hasattr(resampling, "LANCZOS"):
        return resampling.LANCZOS
    return getattr(image_module, "LANCZOS", getattr(image_module, "ANTIALIAS", 1))


def text_bbox(text, font, draw=None):
    """(left, top, right, bottom). Older FreeTypeFont only has getsize."""
    if font is not None and hasattr(font, "getbbox"):
        try:
            box = font.getbbox(text)
            if box and len(box) == 4:
                return tuple(box)
        except Exception:
            pass
    if draw is not None and hasattr(draw, "textbbox"):
        try:
            box = draw.textbbox((0, 0), text, font=font)
            if box and len(box) == 4:
                return tuple(box)
        except Exception:
            pass
    if font is not None and hasattr(font, "getsize"):
        try:
            width, height = font.getsize(text)
            left, top = 0, 0
            if hasattr(font, "getoffset"):
                try:
                    left, top = font.getoffset(text)
                except Exception:
                    left, top = 0, 0
            return (int(left), int(top), int(left) + int(width), int(top) + int(height))
        except Exception:
            pass
    if draw is not None and hasattr(draw, "textsize"):
        try:
            width, height = draw.textsize(text, font=font)
            return (0, 0, int(width), int(height))
        except Exception:
            pass
    return (0, 0, max(1, len(text or "")) * 8, 16)


def text_width(text, font, draw=None):
    if font is not None and hasattr(font, "getlength"):
        try:
            return float(font.getlength(text))
        except Exception:
            pass
    left, _top, right, _bottom = text_bbox(text, font, draw)
    return float(right - left)


def composite(base, overlay, xy):
    if hasattr(base, "alpha_composite"):
        base.alpha_composite(overlay, xy)
        return
    base.paste(overlay, xy, overlay)
