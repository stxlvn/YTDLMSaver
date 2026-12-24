from __future__ import annotations

from html import escape

from .i18n import i18n

# Подписи Telegram ограничены 1024 символами.
CAPTION_LIMIT = 1024
AUDIO_QUALITY = "MP3 · 192 kbps"
# Технические заглушки вместо названия - показывать их в подписи незачем.
_PLACEHOLDER_TITLES = {"short video", "photo post", "video", ""}


def _clean(value: str | None) -> str:
    text = escape(str(value or "")).strip()
    return "" if text.lower() in _PLACEHOLDER_TITLES else text


def rich_paragraphs(text: str) -> str:
    """Rich HTML ignores line breaks, so every line becomes its own paragraph."""
    return "".join(f"<p>{line}</p>" for line in text.split("\n") if line.strip())


def video_quality(chat_id, width: int | None, height: int | None) -> str | None:
    # Для вертикального видео (Shorts/Reels, высота > ширины) "p" по конвенции
    # считают по короткой стороне (1080x1920 = "1080p", а не "1920p") - как и
    # для горизонтального, где короткая сторона это height.
    short_side = min(width, height) if width and height else (height or width)
    return i18n.get(chat_id, "caption_video_quality", height=short_side) if short_side else None


class MessageTemplate:
    @staticmethod
    def format_caption(title: str | None, description: str | None = None, quality: str | None = None) -> str:
        safe_title, safe_description = _clean(title), _clean(description)

        parts = []
        if safe_title:
            parts.append(f"🎬 <b>{safe_title}</b>")
        if safe_description and safe_description != safe_title:
            parts.append(f"<blockquote expandable>{safe_description}</blockquote>")
        if quality:
            parts.append(f"📊 {escape(quality)}")
        return "\n\n".join(parts)

    @staticmethod
    def format_gif_caption(title: str | None) -> str:
        safe_title = _clean((title or "")[:200])
        return f"✨ <b>{safe_title or 'GIF'}</b>"

    @staticmethod
    def format_subtitles_caption(chat_id, title: str | None, langs: list[str]) -> str:
        caption = MessageTemplate._format_labelled("📝", i18n.get(chat_id, "caption_subtitles"), title)
        if langs:
            caption += "\n" + i18n.get(chat_id, "caption_languages", langs=escape(", ".join(langs)))
        return caption

    @staticmethod
    def format_thumbnail_caption(chat_id, title: str | None) -> str:
        return MessageTemplate._format_labelled("🖼️", i18n.get(chat_id, "caption_thumbnail"), title)

    @staticmethod
    def _format_labelled(icon: str, label: str, title: str | None) -> str:
        safe_title = _clean((title or "")[:200])
        header = f"{icon} <b>{label}</b>"
        return f"{header}\n🎬 {safe_title}" if safe_title else header

    @staticmethod
    def split_caption(text: str, max_len: int = CAPTION_LIMIT) -> tuple[str, str]:
        if len(text) <= max_len:
            return text, ""

        head = text[:max_len]
        if head.count("<") > head.count(">"):
            # Граница попала внутрь тега - отступаем к его началу.
            split_pos = head.rfind("<")
        else:
            # Иначе режем по концу предложения, если он есть поблизости.
            split_pos = next(
                (i + 1 for i in range(max_len - 1, max_len - 300, -1) if text[i] in ".!?"),
                max_len,
            )

        part1 = text[:split_pos].rstrip()
        part2 = text[split_pos:].lstrip()
        if part1.count("<blockquote") > part1.count("</blockquote>"):
            part1 += "</blockquote>"
            part2 = "<blockquote expandable>" + part2
        return part1, part2
