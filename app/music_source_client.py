"""Short-lived reusable YouTube worker, without a song/result cache."""
import asyncio
import json
import logging
import os
import signal
import subprocess
from time import monotonic
from weakref import WeakSet

from .audio_resources import guard_audio_process
logger = logging.getLogger(__name__)
IDLE_SECONDS = 8
MAX_COMMANDS = 8
_sessions = WeakSet()


def release_idle_workers():
    """Reclaim idle workers synchronously before another memory admission."""
    for session in list(_sessions):
        session.release_idle()


class MusicSourceClient:
    def __init__(self):
        self.process = None
        self.active = False
        self.commands = 0
        self.base = None
        self.timer = None
        self.lock = asyncio.Lock()
        self.reaping = set()
        _sessions.add(self)

    @property
    def reusable(self):
        return self.process is not None and self.process.returncode is None and not self.active

    def reserve_mb(self, amount):
        return 0 if self.reusable else amount

    def release_idle(self):
        if not self.active and self.process is not None:
            process, self.process = self.process, None
            if self.timer is not None:
                self.timer.cancel()
                self.timer = None
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            task = asyncio.create_task(process.wait())
            self.reaping.add(task)
            task.add_done_callback(self.reaping.discard)

    async def _stop(self, process):
        if process.returncode is None:
            try:
                if os.name != 'nt':
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass
        await process.wait()

    async def run(self, args, stdout_limit):
        base, command = tuple(map(str, args[:6])), list(map(str, args[6:]))
        payload = json.dumps(command, ensure_ascii=True).encode()+b'\n'
        if len(payload) > 8192:
            raise ValueError('Source command exceeds its limit')
        async with self.lock:
            started = monotonic()
            self.active = True
            if self.timer is not None:
                self.timer.cancel()
                self.timer = None
            complete = False
            process = self.process
            reused = process is not None and process.returncode is None and self.base == base
            try:
                if process is None or process.returncode is not None or self.base != base:
                    if process is not None:
                        await self._stop(process)
                    options = ({'creationflags': subprocess.CREATE_NO_WINDOW}
                               if os.name == 'nt' else {'start_new_session': True})
                    process = await asyncio.create_subprocess_exec(*base, 'serve', stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                        limit=65536, **options)
                    self.process, self.base, self.commands = process, base, 0
                    logger.info('music_source_session_started')
                async with guard_audio_process(process, 'youtube', stop=self._stop):
                    process.stdin.write(payload)
                    await process.stdin.drain()
                    result = await process.stdout.readline()
                    if not result.endswith(b'\n') or len(result) > stdout_limit:
                        raise ValueError('Invalid bounded source response')
                    value = json.loads(result)
                    if not isinstance(value, dict):
                        raise ValueError('Invalid source response')
                self.commands += 1
                complete = True
                logger.info('music_source_session_command reused=%s elapsed_ms=%.0f', reused,
                            (monotonic()-started)*1000)
                return (2 if 'error' in value else 0), result
            finally:
                self.active = False
                if not complete or self.commands >= MAX_COMMANDS:
                    self.process = None
                    if process is not None:
                        await self._stop(process)
                elif self.process is not None:
                    self.timer = asyncio.get_running_loop().call_later(IDLE_SECONDS, self.release_idle)

    async def close(self):
        async with self.lock:
            self.release_idle()
            if self.reaping:
                await asyncio.gather(*list(self.reaping), return_exceptions=True)
