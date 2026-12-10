"""Best-effort cleanup for a browser process launched and owned by this app.

No browser discovery or profile removal belongs here: callers supply only the
process they created, and apply their own profile retention policy afterwards.
"""

import json
import subprocess


def close_owned_browser(*, socket=None, process=None, http=None, request_id=999999):
    """Close owned resources independently; return whether the process stopped.

    Cleanup must not hide an authentication result or prevent lock release.
    A failed CDP close therefore cannot skip process/HTTP cleanup.
    """
    if socket is not None:
        try:
            socket.send(json.dumps({"id": request_id, "method": "Browser.close"}))
        except Exception:
            pass
        try:
            socket.close()
        except Exception:
            pass
    stopped = process is None
    if process is not None:
        try:
            process.wait(timeout=5)
            stopped = True
        except subprocess.TimeoutExpired:
            try:
                process.terminate()
                process.wait(timeout=5)
                stopped = True
            except Exception:
                pass
        except Exception:
            pass
    if http is not None:
        try:
            http.close()
        except Exception:
            pass
    return stopped
