import html
import logging
import queue
import threading
import time

import config

from ..utils.i18n import i18n
from ..utils.ui_manager import get_ui_manager
from .download_handler import handle_download_task
from .download_support import format_file_size
from .models import DownloadTask

logger = logging.getLogger(__name__)

_STATUS_INTERVAL = 2


class DownloadManager:
    def __init__(self, max_concurrent_downloads=3):
        self.tasks = {}
        self.task_queue = queue.Queue()
        self.max_concurrent_downloads = max_concurrent_downloads
        self.lock = threading.Lock()
        self.worker_threads = []
        self.status_thread = None
        self.bot = None
        self._started = False

    def set_bot(self, bot):
        self.bot = bot
        self._start_workers_once()

    def _start_workers_once(self):
        with self.lock:
            if self._started:
                return
            self._started = True

        for _ in range(self.max_concurrent_downloads):
            worker = threading.Thread(target=self._worker, daemon=True)
            worker.start()
            self.worker_threads.append(worker)

        self.status_thread = threading.Thread(target=self._status_updater, daemon=True)
        self.status_thread.start()

    def active_tasks(self, chat_id) -> list[DownloadTask]:
        with self.lock:
            return [
                task
                for task in self.tasks.values()
                if task.chat_id == chat_id and task.status in {"pending", "downloading"}
            ]

    def add_task(
        self,
        url,
        chat_id,
        message_id,
        info,
        action,
        format_param=None,
        reply_to_id=None,
        message_thread_id=None,
        silent_mode=False,
    ):
        task = DownloadTask(
            url=url,
            chat_id=chat_id,
            message_id=message_id,
            info=info,
            action=action,
            format_param=format_param,
            cancel_event=threading.Event(),
            reply_to_id=reply_to_id,
            message_thread_id=message_thread_id,
            silent_mode=silent_mode,
        )

        with self.lock:
            self.tasks[task.task_id] = task
            self.task_queue.put(task)

        return task.task_id

    def cancel_task(self, task_id) -> bool:
        with self.lock:
            task = self.tasks.get(task_id)
            if task is None:
                return False
            task.cancel_event.set()
            task.status = "cancelled"
            return True

    def cancel_all(self, chat_id) -> int:
        return sum(self.cancel_task(task.task_id) for task in self.active_tasks(chat_id))

    def _worker(self):
        while True:
            task = self.task_queue.get()
            try:
                if task.cancel_event.is_set():
                    continue

                task.status = "downloading"
                task.started_at = time.time()
                task.stage_started_at = task.started_at
                handle_download_task(task, self.bot, config.TEMP_DIR)

                if not task.cancel_event.is_set():
                    task.status = "completed"
            except Exception as exc:
                # Причину с traceback уже записал handle_download_task.
                logger.error("Задача %s не выполнена: %s", task.task_id, exc)
                task.status = "failed"
                task.error = str(exc)
            finally:
                with self.lock:
                    self.tasks.pop(task.task_id, None)
                self.task_queue.task_done()

    def _status_updater(self):
        while True:
            with self.lock:
                running = [
                    task
                    for task in self.tasks.values()
                    if task.status == "downloading" and 0 < task.progress < 1.0 and not task.silent_mode
                ]
            for task in running:
                try:
                    self.bot.edit_rich_message_text(render_progress(task), task.chat_id, task.message_id)
                except Exception as exc:
                    logger.debug("Ошибка при обновлении статуса задачи %s: %s", task.task_id, exc)
            time.sleep(_STATUS_INTERVAL)


def format_time(seconds: float, chat_id) -> str:
    if seconds < 60:
        return i18n.get(chat_id, "time_sec", t=f"{seconds:.0f}")
    if seconds < 3600:
        return i18n.get(chat_id, "time_min", t=f"{seconds / 60:.1f}")
    return i18n.get(chat_id, "time_hr", t=f"{seconds / 3600:.1f}")


def progress_lines(task) -> list[str]:
    """Bar and speed of a running task."""
    lines = [get_ui_manager().create_progress_bar(task.progress)]
    if task.speed_bytes_per_sec and task.speed_bytes_per_sec > 0:
        lines.append(f"{format_file_size(task.speed_bytes_per_sec)}/s")
    return lines


def seconds_left(task) -> float | None:
    """Estimate for the current stage; None while it is too early to tell."""
    stage_started_at = task.stage_started_at or task.started_at
    if not stage_started_at or task.progress <= 0.05:
        return None
    elapsed = time.time() - stage_started_at
    return elapsed / task.progress - elapsed


def render_progress(task) -> str:
    chat_id = task.chat_id
    is_upload = task.stage == "upload"
    stage_title = i18n.get(chat_id, "status_uploading_title" if is_upload else "status_downloading")

    lines = progress_lines(task)
    remaining = seconds_left(task)
    if remaining and remaining > 0:
        lines.append(i18n.get(chat_id, "status_time_left", time=format_time(remaining, chat_id)))
    else:
        lines.append(i18n.get(chat_id, "status_time_calculating"))
    if not is_upload:
        lines.append(i18n.get(chat_id, "status_send_after_process"))

    ui_manager = get_ui_manager()
    return ui_manager.format_rich_panel(
        html.escape(task.info.get("title") or stage_title),
        lines,
        icon="⬆️" if is_upload else "⬇️",
    ) + ui_manager.format_rich_button_row([
        {
            "text": i18n.get(chat_id, "btn_cancel"),
            "callback_data": f"task_cancel_{task.task_id}",
            "style": "danger",
        },
    ])
