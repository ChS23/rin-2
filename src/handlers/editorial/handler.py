"""Редакция Рин: нажатия кнопок, сроки опросов и черновиков, её реакции, еженедельная смена."""
from __future__ import annotations

import asyncio

import structlog
from vkbottle import GroupEventType
from vkbottle.bot import BotLabeler, MessageEvent

from src.bot import rdb
from src.handlers.checkin import ai_lock, scheduler
from src.handlers.editorial import polls, posts, store, vk
from src.handlers.editorial.rules import rules_for_prompt

logger = structlog.get_logger("editorial.handler")
labeler = BotLabeler()


# ═══════════════════════════ кнопки ═══════════════════════════

@labeler.raw_event(GroupEventType.MESSAGE_EVENT, dataclass=MessageEvent)
async def on_button(event: MessageEvent):
    """Один обработчик на все callback-кнопки: правила vkbottle для payload рассчитаны на
    сообщения (у события нет get_payload_json), поэтому разбираем payload сами."""
    p = event.payload or {}
    cmd = p.get("cmd") if isinstance(p, dict) else None
    try:
        if cmd == "pv":
            text = await polls.on_vote(str(p.get("p")), int(p.get("o", -1)), event.user_id)
        elif cmd == "dv":
            text = await posts.on_vote(str(p.get("d")), int(p.get("v", 0)), event.user_id)
        elif cmd == "dz":
            text = await posts.on_admin(str(p.get("d")), str(p.get("a")), event.user_id)
        else:
            await event.send_empty_answer()
            return
    except Exception as e:
        await logger.aerror("Ошибка кнопки", cmd=cmd, error=str(e))
        text = "Что-то сломалось, попробуй ещё раз"
    try:
        await event.show_snackbar(text[:90])
    except Exception as e:
        await logger.awarn("Не удалось ответить на нажатие", error=str(e))


# ═══════════════════════════ реакции Рин ═══════════════════════════

async def rin_says(prompt: str, trigger: str):
    """Прогнать chat_agent на служебном поводе и отправить её ответ в беседу."""
    from src.handlers.chat.agents import chat_agent
    from src.handlers.chat.datalog import new_turn
    from src.handlers.chat.handler import GROUP_ID
    from src.handlers.chat.memory import record_message
    from src.handlers.chat.tools import PENDING_FILE_KEY
    from src.handlers.chat.utils import _sanitize_chat_text, parse_response, resolve_user_name
    from src.utils import run_agent_streamed

    new_turn(trigger, vk.CHAT_PEER_ID)
    try:
        async with ai_lock:
            await rdb.delete(PENDING_FILE_KEY)
            result = await asyncio.wait_for(run_agent_streamed(chat_agent, prompt, max_turns=20), timeout=600)
            await rdb.delete(PENDING_FILE_KEY)
    except Exception as e:
        await logger.awarn("Редакция: Рин не ответила", trigger=trigger, error=str(e))
        return
    r = parse_response(result.final_output)
    text = _sanitize_chat_text(r.text or "")
    if not text:
        return
    await vk.send_chat(text)
    await record_message(vk.CHAT_PEER_ID, -GROUP_ID, text, resolve_user_name)


@scheduler.scheduled_job(trigger="interval", minutes=5)
async def editorial_tick():
    try:
        closed = await polls.close_due()
        events = await posts.tick()
    except Exception as e:
        await logger.aerror("Редакция: ошибка тика", error=str(e))
        return
    for c in closed:
        await rin_says(
            "Закрылся твой опрос в беседе. Итог: " + c["summary"] + ".\n"
            "Коротко отреагируй в беседе (1–2 предложения, своим голосом): что из этого поняла и что с этим сделаешь. "
            "Не пересказывай цифры списком — люди их видят. Если голосов почти нет, так и скажи, без обиды.",
            "editorial:poll_closed")
    for ev in events:
        d = ev["draft"]
        if ev["final"]:
            prompt = (f"Твой черновик поста «{d['cover']['title']}» второй раз не набрал голосов (за {ev['up']}, против {ev['down']}) "
                      "и ушёл в архив. Одной фразой отреагируй в беседе, легко, без обиды и без оправданий.")
        else:
            prompt = (f"Голосование по твоему черновику «{d['cover']['title']}» закрылось: за {ev['up']}, против {ev['down']} — не хватило. "
                      f"Посмотри замечания в беседе. Если есть что поправить — перепиши и вынеси ещё раз через propose_post "
                      f"с draft_id=\"{d['id']}\" (это последний раунд). Если замечаний нет или тема не зашла — просто коротко скажи об этом.")
        await rin_says(prompt, "editorial:round_closed")


# ═══════════════════════════ редакторская смена ═══════════════════════════

@scheduler.scheduled_job(trigger="cron", day_of_week="wed", hour=19, minute=0)
async def editorial_session():
    """Раз в неделю Рин сама готовит пост: берёт идею или находит тему, проверяет факты, выносит черновик."""
    if await rdb.exists(store.PAUSED):
        await logger.ainfo("Редакция: смена пропущена — пауза")
        return
    if store.drafts_with_status("voting", "approved", "publish_failed"):
        await logger.ainfo("Редакция: смена пропущена — черновик ещё на голосовании")
        return
    if posts.next_slot():
        await logger.ainfo("Редакция: смена пропущена — лимит постов на неделю")
        return
    revise = store.drafts_with_status("revise")
    opinions = await polls.get_opinions()
    extra = ""
    if revise:
        extra = ("\nЕсть черновик после неудачного раунда — можешь переписать его по замечаниям (draft_id): "
                 + ", ".join(f"{m['id']} «{m['cover']['title']}»" for m in revise))
    prompt = (
        f"Сегодня {store.now().strftime('%d.%m.%Y')}. Редакторская смена: подготовь пост для стены «Альянса разработчиков».\n\n"
        f"{rules_for_prompt()}\n\n"
        "Как работаешь:\n"
        "1. list_post_ideas — посмотри свои идеи и что уже выходило, не повторяйся.\n"
        "2. Возьми идею или найди свежую тему через web_search (дата подставится сама), открой источники через read_url.\n"
        "3. Если тема хорошая, но не готова — save_post_idea и на этом всё.\n"
        "4. Если готова — напиши пост своим слогом и вынеси propose_post. Замечания проверки — исправь и вызови снова.\n"
        + (f"\nЧто беседа думала в твоих опросах:\n" + "\n".join(f"- {o}" for o in opinions) if opinions else "")
        + extra
        + "\n\nВ text ответа — одна короткая фраза в беседу про черновик (или пустая строка, если ничего не вынесла)."
    )
    await rin_says(prompt, "editorial:session")
