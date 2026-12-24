import html
import logging
import re

logger = logging.getLogger(__name__)

_BLOCK_END_RE = re.compile(r"</(?:p|h3|li|tr|footer|summary|details|tg-button)>")
_HTML_TAG_RE = re.compile(r"<[^>]+>")

# Методы, у которых при битой разметке отбрасываем parse_mode и повторяем.
_PARSE_MODE_METHODS = (
    "send_message",
    "edit_message_text",
    "send_photo",
    "send_video",
    "send_document",
    "send_audio",
    "send_animation",
)


def _strip_rich_html(html_content: str) -> str:
    text = _HTML_TAG_RE.sub("", _BLOCK_END_RE.sub("\n", html_content))
    return html.unescape(text).strip()


def _retry_without_parse_mode(method):
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except Exception as exc:
            if "parse_mode" not in kwargs or "parse entities" not in str(exc).lower():
                raise
            logger.warning("Telegram parse error detected, retrying without parse_mode")
            return method(*args, **{k: v for k, v in kwargs.items() if k != "parse_mode"})

    return call


class TelegramBotWrapper:
    """Bot adapter that degrades to plain text when Telegram rejects the markup."""

    def __init__(self, bot):
        self.bot = bot
        for name in _PARSE_MODE_METHODS:
            setattr(self, name, _retry_without_parse_mode(getattr(bot, name)))

    # Rich Messages has no parse_mode to drop on a parse failure the way plain
    # sendMessage does - the only fallback is plain text with the markup tags
    # stripped, so a bad/unescaped dynamic value (error text, a title) still
    # reaches the user instead of silently vanishing.
    def send_rich_message(self, chat_id, html_content, **kwargs):
        try:
            return self.bot.send_rich_message(chat_id, html_content, **kwargs)
        except Exception as exc:
            logger.warning("sendRichMessage упал (%s), повтор как обычный текст", exc)
            return self.bot.send_message(chat_id, _strip_rich_html(html_content), **kwargs)

    def edit_rich_message_text(self, html_content, chat_id, message_id, **kwargs):
        try:
            return self.bot.edit_rich_message_text(html_content, chat_id, message_id, **kwargs)
        except Exception as exc:
            logger.warning("editMessageText(rich_message=...) упал (%s), повтор как обычный текст", exc)
            return self.bot.edit_message_text(_strip_rich_html(html_content), chat_id, message_id, **kwargs)

    def __getattr__(self, name):
        return getattr(self.bot, name)
