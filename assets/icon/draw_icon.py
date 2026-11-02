import os

from PIL import Image, ImageDraw, ImageFilter, ImageFont

S = 1024
OUT = os.path.dirname(os.path.abspath(__file__))
CX = CY = S / 2
RING_R = 300
RING_W = 56
RING_COLOR = (56, 214, 240)


def lerp_color(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def rounded_mask(radius):
    m = Image.new("L", (S, S), 0)
    ImageDraw.Draw(m).rounded_rectangle([10, 10, S - 10, S - 10], radius=radius, fill=255)
    return m


def ring_layer(color, alpha, width):
    lay = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(lay).ellipse(
        [CX - RING_R, CY - RING_R, CX + RING_R, CY + RING_R],
        outline=color + (alpha,), width=width,
    )
    return lay


base = Image.new("RGBA", (S, S), (0, 0, 0, 0))
grad = Image.new("RGBA", (S, S))
gd = ImageDraw.Draw(grad)
for y in range(S):
    gd.line([(0, y), (S, y)], fill=lerp_color((15, 23, 37), (28, 40, 66), y / (S - 1)) + (255,))
base.paste(grad, (0, 0), rounded_mask(190))

halo = Image.new("RGBA", (S, S), (0, 0, 0, 0))
ImageDraw.Draw(halo).ellipse([CX - 380, CY - 380, CX + 380, CY + 380], fill=(38, 96, 128, 70))
base.alpha_composite(halo.filter(ImageFilter.GaussianBlur(130)))

for blur, alpha in [(95, 80), (45, 120), (14, 255)]:
    lay = ring_layer(RING_COLOR, alpha, RING_W)
    if blur:
        lay = lay.filter(ImageFilter.GaussianBlur(blur))
    base.alpha_composite(lay)

core = ring_layer((150, 240, 255), 255, RING_W - 26)
base.alpha_composite(core.filter(ImageFilter.GaussianBlur(2)))

border = Image.new("RGBA", (S, S), (0, 0, 0, 0))
ImageDraw.Draw(border).rounded_rectangle([10, 10, S - 10, S - 10], radius=190, outline=(70, 100, 150, 160), width=6)
base.alpha_composite(border)

font_path = r"C:\Windows\Fonts\segoeuib.ttf"
if not os.path.exists(font_path):
    font_path = r"C:\Windows\Fonts\arialbd.ttf"
tl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
ImageDraw.Draw(tl).text((CX, CY), "K", font=ImageFont.truetype(font_path, 440), fill=(235, 247, 255, 255), anchor="mm")
base.alpha_composite(tl)

sizes = [512, 256, 128, 64, 48, 32, 16]
imgs = {s: base.resize((s, s), Image.LANCZOS) for s in sizes}
imgs[512].save(os.path.join(OUT, "kara_icon.png"))
imgs[256].save(os.path.join(OUT, "tray_icon.png"))
imgs[256].save(
    os.path.join(OUT, "kara.ico"),
    sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
)

row = [512, 128, 64, 32, 16]
pad = 24
sheet = Image.new("RGB", (sum(row) + pad * (len(row) + 1), 512 + pad * 2), (152, 157, 166))
x = pad
for s in row:
    im = imgs[s]
    sheet.paste(im, (x, pad + (512 - s) // 2), im)
    x += s + pad
sheet.save(os.path.join(OUT, "preview.png"))
print("OK")
