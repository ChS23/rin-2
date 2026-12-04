"""Хранилище редакции Рин: папки с идеями и черновиками + состояние опросов в Valkey.

/app/data/editorial/            (том rin-2_bot_data, переживает пересборку)
  ideas/<slug>.md               идея: тема, зачем, ссылки, заметки
  drafts/<id>/post.md           черновик на голосовании или доработке
  drafts/<id>/cover.png
  drafts/<id>/meta.json         источники, обложка, раунды, голоса, замечания, статус
  published/<id>/...            вышедшие (meta.json хранит ссылку на пост)
  rejected/<id>/...             не прошедшие или отменённые (meta.json хранит причину)

Голоса за черновики лежат в meta.json (файл — единственный источник правды по черновику),
опросы — в Valkey: они короткоживущие, а итог уходит в rin:opinions и в датулог.
"""
from __future__ import annotations

import datetime
import os
import re
import shutil
import uuid
from pathlib import Path

import orjson

ROOT = Path(os.getenv("EDITORIAL_DIR", "/app/data/editorial"))
IDEAS, DRAFTS, PUBLISHED, REJECTED = (ROOT / n for n in ("ideas", "drafts", "published", "rejected"))

MSK = datetime.timezone(datetime.timedelta(hours=3))

# Valkey-ключи
POLL_KEY = "rin:poll:{id}"              # json опроса
POLL_VOTES = "rin:poll:{id}:votes"      # hash user_id -> индекс варианта
POLLS_OPEN = "rin:polls:open"           # set id открытых
POLLS_RECENT = "rin:polls:recent"       # zset id -> ts создания (лимит в неделю)
OPINIONS = "rin:opinions"               # list итогов опросов (в промпт)
OPINIONS_MAX = 20
LAST_PROPOSAL = "rin:editorial:last_proposal"   # ts последнего выноса черновика
PAUSED = "rin:editorial:paused"                 # флаг паузы редакторской смены


def now() -> datetime.datetime:
    return datetime.datetime.now(MSK)


def ts() -> float:
    return now().timestamp()


def fmt_ts(t: float) -> str:
    return datetime.datetime.fromtimestamp(t, MSK).strftime("%d.%m %H:%M")


def ensure_dirs():
    for d in (IDEAS, DRAFTS, PUBLISHED, REJECTED):
        d.mkdir(parents=True, exist_ok=True)


def slugify(title: str) -> str:
    tr = str.maketrans("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                       "abvgdeejziiklmnoprstufhccss_y_eua")
    s = title.lower().translate(tr)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return (s[:40] or "idea").strip("-")


def new_id() -> str:
    return now().strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:6]


# ═══════════════════════════ идеи ═══════════════════════════

def save_idea(title: str, notes: str, links: list[str] | None = None) -> str:
    ensure_dirs()
    slug = slugify(title)
    path = IDEAS / f"{slug}.md"
    stamp = now().strftime("%d.%m.%Y")
    if path.exists():
        body = path.read_text(encoding="utf-8").rstrip() + f"\n\n## Дополнено {stamp}\n{notes.strip()}\n"
    else:
        body = f"# {title.strip()}\n\nЗаписано: {stamp}\n\n{notes.strip()}\n"
    if links:
        body += "\nСсылки:\n" + "\n".join(f"- {u}" for u in links) + "\n"
    path.write_text(body, encoding="utf-8")
    return slug


def list_ideas() -> list[tuple[str, str]]:
    ensure_dirs()
    out = []
    for p in sorted(IDEAS.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
        first = p.read_text(encoding="utf-8").splitlines()[0:1]
        out.append((p.stem, first[0].lstrip("# ").strip() if first else p.stem))
    return out


def read_idea(slug: str) -> str | None:
    for name in (slug, slugify(slug)):
        p = IDEAS / f"{name}.md"
        if p.exists():
            return p.read_text(encoding="utf-8")
    return None


def drop_idea(slug: str):
    p = IDEAS / f"{slug}.md"
    if p.exists():
        p.unlink()


# ═══════════════════════════ черновики ═══════════════════════════

def draft_dir(draft_id: str) -> Path | None:
    for base in (DRAFTS, PUBLISHED, REJECTED):
        d = base / draft_id
        if d.is_dir():
            return d
    return None


def load_draft(draft_id: str) -> dict | None:
    d = draft_dir(draft_id)
    if not d or not (d / "meta.json").exists():
        return None
    meta = orjson.loads((d / "meta.json").read_bytes())
    meta["text"] = (d / "post.md").read_text(encoding="utf-8") if (d / "post.md").exists() else ""
    return meta


def save_draft(meta: dict, text: str | None = None, cover: bytes | None = None) -> Path:
    ensure_dirs()
    d = draft_dir(meta["id"]) or (DRAFTS / meta["id"])
    d.mkdir(parents=True, exist_ok=True)
    if text is not None:
        (d / "post.md").write_text(text, encoding="utf-8")
    if cover is not None:
        (d / "cover.png").write_bytes(cover)
    clean = {k: v for k, v in meta.items() if k != "text"}
    (d / "meta.json").write_bytes(orjson.dumps(clean, option=orjson.OPT_INDENT_2))
    return d


def move_draft(draft_id: str, to: Path):
    d = draft_dir(draft_id)
    if d and d.parent != to:
        to.mkdir(parents=True, exist_ok=True)
        shutil.move(str(d), str(to / draft_id))


def cover_bytes(draft_id: str) -> bytes | None:
    d = draft_dir(draft_id)
    p = d / "cover.png" if d else None
    return p.read_bytes() if p and p.exists() else None


def drafts_with_status(*statuses: str) -> list[dict]:
    ensure_dirs()
    out = []
    for d in DRAFTS.iterdir():
        m = load_draft(d.name)
        if m and (not statuses or m.get("status") in statuses):
            out.append(m)
    return sorted(out, key=lambda m: m.get("created", 0))


def published_times() -> list[float]:
    """Когда выходили посты (по убыванию)."""
    ensure_dirs()
    out = []
    for d in PUBLISHED.iterdir():
        m = load_draft(d.name)
        if m and m.get("published_at"):
            out.append(float(m["published_at"]))
    return sorted(out, reverse=True)


def published_titles(n: int = 15) -> list[str]:
    ensure_dirs()
    items = []
    for d in PUBLISHED.iterdir():
        m = load_draft(d.name)
        if m:
            items.append((m.get("published_at", 0), f"{fmt_ts(m.get('published_at', 0))} {m.get('cover', {}).get('title', '')}"))
    return [t for _, t in sorted(items, reverse=True)[:n]]
