"""Инструменты редакции для агента Рин: правила, идеи, черновики постов, опросы."""
from __future__ import annotations

from agents import function_tool

from src.handlers.editorial import polls, posts, store
from src.handlers.editorial.cover import MAX_SUBTITLE, MAX_TITLE, templates_help
from src.handlers.editorial.rules import rules_for_prompt


@function_tool
def group_rules() -> str:
    """Правила ведения группы «Альянс разработчиков», правила опросов, твой слог в постах и чек-лист,
    чтобы текст не звучал как нейросеть. Прочитай ПЕРЕД каждым опросом и каждым черновиком поста."""
    return rules_for_prompt()


@function_tool
async def start_poll(question: str, options: list[str], hours: float = 24) -> str:
    """Запустить опрос в беседе: сообщение с кнопками, голос можно поменять.
    question — короткий нейтральный вопрос; options — от 2 до 6 вариантов, каждый до 40 символов;
    hours — сколько идёт опрос, от 1 до 168 (обычно 24–48). Сначала прочитай group_rules.
    Если правила нарушены, опрос не уйдёт, а ты получишь замечания — исправь и вызови ещё раз.
    Когда опрос закроется, итог попадёт в твою память и ты отреагируешь на него в беседе."""
    return await polls.start_poll(question, options, hours)


@function_tool
def save_post_idea(title: str, notes: str, links: list[str] | None = None) -> str:
    """Записать идею поста для стены «Альянса» в свою папку идей (или дополнить существующую с тем же названием).
    notes — зачем пост, что в нём будет, что ещё проверить; links — ссылки, которые ты нашла."""
    slug = store.save_idea(title, notes, links)
    return f"Идея записана: {slug}"


@function_tool
def list_post_ideas() -> str:
    """Список твоих идей для постов, черновики в работе и что уже выходило на стене."""
    ideas = store.list_ideas()
    out = ["Идеи:"] + ([f"- {s}: {t}" for s, t in ideas] or ["- пока нет"])
    out += ["", "Черновики:", posts.drafts_overview()]
    pub = store.published_titles()
    out += ["", "Уже выходило:"] + ([f"- {t}" for t in pub] or ["- пока ничего"])
    return "\n".join(out)


@function_tool
def read_post_idea(slug: str) -> str:
    """Прочитать идею целиком по её имени из list_post_ideas."""
    return store.read_idea(slug) or f"Идеи {slug} нет"


@function_tool
async def propose_post(text: str, cover_template: str, cover_title: str, cover_subtitle: str = "",
                       sources: list[str] | None = None, needs_source: bool = True,
                       idea: str = "", draft_id: str = "") -> str:
    """Вынести черновик поста на голосование в беседу (полное описание — в description ниже)."""
    return await posts.propose(text, cover_template, cover_title, cover_subtitle, sources, needs_source, idea, draft_id)


propose_post.description = (
    "Вынести черновик поста для стены «Альянса разработчиков» на голосование в беседу. "
    "Сначала прочитай group_rules и проверь факты через web_search/read_url — свежие, на сегодняшнюю дату. "
    f"text — сам пост (300–900 знаков, твоим слогом); cover_title — заголовок обложки (до {MAX_TITLE} символов, 2–5 слов); "
    f"cover_subtitle — до {MAX_SUBTITLE} символов; sources — ссылки, которые ты открыла; needs_source=false только "
    "для поста-вопроса без фактов; idea — имя идеи из папки; draft_id — если переписываешь черновик после неудачного раунда. "
    "Шаблоны обложек (cover_template):\n" + templates_help() +
    "\nПубликация — после 3 голосов «за» и 30 минут на отмену у админа. Один черновик — максимум два раунда."
)

editorial_tools = [group_rules, start_poll, save_post_idea, list_post_ideas, read_post_idea, propose_post]
