from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

COLOURS = {True: "#006400", False: "#8B0000", None: "#505050"}
GAP = 6
STRIP = 26


def sheet(rows, target, font=None, width=320, columns=4):
    """Draw labelled pictures in a grid and save a JPEG."""
    if not rows:
        raise ValueError("Empty rows")
    face = ImageFont.truetype(str(font), 15) if font else ImageFont.load_default()
    images = []
    for row in rows:
        with Image.open(row["path"]) as image:
            height = round(width * image.height / image.width)
            images.append(image.convert("RGB").resize((width, height)))
    columns = min(columns, len(rows))
    tall = max(image.height for image in images)
    lines = -(-len(rows) // columns)
    step = tall + STRIP + GAP
    result = Image.new(
        "RGB", (columns * (width + GAP) - GAP, lines * step - GAP), "#111111"
    )
    draw = ImageDraw.Draw(result)
    for i, (row, image) in enumerate(zip(rows, images)):
        x = i % columns * (width + GAP)
        y = i // columns * step
        result.paste(image, (x, y))
        draw.rectangle(
            [x, y + tall, x + width - 1, y + tall + STRIP - 1], fill=COLOURS[row["ok"]]
        )
        label = row["label"]
        while len(label) > 1 and draw.textlength(label, font=face) > width - 8:
            label = label[:-1]
        draw.text((x + 4, y + tall + 4), label, fill="white", font=face)
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    result.save(target, "JPEG", quality=90)
    return target
