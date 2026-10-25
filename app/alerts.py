"""Bounded, deduplicated owner notifications without blocking media tasks."""

import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass
import logging
import re
from time import monotonic

from .errors import MediaHubError


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Fault:
    stage: str
    kind: str


class _ErrorHandler(logging.Handler):
    def __init__(self, owner):
        super().__init__(logging.ERROR)
        self.owner = owner

    def emit(self, record):
        if not record.name.startswith("app.") or record.name == __name__:
            return
        # Never copy exception messages, URLs, SQL arguments or tracebacks.
        error_type = record.exc_info[0] if record.exc_info and record.exc_info[0] else getattr(record, "fault_type", None)
        # Missing/private/unsupported media is an expected request outcome,
        # even if a caller accidentally logs it at ERROR level.
        if isinstance(error_type, type) and issubclass(error_type, MediaHubError):
            return
        kind = (error_type.__name__ if isinstance(error_type, type) and issubclass(error_type, BaseException)
                else "LoggedError")
        stage = record.name.removeprefix("app.")
        fault = Fault(re.sub(r"[^a-zA-Z0-9_.]", "", stage)[:50], kind[:80])
        try:
            self.owner.loop.call_soon_threadsafe(self.owner.enqueue, fault)
        except RuntimeError:
            pass  # The application is already closing its event loop.


class OwnerAlerts:
    def __init__(self, bot, recipient: int | None):
        self.bot, self.recipient = bot, recipient
        self.loop = asyncio.get_running_loop()
        self.queue: asyncio.Queue[Fault] = asyncio.Queue(maxsize=32)
        self.last: OrderedDict[Fault, float] = OrderedDict()
        self.handler = _ErrorHandler(self)
        self.closed = False
        self.sent = 0
        self.recent: deque[float] = deque()

    def install(self):
        logging.getLogger().addHandler(self.handler)

    def uninstall(self):
        self.closed = True
        logging.getLogger().removeHandler(self.handler)

    def enqueue(self, fault: Fault):
        if self.closed or self.recipient is None:
            return
        now = monotonic()
        while self.recent and now - self.recent[0] >= 60:
            self.recent.popleft()
        if len(self.recent) >= 6:
            return
        if now - self.last.get(fault, float("-inf")) < 60:
            return
        self.last[fault] = now
        self.last.move_to_end(fault)
        while len(self.last) > 128:
            self.last.popitem(last=False)
        try:
            self.queue.put_nowait(fault)
            self.recent.append(now)
        except asyncio.QueueFull:
            pass

    async def send(self, fault: Fault, *, test: bool = False):
        if self.recipient is None:
            return
        title = "MediaHub: sinov ogohlantirishi" if test else "MediaHub: xato aniqlandi"
        action = ("Bot ishga tushmadi; serverni tekshirish kerak." if fault.stage == "server_startup"
                  else "Bot boshqa so‘rovlarni bajarishda davom etadi.")
        if fault.stage == "server_restart" and not test:
            title = "MediaHub: server qayta ishga tushdi"
            action = "Oldingi jarayon to‘liq yopilmagan. Hozir bot qayta ishga tushmoqda; tugma so‘rovi alohida bajariladi."
        text = f"⚠️ {title}\nBosqich: {fault.stage}\nXato turi: {fault.kind}\n{action}"
        async with asyncio.timeout(5):
            await self.bot.send_message(self.recipient, text, parse_mode=None, request_timeout=4)
        self.sent += 1

    async def run(self):
        while True:
            fault = await self.queue.get()
            try:
                await self.send(fault)
            except Exception as error:
                # Telegram may itself be unavailable. Do not recurse or retry
                # an uncertain send; the next distinct fault can notify again.
                logger.warning("owner_alert_delivery_failed error=%s", type(error).__name__)
            finally:
                self.queue.task_done()
