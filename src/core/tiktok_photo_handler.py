import logging
from pathlib import Path

import requests

import config

from ..utils.errors import UserFacingError

logger = logging.getLogger(__name__)

TIKWM_API_URL = "https://www.tikwm.com/api/"


class TikWMError(RuntimeError):
    """TikWM answered, but not with the post."""


def _tikwm_proxies() -> dict | None:
    # tikwm.com's Cloudflare WAF blocks this VPS's IP outright (plain 403,
    # not rate-limiting) while working fine through the FI proxy already
    # configured for YouTube geo-bypass - reuse it here too.
    if not config.PROXY_URL:
        return None
    return {"http": config.PROXY_URL, "https": config.PROXY_URL}


def is_tiktok_photo_url(url: str) -> bool:
    url_lower = url.lower()

    if 'tiktok.com' not in url_lower:
        return False

    # Если в ссылке явно указано, что это фото
    if '/photo/' in url_lower:
        return True

    # Если это короткая ссылка (редирект), мы должны узнать финальный адрес
    if 'vm.tiktok.com' in url_lower or 'vt.tiktok.com' in url_lower:
        try:
            # Делаем быстрый запрос без скачивания (HEAD), чтобы получить полный URL
            response = requests.head(url, allow_redirects=True, timeout=5)
            if '/photo/' in response.url.lower():
                return True
        except Exception as e:
            logger.debug(f"Не удалось раскрыть короткую ссылку TikTok: {e}")

    # Если это обычное видео, возвращаем False
    return False


def _tikwm_lookup(url: str) -> dict:
    response = requests.post(
        TIKWM_API_URL, data={"url": url, "hd": 1}, timeout=20, proxies=_tikwm_proxies()
    )
    try:
        data = response.json()
    except ValueError:
        # Нестабильность самого tikwm.com (например, пустой ответ или HTML
        # вместо JSON под нагрузкой/WAF-блоком) - без этого голый
        # JSONDecodeError без статуса и тела ничего не говорит в логах.
        raise TikWMError(f"TikWM returned a non-JSON answer (HTTP {response.status_code})")
    if data.get("code") != 0 or "data" not in data:
        raise TikWMError(f"TikWM rejected the request: {data.get('msg') or 'no reason given'}")
    return data["data"]


def download_tiktok_photos(url: str, work_dir: Path) -> list[Path]:
    logger.info("Запрос фото TikTok через TikWM API: %s", url)
    try:
        images = _tikwm_lookup(url).get("images") or []
    except (TikWMError, requests.RequestException) as exc:
        raise UserFacingError("err_tiktok_photos", detail=str(exc)) from exc
    if not images:
        raise UserFacingError("err_tiktok_no_photos", detail="the TikTok post has no images")

    downloaded_paths = []
    for index, image_url in enumerate(images):
        try:
            response = requests.get(image_url, timeout=15, proxies=_tikwm_proxies())
            response.raise_for_status()
        except requests.RequestException as exc:
            logger.warning("Не удалось скачать одно из фото (%s): %s", image_url, exc)
            continue
        file_path = work_dir / f"tiktok_photo_{index:02d}.jpg"
        file_path.write_bytes(response.content)
        downloaded_paths.append(file_path)

    if not downloaded_paths:
        raise UserFacingError("err_tiktok_photos", detail="none of the TikTok images could be downloaded")
    logger.info("Успешно скачано %s фото через API.", len(downloaded_paths))
    return downloaded_paths


def download_tiktok_video(url: str, work_dir: Path) -> tuple[Path, dict]:
    """Скачивает видео TikTok через TikWM - запасной путь на случай, когда
    yt-dlp'шный экстрактор упирается в антибот-челлендж TikTok (что сейчас
    происходит регулярно и не лечится сменой клиента/прокси на стороне
    yt-dlp - TikWM тем временем работает нормально)."""
    logger.info(f"Запрос видео TikTok через TikWM API: {url}")

    data = _tikwm_lookup(url)
    video_url = data.get("hdplay") or data.get("play") or data.get("wmplay")
    if not video_url:
        raise TikWMError("TikWM returned no video link (it may be a photo post)")

    response = requests.get(video_url, timeout=60, proxies=_tikwm_proxies(), stream=True)
    response.raise_for_status()

    file_path = work_dir / "tiktok_video.mp4"
    with open(file_path, "wb") as f:
        for chunk in response.iter_content(chunk_size=1024 * 256):
            if chunk:
                f.write(chunk)

    metadata = {
        "title": data.get("title") or "",
        "duration": data.get("duration"),
        "uploader": (data.get("author") or {}).get("nickname"),
    }
    return file_path, metadata
