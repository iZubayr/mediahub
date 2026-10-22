"""Single local process guard and small unclean-shutdown marker."""

import json
import os
from pathlib import Path


class RuntimeMarker:
    def __init__(self, bot_id: int, directory: Path | None = None):
        root = directory if directory is not None else Path('.runtime')
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = root / f'{bot_id}.json'
        self.lock = open(root / f'{bot_id}.lock', 'a', encoding='utf-8')
        os.chmod(self.lock.name, 0o600)
        try:
            if os.name != 'nt':
                import fcntl
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            self.lock.close()
            raise RuntimeError('Another MediaHub process already owns this bot') from None
        try:
            self.unclean = not json.loads(self.path.read_text()).get('clean', True)
        except (OSError, ValueError, TypeError):
            self.unclean = False
        try:
            self._write(False)
        except BaseException:
            self.lock.close()
            raise

    def _write(self, clean: bool):
        temporary = self.path.with_suffix(f'.{os.getpid()}.tmp')
        with os.fdopen(os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), 'w') as stream:
            json.dump({'clean': clean}, stream)
        os.replace(temporary, self.path)

    def close(self):
        try:
            self._write(True)
        finally:
            self.lock.close()
