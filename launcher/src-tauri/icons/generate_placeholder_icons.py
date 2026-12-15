"""Gera os icones placeholder do launcher (nao substitui `cargo tauri icon`).

Uso:
    <python> launcher/src-tauri/icons/generate_placeholder_icons.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
SIZE = 1024
BG = (15, 17, 21, 255)
ACCENT = (61, 155, 255, 255)
ACCENT_2 = (46, 204, 113, 255)
ACCENT_3 = (245, 165, 36, 255)


def make_base() -> Image.Image:
    """Desenha um "H" estilizado sobre um quadrado arredondado."""
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    radius = int(SIZE * 0.18)
    draw.rounded_rectangle([0, 0, SIZE - 1, SIZE - 1], radius=radius, fill=BG)
    draw.rounded_rectangle(
        [3, 3, SIZE - 4, SIZE - 4], radius=radius - 3, outline=ACCENT, width=10
    )

    bar_w = int(SIZE * 0.13)
    left = int(SIZE * 0.24)
    right = SIZE - left - bar_w
    top = int(SIZE * 0.26)
    bottom = int(SIZE * 0.74)

    draw.rectangle([left, top, left + bar_w, bottom], fill=ACCENT)
    draw.rectangle([right, top, right + bar_w, bottom], fill=ACCENT)
    mid_y = SIZE // 2
    draw.rectangle([left, mid_y - bar_w // 2, right + bar_w, mid_y + bar_w // 2], fill=ACCENT)

    # Tres "trilhas" (assets / ponte / rust) como pontos coloridos.
    dot = int(SIZE * 0.055)
    for index, color in enumerate((ACCENT_2, ACCENT, ACCENT_3)):
        cx = int(SIZE * (0.32 + 0.18 * index))
        cy = int(SIZE * 0.84)
        draw.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=color)

    return img


def main() -> None:
    base = make_base()

    targets = {
        "32x32.png": 32,
        "128x128.png": 128,
        "128x128@2x.png": 256,
        "icon.png": 512,
        "icon-256.png": 256,
    }
    for name, size in targets.items():
        resized = base.resize((size, size), Image.LANCZOS)
        resized.save(HERE / name, format="PNG")

    # .ico com varios tamanhos (Windows).
    base.save(
        HERE / "icon.ico",
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )

    print("Icones placeholder gerados em", HERE)


if __name__ == "__main__":
    main()
