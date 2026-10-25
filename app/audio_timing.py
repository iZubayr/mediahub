"""Stage timings without source URLs, user text, file IDs or credentials."""

from contextlib import asynccontextmanager, contextmanager
import logging
from time import monotonic


logger = logging.getLogger(__name__)


@contextmanager
def audio_stage(kind, stage):
    started = monotonic()
    outcome = "failed"
    try:
        yield
        outcome = "success"
    finally:
        logger.info("audio_stage kind=%s stage=%s outcome=%s elapsed_ms=%.0f",
                    kind, stage, outcome, (monotonic() - started) * 1000)


@asynccontextmanager
async def audio_slot(slots, kind):
    with audio_stage(kind, "queue_wait"):
        await slots.acquire()
    try:
        yield
    finally:
        slots.release()
