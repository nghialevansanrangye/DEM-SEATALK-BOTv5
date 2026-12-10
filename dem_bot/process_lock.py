"""One bot process may own a data directory and its notification queue."""

import os
from pathlib import Path


class DataDirectoryLock:
    def __init__(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self._file = (directory / ".bot.lock").open("a+b")
        if self._file.seek(0, 2) == 0:
            self._file.write(b"0")
            self._file.flush()
        self._file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._file.close()
            raise RuntimeError("Bot đang dùng thư mục dữ liệu này. Đóng bản cũ trước.") from None

    def close(self):
        if not self._file.closed:
            self._file.close()
