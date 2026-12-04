"""Обложки постов для «Альянса разработчиков» (da_helper).

Не генерация картинок, а шаблоны: Рин подставляет только текст, поэтому обложки
всегда в одном стиле и без ИИ-арта (по лору она его не любит).

Как устроено:
- Шаблон (Template) — это данные: колонка текста, вертикальное выравнивание,
  список блоков (метка, заголовок, подзаголовок, пункты) и узор фона.
- Каждый блок сам подбирает кегль: двоичный поиск по размеру шрифта, переносы
  делает Pillow ImageText.wrap. Блоки ставятся друг под другом по их реальной
  высоте, так что длинный заголовок просто сдвигает подзаголовок ниже.
- От айдентики группы берём только логотип «АР» (линией, как на аватаре) и
  палитру: чёрный, неоновый зелёный, жёлтый. Узоры свои.

Предпросмотр: python -m src.handlers.editorial.cover OUT_DIR
"""
from __future__ import annotations

import hashlib
import io
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw, ImageFont, ImageText

FONTS = Path(__file__).resolve().parents[3] / "assets" / "fonts"
BOLD = FONTS / "DejaVuSans-Bold.ttf"
REGULAR = FONTS / "DejaVuSans.ttf"
MONO = FONTS / "DejaVuSansMono.ttf"
MONO_BOLD = FONTS / "DejaVuSansMono-Bold.ttf"

BG = (8, 8, 10)
FAINT = (24, 27, 24)
FAINT_GREEN = (10, 46, 16)
GREEN = (0, 255, 26)
YELLOW = (255, 241, 0)
WHITE = (232, 232, 232)

W = H = 1080
MARGIN = 90
HANDLE = "@da_helper"


# ═══════════════════════════ текст ═══════════════════════════

@dataclass
class Block:
    """Текстовый блок. Кегль подбирается между min_size и max_size под рамку max_w × max_h."""
    role: str                       # label | title | subtitle | items
    font: Path
    color: tuple
    max_size: int
    min_size: int
    max_h: int
    upper: bool = False
    prefix: str = ""                # например "// " у метки совета
    gap: int = 0                    # отступ сверху
    line_gap: float = 0.12          # межстрочный интервал в долях кегля


NBSP = "\u00a0"
_SHORT = re.compile(r"(?<![\w-])([\w«\"'(]{1,2}) +(?=\S)", re.UNICODE)


def _typograph(text: str) -> str:
    """Неразрывный пробел после слов в 1–2 буквы: «В», «И», «ПО» не повиснут в конце строки."""
    return "\n".join(_SHORT.sub(lambda m: m.group(1) + NBSP, line) for line in text.split("\n"))


def _wrap(text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str] | None:
    """Жадный перенос по обычным пробелам (NBSP держит слова вместе). None — слово шире строки."""
    out: list[str] = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split(" "):
            if not word:
                continue
            if font.getlength(word) > max_w:
                return None
            trial = f"{cur} {word}" if cur else word
            if font.getlength(trial) <= max_w:
                cur = trial
            else:
                out.append(cur)
                cur = word
        out.append(cur)
    return out


def _make(lines: list[str], font, line_gap: float) -> ImageText.Text:
    return ImageText.Text("\n".join(lines), font, spacing=font.size * line_gap)


def _fit(text: str, font_path: Path, max_w: int, max_h: int, lo: int, hi: int, line_gap: float) -> ImageText.Text:
    """Наибольший кегль, при котором текст целиком влезает в max_w × max_h (двоичный поиск)."""
    def attempt(size: int) -> ImageText.Text | None:
        font = ImageFont.truetype(str(font_path), size)
        lines = _wrap(text, font, max_w)
        if lines is None:
            return None
        t = _make(lines, font, line_gap)
        return t if _height(t) <= max_h else None

    best, floor = None, lo
    while lo <= hi:
        mid = (lo + hi) // 2
        t = attempt(mid)
        if t:
            best, lo = t, mid + 1
        else:
            hi = mid - 1
    if best is None:                       # не влезло даже на минимуме: минимум, лишние строки срезаем
        font = ImageFont.truetype(str(font_path), floor)
        lines = _wrap(text, font, max_w) or text.split("\n")
        while len(lines) > 1 and _height(_make(lines, font, line_gap)) > max_h:
            lines = lines[:-1]
            lines[-1] = lines[-1].rstrip(" .,") + "…"
        best = _make(lines, font, line_gap)
    return best


def _balance(t: ImageText.Text, max_w: int, line_gap: float) -> ImageText.Text:
    """Как CSS text-wrap: balance — самая узкая колонка с тем же числом строк."""
    text = t.text.replace("\n", " ")
    n = t.text.count("\n") + 1
    if n == 1:
        return t
    lo, hi, best = max_w // 2, max_w, t
    while hi - lo > 6:
        mid = (lo + hi) // 2
        lines = _wrap(text, t.font, mid)
        if lines is not None and len(lines) == n:
            best, hi = _make(lines, t.font, line_gap), mid
        else:
            lo = mid
    return best


def _height(t: ImageText.Text) -> int:
    _, y0, _, y1 = t.get_bbox()
    return y1


# ═══════════════════════════ узоры ═══════════════════════════

def _pat_rings(d: ImageDraw.ImageDraw, rnd: random.Random):
    step = 60
    for r, y in enumerate(range(0, H + step, step)):
        for c, x in enumerate(range(0, W + step, step)):
            if (r + c) % 2:
                d.ellipse((x - 14, y - 14, x + 14, y + 14), outline=FAINT, width=2)
            else:
                d.polygon([(x, y - 16), (x + 16, y), (x, y + 16), (x - 16, y)], outline=FAINT)


def _pat_grid(d, rnd):
    """Миллиметровка: мелкие точки и редкие линии, как лист для раскадровки."""
    for x in range(0, W, 30):
        for y in range(0, H, 30):
            d.point((x, y), fill=FAINT)
    for x in range(0, W, 150):
        d.line([(x, 0), (x, H)], fill=FAINT, width=1)
    for y in range(0, H, 150):
        d.line([(0, y), (W, y)], fill=FAINT, width=1)


def _pat_scanlines(d, rnd):
    """Строки терминала, местами с «битым» сдвигом."""
    for y in range(0, H, 6):
        d.line([(0, y), (W, y)], fill=(14, 16, 14), width=2)
    for _ in range(7):
        y = rnd.randrange(0, H)
        x = rnd.randrange(0, W // 2)
        d.rectangle((x, y, x + rnd.randrange(120, 420), y + 3), fill=FAINT_GREEN)


def _pat_code(d, rnd):
    """Еле видимые строки кода Ren'Py — фон «разработчиков»."""
    words = ["label", "jump", "show", "scene", "with", "dissolve", "menu:", "$", "return",
             "define", "image", "call", "screen", "init", "python:", "pause", "if", "else:"]
    f = ImageFont.truetype(str(MONO), 22)
    for y in range(10, H, 34):
        x = rnd.randrange(-40, 20)
        while x < W:
            w = rnd.choice(words)
            d.text((x, y), w, font=f, fill=FAINT_GREEN if rnd.random() < 0.15 else FAINT)
            x += int(d.textlength(w + " ", font=f)) + rnd.randrange(0, 60)


def _pat_diagonals(d, rnd):
    """Штриховка под углом диагонали из «АР»."""
    for k in range(-H, W, 28):
        d.line([(k, H), (k + H, 0)], fill=FAINT, width=2)


PATTERNS: dict[str, Callable] = {
    "rings": _pat_rings, "grid": _pat_grid, "scanlines": _pat_scanlines,
    "code": _pat_code, "diagonals": _pat_diagonals,
}


# ═══════════════════════════ декор ═══════════════════════════

def _ar(d, x: float, y: float, h: float, width: int = 8, color=GREEN):
    """Логотип «АР» линией: треугольник-А, флажок-Р и диагональ через обе. h — высота."""
    s = h / 300
    p = lambda px, py: (x + px * s, y + py * s)  # noqa: E731
    d.line([p(0, 300), p(62, 0), p(128, 300)], fill=color, width=width, joint="curve")
    d.line([p(160, 300), p(160, 0), p(295, 0), p(0, 300)], fill=color, width=width, joint="curve")


def _ar_corner(d):
    """Маленький знак «АР» в правом нижнем углу + подпись группы слева."""
    _ar(d, W - MARGIN - 66, H - MARGIN - 62, 62, width=4)
    d.text((MARGIN, H - MARGIN - 40), HANDLE, font=ImageFont.truetype(str(MONO), 32), fill=GREEN)


def _deco_announce(d, rnd):
    d.line([(MARGIN, 140), (MARGIN + 240, 140)], fill=GREEN, width=8)


def _deco_tip(d, rnd):
    # тёмная подложка под текстом, чтобы фон-код не спорил с заголовком
    d.rectangle((84, 96, W - 84, H - 150), fill=BG)
    m = 56
    d.line([(m, m + 130), (m, m), (m + 300, m)], fill=GREEN, width=6)
    d.line([(W - m, H - m - 230), (W - m, H - m - 130)], fill=GREEN, width=6)


def _deco_release(d, rnd):
    _ar(d, MARGIN, 110, 260, width=8)
    d.line([(MARGIN, 470), (W - MARGIN, 470)], fill=GREEN, width=3)


def _deco_question(d, rnd):
    cx, top = W - 280, 100
    d.arc((cx - 120, top, cx + 120, top + 240), start=180, end=60, fill=GREEN, width=10)
    d.line([(cx + 60, top + 224), (cx, top + 290), (cx, top + 370)], fill=GREEN, width=10, joint="curve")
    d.ellipse((cx - 13, top + 410, cx + 13, top + 436), fill=GREEN)


def _deco_list(d, rnd):
    d.rectangle((MARGIN, 120, MARGIN + 14, 134), fill=GREEN)


# ═══════════════════════════ шаблоны ═══════════════════════════

@dataclass
class Template:
    name: str
    about: str
    pattern: str
    deco: Callable
    top: int                 # верх текстовой области
    bottom: int              # низ текстовой области
    valign: str              # top | bottom | center
    blocks: dict[str, Block] = field(default_factory=dict)
    x: int = MARGIN
    width: int = W - 2 * MARGIN
    label_default: str = ""


def _label(max_h=48, prefix=""):
    return Block("label", MONO_BOLD, GREEN, 38, 26, max_h, upper=not prefix, prefix=prefix)


TEMPLATES: dict[str, Template] = {
    "announce": Template(
        "announce", "Анонс, новость, событие: крупный жёлтый заголовок",
        "rings", _deco_announce, top=165, bottom=H - 170, valign="top", label_default="анонс",
        blocks={
            "label": _label(),
            "title": Block("title", BOLD, YELLOW, 120, 48, 440, upper=True, gap=40, line_gap=0.14),
            "subtitle": Block("subtitle", REGULAR, WHITE, 48, 26, 260, gap=40, line_gap=0.3),
        }),
    "tip": Template(
        "tip", "Совет, туториал, разбор: метка «// совет», моноширинный подзаголовок",
        "code", _deco_tip, top=110, bottom=H - 170, valign="top", x=110, width=W - 220, label_default="совет",
        blocks={
            "label": _label(prefix="// "),
            "title": Block("title", BOLD, YELLOW, 104, 44, 420, upper=True, gap=40, line_gap=0.14),
            "subtitle": Block("subtitle", MONO, WHITE, 42, 24, 300, gap=44, line_gap=0.35),
        }),
    "release": Template(
        "release", "Релиз участника, чужая новелла: большой «АР» сверху, метка «релиз»",
        "diagonals", _deco_release, top=500, bottom=H - 170, valign="top", label_default="релиз",
        blocks={
            "title": Block("title", BOLD, YELLOW, 104, 44, 260, upper=True, line_gap=0.14),
            "subtitle": Block("subtitle", REGULAR, WHITE, 42, 24, 180, gap=28, line_gap=0.3),
        }),
    "question": Template(
        "question", "Обсуждение, вопрос к сообществу: знак вопроса линией, заголовок внизу",
        "grid", _deco_question, top=570, bottom=H - 170, valign="bottom", label_default="обсуждаем",
        blocks={
            "title": Block("title", BOLD, YELLOW, 104, 44, 280, upper=True, line_gap=0.14),
            "subtitle": Block("subtitle", REGULAR, WHITE, 42, 24, 120, gap=28, line_gap=0.3),
        }),
    "list": Template(
        "list", "Подборка, дайджест: заголовок и 2–5 пунктов (подзаголовок — пункты через перенос строки)",
        "scanlines", _deco_list, top=110, bottom=H - 170, valign="top", x=MARGIN + 34, width=W - 2 * MARGIN - 34,
        label_default="подборка",
        blocks={
            "label": _label(),
            "title": Block("title", BOLD, YELLOW, 92, 40, 260, upper=True, gap=30, line_gap=0.14),
            "items": Block("items", REGULAR, WHITE, 44, 24, 420, gap=40, line_gap=0.45),
        }),
}

# у release/question метка рисуется отдельно, не в потоке
_FIXED_LABEL = {"release": (MARGIN, 420), "question": (MARGIN, 140)}


def _layout(tpl: Template, d: ImageDraw.ImageDraw, texts: dict[str, str]):
    placed = []
    for key, blk in tpl.blocks.items():
        txt = (texts.get(key) or "").strip()
        if not txt:
            continue
        if blk.upper:
            txt = txt.upper()
        if blk.prefix:
            txt = blk.prefix + txt
        txt = _typograph(txt)
        t = _fit(txt, blk.font, tpl.width, blk.max_h, blk.min_size, blk.max_size, blk.line_gap)
        if blk.role in ("title", "subtitle") and "\n" not in txt:
            t = _balance(t, tpl.width, blk.line_gap)
        placed.append((blk, t, _height(t)))

    total = sum(h + (b.gap if i else 0) for i, (b, _, h) in enumerate(placed))
    space = tpl.bottom - tpl.top
    y = {"top": tpl.top, "bottom": tpl.bottom - total, "center": tpl.top + (space - total) // 2}[tpl.valign]
    y = max(y, tpl.top)
    for i, (blk, t, h) in enumerate(placed):
        if i:
            y += blk.gap
        d.text((tpl.x, y), t, fill=blk.color)
        y += h


# Лимиты длины: обложка — это 2–5 слов, а не пересказ поста. Подгонка кегля — страховка,
# а не повод писать длинно: длинный заголовок мельчит и читается хуже.
MAX_TITLE = 32
MAX_SUBTITLE = 70
MAX_LABEL = 14
MAX_ITEMS = 5
MAX_ITEM = 32


class CoverTextTooLong(ValueError):
    """Текст обложки длиннее лимита. Сообщение адресовано Рин: что сократить и до скольки."""


def check_cover_text(template: str, title: str, subtitle: str = "", label: str = "") -> list[str]:
    """Список замечаний по длине (пустой — всё ок)."""
    problems = []
    if len(title.strip()) > MAX_TITLE:
        problems.append(f"заголовок {len(title.strip())} символов, нужно не больше {MAX_TITLE}: оставь суть в 2–5 словах")
    if len(label.strip()) > MAX_LABEL:
        problems.append(f"метка {len(label.strip())} символов, нужно не больше {MAX_LABEL}")
    if template == "list":
        items = [s.strip(" -•\t") for s in subtitle.splitlines() if s.strip()]
        if len(items) > MAX_ITEMS:
            problems.append(f"пунктов {len(items)}, нужно не больше {MAX_ITEMS}")
        long = [i for i in items if len(i) > MAX_ITEM]
        if long:
            problems.append(f"пункты длиннее {MAX_ITEM} символов: " + "; ".join(long))
    elif len(subtitle.strip()) > MAX_SUBTITLE:
        problems.append(f"подзаголовок {len(subtitle.strip())} символов, нужно не больше {MAX_SUBTITLE}: одна короткая фраза")
    return problems


def render_cover(template: str, title: str, subtitle: str = "", label: str = "", seed: str = "") -> bytes:
    """PNG 1080×1080. template — ключ TEMPLATES. Для «list» пункты передаются в subtitle через \\n."""
    if template not in TEMPLATES:
        raise ValueError(f"нет шаблона {template!r}, есть: {', '.join(TEMPLATES)}")
    problems = check_cover_text(template, title, subtitle, label)
    if problems:
        raise CoverTextTooLong("; ".join(problems))
    tpl = TEMPLATES[template]
    rnd = random.Random(int(hashlib.sha1((seed or title).encode()).hexdigest()[:8], 16))

    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    PATTERNS[tpl.pattern](d, rnd)
    tpl.deco(d, rnd)

    label = label or tpl.label_default
    texts = {"title": title, "label": label, "subtitle": subtitle}
    if template == "list":
        items = [s.strip(" -•\t") for s in subtitle.splitlines() if s.strip()]
        texts["items"] = "\n".join(f"→ {s}" for s in items[:5])
    if template in _FIXED_LABEL:
        d.text(_FIXED_LABEL[template], label.upper(), font=ImageFont.truetype(str(MONO_BOLD), 36), fill=GREEN)

    _layout(tpl, d, texts)
    _ar_corner(d)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def templates_help() -> str:
    """Описание шаблонов для инструкций агента."""
    return "\n".join(f"- {t.name}: {t.about}" for t in TEMPLATES.values())


SAMPLES = {
    "announce": ("Новогодний джем", "Три дня, одна тема. Регистрация до 10 января"),
    "tip": ("Переходы в Ren'Py", "dissolve, ImageDissolve и свои трансформы"),
    "release": ("«Генцель и Гретель»", "Джем-новелла Андрея, сделана за четыре дня"),
    "question": ("Ren'Py или Godot?", "Делимся опытом в комментариях"),
    "list": ("Ассеты для новеллы", "фоны города\nспрайты-заготовки\nэмбиент-паки\nUI-кит для Ren'Py\nшрифты с кириллицей"),
}


if __name__ == "__main__":
    import sys

    out = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out.mkdir(parents=True, exist_ok=True)
    for name, (t, s) in SAMPLES.items():
        (out / f"{name}.png").write_bytes(render_cover(name, t, s))
    # граница лимита: ровно 32 символа должны влезть красиво
    (out / "announce_limit.png").write_bytes(render_cover("announce", "Итоги осеннего джема: 23 новеллы", "Победители и что будет зимой"))
    try:
        render_cover("announce", "Итоги осеннего джема: двадцать три новеллы и три номинации")
    except CoverTextTooLong as e:
        print("лимит сработал:", e)
    print(out)
