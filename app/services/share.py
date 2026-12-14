"""Vista previa al compartir (Open Graph): meta tags para el index.html y la imagen 1200x630.

Los robots de WhatsApp, Facebook, Instagram o iMessage no ejecutan JS: el servidor
inyecta los meta en el index.html de la SPA y genera una imagen de vista previa con
Pillow. Todo texto que viene de la base se escapa antes de entrar al HTML.
"""

from __future__ import annotations

import html
import io
import re
import threading
from collections import OrderedDict
from decimal import Decimal
from urllib.parse import quote, urlsplit

import requests
from flask import current_app
from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import shop
from .products import final_price

SITE_NAME = "Dulce Eternidad"
SHOP_TITLE = "Dulce Eternidad · Rosas eternas hechas a mano en CDMX"
SHOP_DESCRIPTION = (
    "Ramos de rosas eternas hechos a mano en CDMX. Elige tu ramo y paga fácil con CoDi."
)
PRIVACY_TITLE = "Aviso de privacidad · Dulce Eternidad"
PRIVACY_DESCRIPTION = (
    "Qué datos personales pedimos al comprar, para qué los usamos, con quién los compartimos "
    "y cómo ejercer tus derechos ARCO."
)
FAVORITES_TITLE = "Mis ramos favoritos · Dulce Eternidad"
TAGLINE = "Dulce Eternidad · Rosas eternas CDMX"
MAX_FAVORITES = 12
IMG_W, IMG_H = 1200, 630
MAX_IMAGE_BYTES = 8 * 1024 * 1024
DOWNLOAD_TIMEOUT = 5

WINE = (107, 29, 47)  # #6b1d2f
CREAM = (250, 247, 242)  # #faf7f2


# --------------------------------------------------------------------------- ids


def parse_ids(raw: str | None, limit: int = MAX_FAVORITES) -> list[int]:
    """'1,2,x,2,3' -> [1, 2, 3]: ignora inválidos y repetidos; como máximo `limit`."""
    ids: list[int] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part.isascii() or not part.isdigit() or len(part) > 10:
            continue
        value = int(part)
        if 1 <= value <= 2_147_483_647 and value not in ids:
            ids.append(value)
            if len(ids) >= limit:
                break
    return ids


def price_label(product) -> str:
    return f"${final_price(product):,.2f} MXN"


# -------------------------------------------------------------------------- meta


def shorten(text: str, limit: int = 155) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return (cut or text[: limit - 1]) + "…"


def origin_for(request) -> str:
    configured = (current_app.config.get("APP_ORIGIN") or "").strip().rstrip("/")
    if configured:
        return configured
    # ProxyFix ya aplicó X-Forwarded-Proto/Host del proxy de Render.
    return request.url_root.rstrip("/")


def page_meta(path: str, args, origin: str) -> dict:
    """Título, descripción, URL e imagen de la página según la ruta de la SPA."""
    clean = "/" + path.strip("/")
    shop_meta = {
        "title": SHOP_TITLE,
        "description": SHOP_DESCRIPTION,
        "url": origin + (quote(clean) if clean != "/" else "/"),
        "image": f"{origin}/api/shop/share/tienda.jpg",
        "image_alt": "Ramos de rosas eternas de Dulce Eternidad",
    }
    match = re.fullmatch(r"/ramo/(\d{1,10})", clean)
    if match:
        product = shop.catalog_product(int(match.group(1)))
        if product is None:
            return shop_meta
        base = shorten(product.descripcion or "") or "Ramo de rosas eternas hecho a mano en CDMX."
        return {
            "title": f"{product.nombreramo} · {SITE_NAME}",
            "description": f"{base} {price_label(product)}",
            "url": f"{origin}/ramo/{product.ridproducto}",
            "image": f"{origin}/api/shop/share/ramo/{product.ridproducto}.jpg",
            "image_alt": f"{product.nombreramo} · {SITE_NAME}",
        }
    if clean == "/privacidad":
        return {**shop_meta, "title": PRIVACY_TITLE, "description": PRIVACY_DESCRIPTION}
    if clean == "/favoritos":
        products = shop.catalog_products_by_ids(parse_ids(args.get("ramos")))
        if not products:
            return shop_meta
        names = [p.nombreramo for p in products]
        count = len(names)
        shown = ", ".join(names[:3])
        if count > 3:
            shown += f" y {count - 3} más"
        noun = "ramo" if count == 1 else "ramos"
        ids = ",".join(str(p.ridproducto) for p in products)
        return {
            "title": FAVORITES_TITLE,
            "description": f"{count} {noun} favorito{'s' if count != 1 else ''}: {shown}.",
            "url": f"{origin}/favoritos?ramos={ids}",
            "image": f"{origin}/api/shop/share/favoritos.jpg?ramos={ids}",
            "image_alt": f"Mis ramos favoritos de {SITE_NAME}",
        }
    return shop_meta


_HEAD_TAGS = re.compile(
    r"<meta\s+(?:property|name)=[\"'](?:og:|twitter:)[^>]*>\s*|<link\s+rel=[\"']canonical[\"'][^>]*>\s*",
    re.IGNORECASE,
)
_TITLE = re.compile(r"<title>.*?</title>", re.IGNORECASE | re.DOTALL)
_DESCRIPTION = re.compile(r"<meta\s+name=[\"']description[\"'][^>]*>", re.IGNORECASE)


def inject_meta(index_html: str, meta: dict) -> str:
    """Pone los meta de la página en el <head>; si no hay </head>, no toca nada."""
    if "</head>" not in index_html:
        return index_html

    def esc(value: str) -> str:
        return html.escape(value, quote=True)

    title, description = esc(meta["title"]), esc(meta["description"])
    url, image, alt = esc(meta["url"]), esc(meta["image"]), esc(meta["image_alt"])
    result = _HEAD_TAGS.sub("", index_html)
    result = _TITLE.sub(lambda _m: f"<title>{title}</title>", result, count=1)
    description_tag = f'<meta name="description" content="{description}" />'
    if _DESCRIPTION.search(result):
        result = _DESCRIPTION.sub(lambda _m: description_tag, result, count=1)
        extra = []
    else:
        extra = [description_tag]
    extra += [
        f'<link rel="canonical" href="{url}" />',
        '<meta property="og:type" content="website" />',
        f'<meta property="og:site_name" content="{SITE_NAME}" />',
        f'<meta property="og:title" content="{title}" />',
        f'<meta property="og:description" content="{description}" />',
        f'<meta property="og:url" content="{url}" />',
        f'<meta property="og:image" content="{image}" />',
        f'<meta property="og:image:width" content="{IMG_W}" />',
        f'<meta property="og:image:height" content="{IMG_H}" />',
        '<meta property="og:image:type" content="image/jpeg" />',
        f'<meta property="og:image:alt" content="{alt}" />',
        '<meta property="og:locale" content="es_MX" />',
        '<meta name="twitter:card" content="summary_large_image" />',
        f'<meta name="twitter:title" content="{title}" />',
        f'<meta name="twitter:description" content="{description}" />',
        f'<meta name="twitter:image" content="{image}" />',
    ]
    block = "    " + "\n    ".join(extra) + "\n  "
    return result.replace("</head>", block + "</head>", 1)


# ------------------------------------------------------------------------ imagen


def _allowed_host(url: str) -> bool:
    """Solo https hacia el bucket público de R2 de los productos."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if parts.scheme != "https" or not host or parts.username or parts.password:
        return False
    if host.endswith(".r2.dev"):
        return True
    configured = (current_app.config.get("R2_PUBLIC_URL") or "").strip()
    if configured:
        try:
            return host == (urlsplit(configured).hostname or "").lower()
        except ValueError:
            return False
    return False


def _download(url: str) -> bytes | None:
    """GET con tope de tiempo y de tamaño; sin redirecciones. None si falla."""
    try:
        with requests.get(url, timeout=DOWNLOAD_TIMEOUT, stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                return None
            declared = response.headers.get("Content-Length", "")
            if declared.isdigit() and int(declared) > MAX_IMAGE_BYTES:
                return None
            data = bytearray()
            for chunk in response.iter_content(65536):
                data += chunk
                if len(data) > MAX_IMAGE_BYTES:
                    return None
            return bytes(data)
    except requests.RequestException:
        return None


def load_photo(url: str | None) -> Image.Image | None:
    """Foto del ramo como RGB, o None (host no permitido, error, archivo raro)."""
    if not url or not _allowed_host(url):
        return None
    data = _download(url)
    if not data:
        return None
    try:
        image = Image.open(io.BytesIO(data))
        image.draft("RGB", (IMG_W, IMG_H))
        return ImageOps.exif_transpose(image).convert("RGB")
    except Exception:  # noqa: BLE001 - imagen corrupta, enorme o de otro formato
        return None


# La fuente que trae Pillow no tiene acentos ni ñ ("fácil" sale con un cuadro). En la
# imagen Docker se instala DejaVu (fonts-dejavu-core); en una Mac se usa Arial para probar.
_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)


def _font(size: int):
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)  # Pillow >= 10.1; sin acentos
    except Exception:  # noqa: BLE001
        return ImageFont.load_default()


def _wrap(draw, text: str, font, width: int, max_lines: int) -> list[str]:
    lines: list[str] = []
    current = ""
    words = text.split()
    for index, word in enumerate(words):
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= width or not current:
            current = trial
            continue
        lines.append(current)
        current = word
        if len(lines) == max_lines - 1:
            current = " ".join(words[index:])
            break
    lines.append(current)
    last = lines[-1]
    if len(lines) > max_lines or draw.textlength(last, font=font) > width:
        while last and draw.textlength(last + "…", font=font) > width:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines[:max_lines]


def _placeholder(size: tuple[int, int], shade: int = 0) -> Image.Image:
    base = tuple(min(255, c + shade) for c in WINE)
    tile = Image.new("RGB", size, base)
    draw = ImageDraw.Draw(tile)
    cx, cy = size[0] // 2, size[1] // 2
    radius = min(size) // 4
    for i, scale in enumerate((1.0, 0.66, 0.33)):
        r = int(radius * scale)
        tone = tuple(min(255, c + 22 * (i + 1)) for c in base)
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=tone, width=3)
    return tile


def _tile(photo: Image.Image | None, size: tuple[int, int], shade: int = 0) -> Image.Image:
    if photo is None:
        return _placeholder(size, shade)
    return ImageOps.fit(photo, size, Image.Resampling.LANCZOS, centering=(0.5, 0.5))


def _collage(canvas: Image.Image, photos: list[Image.Image | None], box: tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = box
    width, height = x1 - x0, y1 - y0
    count = len(photos)
    if count <= 1:
        canvas.paste(_tile(photos[0] if photos else None, (width, height)), (x0, y0))
        return
    gap = 6
    cols, rows = (2, 1) if count == 2 else (2, 2)
    tile_w, tile_h = (width - gap * (cols - 1)) // cols, (height - gap * (rows - 1)) // rows
    for index in range(cols * rows):
        photo = photos[index] if index < count else None
        col, row = index % cols, index // cols
        canvas.paste(_tile(photo, (tile_w, tile_h), shade=10 * index), (x0 + col * (tile_w + gap), y0 + row * (tile_h + gap)))


def _text_panel(
    canvas: Image.Image,
    x0: int,
    *,
    kicker: str,
    heading: str,
    big: str | None,
    footer: str,
    dark: bool,
) -> None:
    """Panel derecho: fondo liso, texto alineado a la izquierda con margen."""
    draw = ImageDraw.Draw(canvas)
    bg, fg, soft = (WINE, CREAM, (222, 190, 198)) if dark else (CREAM, WINE, (140, 96, 106))
    draw.rectangle((x0, 0, IMG_W, IMG_H), fill=bg)
    draw.rectangle((x0, 0, x0 + 8, IMG_H), fill=(196, 154, 108))  # filete dorado
    pad = 52
    left, width = x0 + pad, IMG_W - x0 - pad * 2
    draw.text((left, 58), kicker.upper(), font=_font(24), fill=soft)
    draw.line((left, 104, left + 72, 104), fill=(196, 154, 108), width=3)
    font = _font(56)
    lines = _wrap(draw, heading, font, width, 4)
    y = 140
    for line in lines:
        draw.text((left, y), line, font=font, fill=fg)
        y += 70
    if big:
        draw.text((left, max(y + 24, 400)), big, font=_font(60 if len(big) < 14 else 48), fill=fg)
    draw.text((left, IMG_H - 78), footer, font=_font(24), fill=soft)


def _to_jpeg(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85, optimize=True, progressive=True)
    return out.getvalue()


def render_ramo(product) -> bytes:
    canvas = Image.new("RGB", (IMG_W, IMG_H), CREAM)
    canvas.paste(_tile(load_photo(product.imageurl), (630, IMG_H)), (0, 0))
    _text_panel(
        canvas,
        630,
        kicker="Ramo de rosas eternas",
        heading=product.nombreramo,
        big=price_label(product),
        footer=TAGLINE,
        dark=False,
    )
    return _to_jpeg(canvas)


def render_collage(products: list, *, title: str, subtitle: str | None, footer: str) -> bytes:
    canvas = Image.new("RGB", (IMG_W, IMG_H), WINE)
    photos = [load_photo(p.imageurl) for p in products[:4]]
    _collage(canvas, photos, (0, 0, 630, IMG_H))
    _text_panel(canvas, 630, kicker=SITE_NAME, heading=title, big=subtitle, footer=footer, dark=True)
    return _to_jpeg(canvas)


# ------------------------------------------------------------------------- caché


class _LRU:
    def __init__(self, size: int = 64):
        self.size = size
        self._data: OrderedDict = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            value = self._data.get(key)
            if value is not None:
                self._data.move_to_end(key)
            return value

    def put(self, key, value) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self.size:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


image_cache = _LRU(64)


def _stamp(product) -> tuple:
    updated = product.actualizadoen.isoformat() if product.actualizadoen else ""
    return (product.ridproducto, updated, product.imageurl, str(final_price(product)), product.nombreramo)


def _cached(key: tuple, build) -> bytes:
    data = image_cache.get(key)
    if data is None:
        data = build()
        image_cache.put(key, data)
    return data


def ramo_image(product_id: int) -> bytes | None:
    product = shop.catalog_product(product_id)
    if product is None:
        return None
    return _cached(("ramo", _stamp(product)), lambda: render_ramo(product))


def favoritos_image(ids: list[int]) -> bytes:
    products = shop.catalog_products_by_ids(ids)
    if not products:
        return tienda_image()
    count = len(products)
    subtitle = f"{count} {'ramo' if count == 1 else 'ramos'}"
    key = ("fav", tuple(_stamp(p) for p in products))
    return _cached(
        key,
        lambda: render_collage(products, title="Mis ramos favoritos", subtitle=subtitle, footer=TAGLINE),
    )


def tienda_image() -> bytes:
    products = [p for p in shop.catalog_products() if p.imageurl][:4]
    key = ("tienda", tuple(_stamp(p) for p in products))
    return _cached(
        key,
        lambda: render_collage(
            products,
            title="Rosas eternas hechas a mano en CDMX",
            subtitle=None,
            footer="Paga fácil con CoDi",
        ),
    )
