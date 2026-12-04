"""Посты Рин на стену «Альянса разработчиков»: черновик → голосование в беседе → вето админа → публикация.

Жизненный цикл черновика (meta.json → status):
  voting      вынесен в беседу, идёт голосование (до VOTE_HOURS часов)
  revise      раунд не набрал голосов, можно переписать и вынести ещё раз (если раундов < MAX_ROUNDS)
  approved    набрал голоса, ждёт VETO_MINUTES — админ может отменить или выпустить сразу
  publish_failed  ВК не принял публикацию — ждёт решения админа
  published   вышел (папка published/)
  rejected    не прошёл / отменён (папка rejected/)
"""
from __future__ import annotations

import structlog

from src.bot import rdb
from src.handlers.chat.datalog import _append
from src.handlers.editorial import store, vk
from src.handlers.editorial.cover import CoverTextTooLong, check_cover_text, render_cover, TEMPLATES
from src.handlers.editorial.rules import check_post, rejection

logger = structlog.get_logger("editorial.posts")

VOTES_NEEDED = 3
MAX_ROUNDS = 2
VOTE_HOURS = 48
VETO_MINUTES = 30
COOLDOWN_HOURS = 24
MAX_POSTS_PER_WEEK = 2      # постов на стене за любые 7 дней
MIN_GAP_HOURS = 48          # минимум между публикациями


def next_slot() -> float | None:
    """Когда можно выносить следующий черновик по лимиту стены. None — уже можно."""
    times = store.published_times()
    now = store.ts()
    waits = []
    if times:
        waits.append(times[0] + MIN_GAP_HOURS * 3600)
    week = [t for t in times if t > now - 7 * 86400]
    if len(week) >= MAX_POSTS_PER_WEEK:
        waits.append(sorted(week)[len(week) - MAX_POSTS_PER_WEEK] + 7 * 86400)
    slot = max(waits) if waits else 0
    return slot if slot > now else None


def _tally(meta: dict) -> tuple[int, int]:
    v = meta.get("votes", {}).get(str(meta.get("round", 1)), {})
    return sum(1 for x in v.values() if x > 0), sum(1 for x in v.values() if x < 0)


def _chat_text(meta: dict, closed_note: str = "") -> str:
    """Пост в рамке, под ним — отдельный блок голосования, чтобы его было видно сразу."""
    up, down = _tally(meta)
    line = "━━━━━━━━━━━━━━"
    if closed_note:
        vote = f"🗳 {closed_note}"
    else:
        vote = (f"🗳 Голосование, раунд {meta['round']} из {MAX_ROUNDS}, до {store.fmt_ts(meta['vote_until'])}\n"
                f"За: {up} из {VOTES_NEEDED}. Против: {down}\n"
                f"Жмите кнопки ниже. Чтобы пост вышел, нужно {VOTES_NEEDED} «за» и больше «за», чем «против». "
                "Замечания пишите в беседу, я перепишу.")
    return (f"📝 Черновик поста для «Альянса разработчиков»\n{line}\n\n"
            f"{vk.signed(meta['text'])}\n\n{line}\n{vote}")


def _vote_kb(meta: dict) -> str:
    up, down = _tally(meta)
    d = meta["id"]
    return vk.keyboard([[(f"За ({up})", {"cmd": "dv", "d": d, "v": 1}, "green"),
                         (f"Против ({down})", {"cmd": "dv", "d": d, "v": -1}, "red")]])


def _admin_kb(meta: dict, failed: bool = False) -> str:
    d = meta["id"]
    if failed:
        return vk.keyboard([[("Выпустить без обложки", {"cmd": "dz", "d": d, "a": "nocover"}, "blue")],
                            [("Отменить", {"cmd": "dz", "d": d, "a": "veto"}, "red")]])
    return vk.keyboard([[("Выпустить сейчас", {"cmd": "dz", "d": d, "a": "now"}, "green"),
                         ("Отменить", {"cmd": "dz", "d": d, "a": "veto"}, "red")]])


def _log(event: str, meta: dict, **extra):
    _append("editorial", {"ts": store.ts(), "event": event, "draft_id": meta.get("id"),
                          "round": meta.get("round"), "status": meta.get("status"), **extra})


# ═══════════════════════════ вынос черновика ═══════════════════════════

async def propose(text: str, cover_template: str, cover_title: str, cover_subtitle: str = "",
                  sources: list[str] | None = None, needs_source: bool = True,
                  idea: str = "", draft_id: str = "") -> str:
    """Проверить и вынести черновик в беседу. draft_id — переписать уже существующий (раунд 2)."""
    text = text.strip()
    problems = check_post(text, sources, needs_source)
    if cover_template not in TEMPLATES:
        problems.append(f"нет шаблона обложки {cover_template!r}: есть {', '.join(TEMPLATES)}")
    else:
        problems += [f"обложка: {p}" for p in check_cover_text(cover_template, cover_title, cover_subtitle)]

    meta = None
    if draft_id:
        meta = store.load_draft(draft_id)
        if not meta or not (store.DRAFTS / draft_id).is_dir():
            problems.append(f"черновика {draft_id} нет среди текущих")
        elif meta["status"] != "revise":
            problems.append(f"черновик {draft_id} сейчас в статусе {meta['status']}: переписать можно только после неудачного раунда")
        elif meta["round"] >= MAX_ROUNDS:
            problems.append(f"черновик уже выносился {MAX_ROUNDS} раза — это максимум, возьми другую идею")
    else:
        last = await rdb.get(store.LAST_PROPOSAL)
        if last and store.ts() - float(last) < COOLDOWN_HOURS * 3600:
            problems.append(f"новый черновик можно выносить не чаще раза в {COOLDOWN_HOURS} ч "
                            f"(следующий — после {store.fmt_ts(float(last) + COOLDOWN_HOURS * 3600)})")
    slot = next_slot()
    if slot:
        problems.append(f"на стене уже хватает постов: не больше {MAX_POSTS_PER_WEEK} в неделю и не чаще раза в "
                        f"{MIN_GAP_HOURS // 24} дня. Следующий черновик можно выносить после {store.fmt_ts(slot)} — "
                        "а пока запиши идею через save_post_idea")
    if store.drafts_with_status("voting", "approved", "publish_failed"):
        problems.append("в беседе уже есть черновик на голосовании или перед публикацией — дождись итога")

    if problems:
        _log("draft_rejected_by_rules", {"id": draft_id or None}, problems=problems, text=text)
        return rejection(problems, "post")

    try:
        cover = render_cover(cover_template, cover_title, cover_subtitle, seed=draft_id or cover_title)
    except CoverTextTooLong as e:
        return rejection([f"обложка: {e}"], "post")

    if meta:
        meta["round"] += 1
    else:
        meta = {"id": store.new_id(), "round": 1, "created": store.ts(), "idea": idea or None,
                "votes": {}, "history": []}
    meta.update({
        "status": "voting", "sources": sources or [], "needs_source": needs_source,
        "cover": {"template": cover_template, "title": cover_title, "subtitle": cover_subtitle},
        "proposed_at": store.ts(), "vote_until": store.ts() + VOTE_HOURS * 3600, "text": text,
    })
    meta["votes"][str(meta["round"])] = {}
    meta["history"].append({"round": meta["round"], "ts": store.ts(), "text": text})

    photo = await vk.upload_chat_photo(cover)
    meta["chat_cmid"] = await vk.send_chat(_chat_text(meta), kb=_vote_kb(meta), attachment=photo)
    meta["chat_photo"] = photo
    store.save_draft(meta, text=text, cover=cover)
    await rdb.set(store.LAST_PROPOSAL, store.ts())
    _log("draft_proposed", meta, text=text, cover=meta["cover"], sources=meta["sources"])
    await logger.ainfo("Черновик вынесен", draft_id=meta["id"], round=meta["round"])
    return (f"Черновик {meta['id']} вынесен в беседу (раунд {meta['round']} из {MAX_ROUNDS}), голосование до "
            f"{store.fmt_ts(meta['vote_until'])}. В ответе можно одной фразой позвать проголосовать — не пересказывай пост.")


# ═══════════════════════════ голоса ═══════════════════════════

async def on_vote(draft_id: str, value: int, user_id: int) -> str:
    meta = store.load_draft(draft_id)
    if not meta or meta.get("status") != "voting":
        return "Голосование по этому черновику закрыто"
    if user_id <= 0:
        return "Голосуют люди"
    rnd = str(meta["round"])
    votes = meta["votes"].setdefault(rnd, {})
    prev = votes.get(str(user_id))
    votes[str(user_id)] = 1 if value > 0 else -1
    up, down = _tally(meta)
    _log("draft_vote", meta, user_id=user_id, value=votes[str(user_id)], previous=prev)

    if up >= VOTES_NEEDED and up > down:
        meta["status"] = "approved"
        meta["approved_at"] = store.ts()
        meta["publish_at"] = store.ts() + VETO_MINUTES * 60
        store.save_draft(meta)
        note = (f"Черновик набрал голоса: за {up}, против {down}. "
                f"Выйдет на стене «Альянса» в {store.fmt_ts(meta['publish_at'])}, если админ не отменит.")
        await vk.edit(vk.CHAT_PEER_ID, meta.get("chat_cmid"), _chat_text(meta, note), kb=vk.EMPTY_KEYBOARD,
                      attachment=meta.get("chat_photo"))
        meta["admin_msgs"] = await vk.dm_admins(
            f"Черновик {meta['id']} одобрен беседой (за {up}, против {down}). "
            f"Выйдет в {store.fmt_ts(meta['publish_at'])}.\n\n{meta['text']}",
            kb=_admin_kb(meta), attachment=meta.get("chat_photo"))
        store.save_draft(meta)
        _log("draft_approved", meta, up=up, down=down)
        return "Голос учтён, черновик набрал голоса"

    store.save_draft(meta)
    await vk.edit(vk.CHAT_PEER_ID, meta.get("chat_cmid"), _chat_text(meta), kb=_vote_kb(meta),
                  attachment=meta.get("chat_photo"))
    return "Голос учтён" if prev is None else "Голос изменён"


# ═══════════════════════════ админ ═══════════════════════════

async def on_admin(draft_id: str, action: str, user_id: int) -> str:
    if user_id not in vk.ADMIN_IDS:
        return "Это кнопка для админа"
    meta = store.load_draft(draft_id)
    if not meta or meta.get("status") not in ("approved", "publish_failed"):
        return "Этот черновик уже не ждёт решения"
    if action == "veto":
        await _reject(meta, f"отменён админом ({user_id})")
        await vk.send_chat(f"Черновик «{meta['cover']['title']}» не выйдет: админ отменил публикацию.")
        return "Отменено"
    if action in ("now", "nocover"):
        ok, msg = await _publish(meta, with_cover=(action != "nocover"))
        return "Опубликовано" if ok else f"Не вышло: {msg[:80]}"
    return "Неизвестное действие"


# ═══════════════════════════ публикация и сроки ═══════════════════════════

async def _reject(meta: dict, reason: str):
    meta["status"] = "rejected"
    meta["rejected_at"] = store.ts()
    meta["reason"] = reason
    store.save_draft(meta)
    store.move_draft(meta["id"], store.REJECTED)
    _log("draft_rejected", meta, reason=reason)


async def _publish(meta: dict, with_cover: bool = True) -> tuple[bool, str]:
    try:
        url = await vk.publish_to_wall(meta["text"], store.cover_bytes(meta["id"]), with_cover=with_cover)
    except Exception as e:
        meta["status"] = "publish_failed"
        meta["publish_error"] = str(e)
        store.save_draft(meta)
        _log("publish_failed", meta, error=str(e), with_cover=with_cover)
        await vk.dm_admins(f"Не удалось опубликовать черновик {meta['id']}: {e}", kb=_admin_kb(meta, failed=True))
        await logger.aerror("Публикация не удалась", draft_id=meta["id"], error=str(e))
        return False, str(e)
    meta["status"] = "published"
    meta["published_at"] = store.ts()
    meta["url"] = url
    store.save_draft(meta)
    store.move_draft(meta["id"], store.PUBLISHED)
    if meta.get("idea"):
        store.drop_idea(meta["idea"])
    _log("published", meta, url=url, with_cover=with_cover)
    await vk.send_chat(f"Вышло на стене «Альянса»: {url}")
    await logger.ainfo("Пост опубликован", draft_id=meta["id"], url=url)
    return True, url


async def tick() -> list[dict]:
    """Раз в несколько минут: закрыть просроченные голосования, выпустить одобренные.
    Возвращает события, на которые Рин стоит отреагировать в беседе."""
    events = []
    for meta in store.drafts_with_status("voting"):
        if meta["vote_until"] > store.ts():
            continue
        up, down = _tally(meta)
        if meta["round"] < MAX_ROUNDS:
            meta["status"] = "revise"
            store.save_draft(meta)
            note = f"Голосование закрыто: за {up}, против {down}. Не хватило, перепишу по замечаниям."
            _log("round_failed", meta, up=up, down=down)
        else:
            await _reject(meta, f"не набрал голосов за {MAX_ROUNDS} раунда (последний: за {up}, против {down})")
            note = f"Голосование закрыто: за {up}, против {down}. Это был второй раунд, черновик уходит в архив."
        await vk.edit(vk.CHAT_PEER_ID, meta.get("chat_cmid"), _chat_text(meta, note), kb=vk.EMPTY_KEYBOARD,
                      attachment=meta.get("chat_photo"))
        events.append({"draft": meta, "up": up, "down": down, "final": meta["round"] >= MAX_ROUNDS})
    for meta in store.drafts_with_status("approved"):
        if meta.get("publish_at", 0) <= store.ts():
            await _publish(meta)
    return events


def drafts_overview() -> str:
    lines = []
    for m in store.drafts_with_status():
        up, down = _tally(m)
        lines.append(f"- {m['id']} [{m['status']}, раунд {m['round']}/{MAX_ROUNDS}, за {up} / против {down}] "
                     f"«{m['cover']['title']}»")
    return "\n".join(lines) or "черновиков нет"
