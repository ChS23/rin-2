from . import event, checkin, roles, projects, board, chat
from .creative import handler as creative
from . import editorial


labelers = [event.labeler, checkin.labeler, roles.labeler, projects.labeler, board.labeler, chat.labeler, creative.labeler, editorial.labeler]


__all__ = ("labelers",)
