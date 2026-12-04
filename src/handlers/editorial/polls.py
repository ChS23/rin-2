"""Опросы Рин в беседе: callback-кнопки, подсчёт, закрытие по сроку, итог — в постоянную память.

Нативные опросы ВК ключом сообщества не создать (polls.create → error 27), поэтому
опрос — это сообщение с кнопками. Голос можно поменять. Каждый голос пишется в датулог.
"""
from __future__ import annotations

import uuid

import orjson
import structlog

from src.bot import rdb
from src.handlers.chat.datalog import _append
from src.handlers.editorial import store, vk
from src.handlers.editorial.rules import check_poll, rejection

logger = structlog.get_logger("editorial.polls")

MAX_PER_WEEK = 2


def _render(poll: dict, counts: list[int], closed: bool = False) -> str:
    total = sum(counts)
    head = ("Опрос закрыт" if closed else f"Опрос · до {store.fmt_ts(poll['ends_at'])}")
    lines = [f"{head}\n\n{poll['question']}\n"]
    for i, opt in enumerate(poll["options"]):
        lines.append(f"{i + 1}) {opt} — {counts[i]}")
    lines.append(f"\nГолосов: {total}" + ("" if closed else ". Голос можно поменять."))
    return "\n".join(lines)


def _kb(poll: dict) -> str:
    return vk.keyboard([[(opt, {"cmd": "pv", "p": poll["id"], "o": i}, "blue")]
                        for i, opt in enumerate(poll["options"])])


async def _load(pid: str) -> dict | None:
    raw = await rdb.get(store.POLL_KEY.format(id=pid))
    return orjson.loads(raw) if raw else None


async def _counts(poll: dict) -> tuple[list[int], dict[str, int]]:
    votes = {k: int(v) for k, v in (await rdb.hgetall(store.POLL_VOTES.format(id=poll["id"]))).items()}
    counts = [0] * len(poll["options"])
    for idx in votes.values():
        if 0 <= idx < len(counts):
            counts[idx] += 1
    return counts, votes


async def start_poll(question: str, options: list[str], hours: float) -> str:
    """Проверить по правилам и запустить. Возвращает ответ для Рин."""
    question = question.strip()
    options = [o.strip() for o in options if o.strip()]
    problems = check_poll(question, options, hours)

    open_ids = await rdb.smembers(store.POLLS_OPEN)
    if open_ids:
        problems.append("уже идёт другой опрос — дождись, пока он закроется")
    week_ago = store.ts() - 7 * 86400
    await rdb.zremrangebyscore(store.POLLS_RECENT, 0, week_ago)
    if await rdb.zcard(store.POLLS_RECENT) >= MAX_PER_WEEK:
        problems.append(f"за неделю уже было {MAX_PER_WEEK} опроса — это максимум")
    if problems:
        _append("editorial", {"ts": store.ts(), "event": "poll_rejected", "question": question,
                              "options": options, "hours": hours, "problems": problems})
        return rejection(problems, "poll")

    poll = {"id": uuid.uuid4().hex[:8], "question": question, "options": options,
            "created": store.ts(), "ends_at": store.ts() + hours * 3600, "peer_id": vk.CHAT_PEER_ID}
    cmid = await vk.send_chat(_render(poll, [0] * len(options)), kb=_kb(poll))
    poll["cmid"] = cmid
    await rdb.set(store.POLL_KEY.format(id=poll["id"]), orjson.dumps(poll))
    await rdb.sadd(store.POLLS_OPEN, poll["id"])
    await rdb.zadd(store.POLLS_RECENT, {poll["id"]: poll["created"]})
    _append("editorial", {"ts": store.ts(), "event": "poll_started", **poll})
    await logger.ainfo("Опрос запущен", poll_id=poll["id"], question=question)
    return (f"Опрос отправлен в беседу, закроется {store.fmt_ts(poll['ends_at'])}. "
            "Итог ты увидишь сама и коротко на него отреагируешь — сейчас в ответе про опрос можно одной фразой или вообще не писать.")


async def on_vote(pid: str, option: int, user_id: int) -> str:
    """Нажатие кнопки варианта. Возвращает текст снэкбара."""
    poll = await _load(pid)
    if not poll or pid not in await rdb.smembers(store.POLLS_OPEN):
        return "Опрос уже закрыт"
    if not 0 <= option < len(poll["options"]):
        return "Такого варианта нет"
    key = store.POLL_VOTES.format(id=pid)
    prev = await rdb.hget(key, str(user_id))
    await rdb.hset(key, str(user_id), option)
    counts, _ = await _counts(poll)
    await vk.edit(poll["peer_id"], poll.get("cmid"), _render(poll, counts), kb=_kb(poll))
    _append("editorial", {"ts": store.ts(), "event": "poll_vote", "poll_id": pid, "user_id": user_id,
                          "option": option, "previous": int(prev) if prev is not None else None})
    return f"Голос: {poll['options'][option]}" if prev is None else f"Голос изменён: {poll['options'][option]}"


def _summary(poll: dict, counts: list[int]) -> str:
    total = sum(counts)
    pairs = sorted(zip(poll["options"], counts), key=lambda x: -x[1])
    res = ", ".join(f"{o} — {c}" for o, c in pairs)
    return f"{store.now().strftime('%d.%m')} «{poll['question']}»: {res} (всего {total})"


async def close_due() -> list[dict]:
    """Закрыть опросы с истёкшим сроком. Возвращает [{poll, counts, summary}] для реакции Рин."""
    closed = []
    for pid in await rdb.smembers(store.POLLS_OPEN):
        poll = await _load(pid)
        if not poll:
            await rdb.srem(store.POLLS_OPEN, pid)
            continue
        if poll["ends_at"] > store.ts():
            continue
        counts, votes = await _counts(poll)
        await rdb.srem(store.POLLS_OPEN, pid)
        text = _render(poll, counts, closed=True)
        if not await vk.edit(poll["peer_id"], poll.get("cmid"), text, kb=vk.EMPTY_KEYBOARD):
            await vk.send_chat(text)          # старое сообщение уже не поправить — итог новым
        summary = _summary(poll, counts)
        await rdb.rpush(store.OPINIONS, summary)
        await rdb.ltrim(store.OPINIONS, -store.OPINIONS_MAX, -1)
        _append("editorial", {"ts": store.ts(), "event": "poll_closed", "poll_id": pid,
                              "question": poll["question"], "options": poll["options"],
                              "counts": counts, "votes": votes})
        await logger.ainfo("Опрос закрыт", poll_id=pid, counts=counts)
        closed.append({"poll": poll, "counts": counts, "summary": summary})
    return closed


async def get_opinions(n: int = 6) -> list[str]:
    return await rdb.lrange(store.OPINIONS, -n, -1)
