"""Тонкая прослойка над VK API для редакции: отправка в беседу, правка, фото, кнопки, личка админам."""
from __future__ import annotations

import os
import random

import orjson
import structlog
from vkbottle import API, Callback, Keyboard, KeyboardButtonColor
from vkbottle.tools import PhotoMessageUploader

from src.bot import api

logger = structlog.get_logger("editorial.vk")

CHAT_PEER_ID = 2000000001

# Куда публикуем: «Альянс разработчиков» (da_helper). Ключ сообщества с правом «стена»
# выдаёт админ da_helper; без него публикация выключена, а голосование работает.
DA_GROUP_ID = int(os.getenv("DA_GROUP_ID", "195811361"))
DA_TOKEN = os.getenv("DA_VK_TOKEN", "")
da_api = API(token=DA_TOKEN) if DA_TOKEN else None

# Подпись под каждым постом на стене: ссылка на сообщество Рин (club204871130 = @rinchan_bot).
SIGNATURE = os.getenv("EDITORIAL_SIGNATURE", "Редактор — [club204871130|@rinchan_bot]")


def signed(text: str) -> str:
    return f"{text.rstrip()}\n\n{SIGNATURE}" if SIGNATURE else text


ADMIN_IDS = [int(x) for x in os.getenv("EDITORIAL_ADMIN_IDS", "326129427").split(",") if x.strip()]


def keyboard(rows: list[list[tuple[str, dict, str | None]]]) -> str:
    """rows: [[(подпись, payload, цвет|None), ...], ...] → inline-клавиатура из callback-кнопок."""
    kb = Keyboard(inline=True)
    for i, row in enumerate(rows):
        if i:
            kb.row()
        for label, payload, color in row:
            color_enum = {"green": KeyboardButtonColor.POSITIVE, "red": KeyboardButtonColor.NEGATIVE,
                          "blue": KeyboardButtonColor.PRIMARY}.get(color or "", KeyboardButtonColor.SECONDARY)
            kb.add(Callback(label[:40], payload=payload), color=color_enum)
    return kb.get_json()


EMPTY_KEYBOARD = orjson.dumps({"buttons": [], "inline": True}).decode()


async def send_chat(text: str, kb: str | None = None, attachment: str | None = None,
                    peer_id: int = CHAT_PEER_ID) -> int | None:
    """Отправить в беседу/личку, вернуть conversation_message_id (нужен для правки)."""
    resp = await api.messages.send(peer_ids=[peer_id], message=text, keyboard=kb,
                                   attachment=attachment, random_id=random.getrandbits(31))
    return resp[0].conversation_message_id if resp else None


async def edit(peer_id: int, cmid: int | None, text: str, kb: str | None = None,
               attachment: str | None = None) -> bool:
    """Поправить своё сообщение. ВК разрешает правку ограниченное время — при отказе
    не падаем, а возвращаем False: вызывающий решит, слать ли новое сообщение."""
    if not cmid:
        return False
    try:
        await api.messages.edit(peer_id=peer_id, conversation_message_id=cmid, message=text,
                                keyboard=kb, attachment=attachment, keep_forward_messages=True)
        return True
    except Exception as e:
        await logger.awarn("Не удалось поправить сообщение", peer_id=peer_id, cmid=cmid, error=str(e))
        return False


async def upload_chat_photo(data: bytes, peer_id: int = CHAT_PEER_ID) -> str | None:
    try:
        return await PhotoMessageUploader(api).upload(file_source=data, peer_id=peer_id)
    except Exception as e:
        await logger.awarn("Не удалось загрузить фото в беседу", error=str(e))
        return None


async def dm_admins(text: str, kb: str | None = None, attachment: str | None = None) -> list[tuple[int, int | None]]:
    """Личка всем админам редакции. Возвращает [(user_id, cmid)] для тех, кому дошло."""
    out = []
    for uid in ADMIN_IDS:
        try:
            photo = attachment
            out.append((uid, await send_chat(text, kb=kb, attachment=photo, peer_id=uid)))
        except Exception as e:
            await logger.awarn("Не удалось написать админу", user_id=uid, error=str(e))
    return out


async def publish_to_wall(text: str, cover: bytes | None, with_cover: bool = True) -> str:
    """Опубликовать на стене da_helper, вернуть ссылку. Бросает исключение при ошибке.

    Обложка: ключ сообщества не может грузить фото для стены (photos.getWallUploadServer
    отвечает error 27), поэтому загружаем через альбом сообщений сообщества и прикладываем.
    Если ВК такое вложение на стене не примет — ошибка уйдёт админу с кнопкой «без обложки».
    """
    if not da_api:
        raise RuntimeError("публикация выключена: нет DA_VK_TOKEN (ключ сообщества da_helper с правом «стена»)")
    attachments = None
    if with_cover and cover:
        attachments = [await PhotoMessageUploader(da_api).upload(file_source=cover)]
    resp = await da_api.wall.post(owner_id=-DA_GROUP_ID, from_group=True, message=signed(text),
                                  attachments=attachments)
    return f"https://vk.com/wall-{DA_GROUP_ID}_{resp.post_id}"
