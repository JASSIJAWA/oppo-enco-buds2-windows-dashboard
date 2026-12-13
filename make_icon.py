"""Generate a multi-resolution Windows .ico emblem for OPPO Enco Buds2 Dashboard."""

from pathlib import Path
from PIL import Image, ImageDraw


def generate_icon(out_path: Path) -> None:
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded dark-emerald squircle background
    draw.rounded_rectangle(
        [(12, 12), (244, 244)],
        radius=58,
        fill=(13, 20, 28, 255),
        outline=(0, 208, 123, 220),
        width=10,
    )

    # Subtle outer ring inside squircle
    draw.arc([(38, 38), (218, 218)], start=210, end=150, fill=(0, 208, 123, 255), width=14)

    # Left & Right stylized earbuds silhouette
    # Left bud head + stem
    draw.ellipse([(68, 82), (118, 132)], fill=(243, 246, 250, 255))
    draw.rounded_rectangle([(96, 108), (116, 178)], radius=10, fill=(243, 246, 250, 255))
    draw.ellipse([(82, 98), (94, 110)], fill=(0, 208, 123, 255))

    # Right bud head + stem
    draw.ellipse([(138, 82), (188, 132)], fill=(243, 246, 250, 255))
    draw.rounded_rectangle([(140, 108), (160, 178)], radius=10, fill=(243, 246, 250, 255))
    draw.ellipse([(162, 98), (174, 110)], fill=(0, 208, 123, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(
        out_path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )


if __name__ == "__main__":
    target = Path(__file__).resolve().parent / "enco_icon.ico"
    generate_icon(target)
    print("Generated", target)
