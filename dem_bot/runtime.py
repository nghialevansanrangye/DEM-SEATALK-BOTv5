"""Own bot services, private desktop pages, command-driven work and shutdown."""

from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import socket
import threading

from . import wms_sessions
from .config import positive_int
from .application import data_directory
from .local_ui import DesktopAccess, handler_factory
from .process_lock import DataDirectoryLock


class BotRuntime:
    def __init__(self, root, services_factory=None, worker_factory=None, receiver_factory=None):
        if services_factory is None:
            from .services import BotServices

            services_factory = BotServices
        if worker_factory is None:
            from .reconcile_bot import Worker

            worker_factory = Worker
        if receiver_factory is None:
            from .seatalk_receiver import SeatalkReceiver

            receiver_factory = SeatalkReceiver
        self.root = Path(root).resolve()
        self.data_dir = data_directory(self.root)
        self.db = self.data_dir / "bot.sqlite3"
        self.owner = "local-bot"
        self.max_rows = positive_int("DEM_MAX_ROWS", 50000)
        self.max_bytes = positive_int("DEM_MAX_BYTES", 20 * 1024 * 1024)
        os.environ["WMS_AUTH_MODE"] = "personal"
        self._data_lock = DataDirectoryLock(self.data_dir)
        self.access = DesktopAccess()
        self.web = self.web_thread = self.worker = self.receiver = None
        self.stop_event = threading.Event()
        self._lifecycle = threading.Lock()
        self._started = self._stopped = False
        self._arriving = None
        from .conversation import Conversation

        self.conversation = Conversation(self.data_dir)
        from .public_conversation import PublicConversation
        self.public_conversation = PublicConversation()
        self._chat_account = None
        try:
            self.services = services_factory(
                self.db, self.data_dir, self.owner, self.max_rows, self.max_bytes
            )
            self._worker_factory = worker_factory
            self._receiver_factory = receiver_factory
        except Exception:
            self._data_lock.close()
            raise

    @property
    def origin(self):
        return self.access.origin

    def start(self):
        with self._lifecycle:
            if self._stopped:
                raise RuntimeError("Bot đã dừng. Mở lại ứng dụng.")
            if self._started:
                return self

            class LocalServer(ThreadingHTTPServer):
                allow_reuse_address = False

                def server_bind(self):
                    if os.name == "nt":
                        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    super().server_bind()

            try:
                self.web = LocalServer(
                    ("127.0.0.1", 0), handler_factory(self.root / "public", self.access)
                )
                self.access.origin = f"http://127.0.0.1:{self.web.server_port}"
                self.web_thread = threading.Thread(
                    target=self.web.serve_forever,
                    kwargs={"poll_interval": 0.2},
                    daemon=True,
                    name="Bot-local-ui",
                )
                self.web_thread.start()
                self.worker = self._worker_factory(
                    self.db, self.data_dir, self.max_rows, self.max_bytes
                )
                self.worker.start()
                self.receiver = self._receiver_factory(self.db, self.data_dir, self.owner)
                self.receiver.start()
                self._started = True
                return self
            except Exception:
                self.stop_event.set()
                receiver_finished = True
                if self.receiver:
                    self.receiver.stop_event.set()
                    receiver_finished = self.receiver.stop(timeout=5)
                worker_finished = True
                if self.worker:
                    self.worker.stop_event.set()
                    worker_finished = self.worker.stop(timeout=5)
                if self.web and self.web_thread and self.web_thread.is_alive():
                    self.web.shutdown()
                    self.web_thread.join(timeout=5)
                if self.web:
                    self.web.server_close()
                self._stopped = True
                if worker_finished and receiver_finished:
                    self._data_lock.close()
                else:

                    def release_after_failed_start():
                        for component in (self.receiver, self.worker):
                            thread = getattr(component, "thread", None)
                            if thread and thread is not threading.current_thread():
                                thread.join()
                        self._data_lock.close()

                    threading.Thread(target=release_after_failed_start, daemon=True).start()
                raise

    def status(self):
        return {
            "ok": True,
            "bot": self.services.status(),
            "wms": wms_sessions.status(self.owner),
            "seatalk_commands": (
                self.receiver.status()
                if self.receiver
                else {"state": "disabled", "detail": "Chưa mở kết nối nhận lệnh SeaTalk."}
            ),
        }

    def execute(self, text):
        if self._stopped:
            return {"ok": False, "error": "Bot đã đóng."}
        if not isinstance(text, str) or not text.strip() or len(text) > 512:
            return {"ok": False, "error": "Nhập câu lệnh từ 1 đến 512 ký tự."}
        key = self._conversation_key()
        routed = self.conversation.route(key, text, self.services.registry)
        if self._stopped:
            return {"ok": False, "error": "Bot đã đóng."}
        if isinstance(routed, dict):
            return routed
        result = self.services.execute(routed)
        if self.conversation.enabled():
            self.conversation.remember(key, routed, result)
        return result

    def _conversation_key(self):
        from .conversation import account_scope

        key = account_scope(self.data_dir, self.owner)
        if self._chat_account != key:
            self.conversation.clear()
            self.public_conversation.clear(forget=False)
            self._chat_account = key
        return ("desktop", key)

    def clear_conversation(self):
        scope = self._conversation_key()
        self.public_conversation.clear_scope(self.data_dir, scope)
        return self.conversation.clear()

    def gemini_settings(self, action="status", values=None):
        from .gemini_public import settings
        if action in {"save", "delete"}:
            self.public_conversation.clear(forget=False)
        return settings(self.data_dir, action, values)

    def public_chat_history(self):
        return self.public_conversation.messages(self.data_dir, self._conversation_key())

    def gemini_question(self, text, public_consent=False):
        if self._stopped:
            return {"ok": False, "message": "DEM đã đóng."}
        scope = self._conversation_key()
        self.conversation.clear(scope)
        return self.public_conversation.ask(self.data_dir, scope, text, public_consent)

    def ai_settings(self, action="status", values=None):
        from . import ai_settings, local_ai

        try:
            if action == "save":
                result = ai_settings.save(self.data_dir, values)
                self.conversation.clear()
                return result
            config = ai_settings.read(self.data_dir)
            if action == "status":
                return {"ok": True, **config}
            if action == "check":
                from .conversation import SCHEMA

                if values is not None:
                    config = ai_settings.validate(values)
                answer = local_ai.complete(config["model"], [
                    {"role": "user", "content": 'Return exactly {"command":"","question":"OK"}'}
                ], SCHEMA)
                if {key: value.strip() for key, value in answer.items()} != {"command": "", "question": "OK"}:
                    raise ValueError()
                return {"ok": True, "message": "AI local đã kết nối và trả dữ liệu hợp lệ."}
            raise ValueError()
        except Exception:
            return {"ok": False, "message": "Chưa kết nối được AI local. Mở Ollama và tải đúng model; lệnh DEM vẫn dùng được."}

    def arriving(self, action, payload=None):
        from .arriving import ArrivingService
        from .arriving_wms import ArrivingGateway

        try:
            with self._lifecycle:
                if self._stopped:
                    raise ValueError("Bot đã đóng.")
                if self._arriving is None:
                    self._arriving = ArrivingService(
                        self.data_dir / "arriving.sqlite3", ArrivingGateway(self.owner)
                    )
                service = self._arriving
            return service.request(action, {} if payload is None else payload)
        except ValueError as error:
            return {"ok": False, "error": str(error)}

    def stop(self):
        with self._lifecycle:
            if self._stopped:
                return
            self._stopped = True
            self.stop_event.set()
            self.public_conversation.clear(forget=False)
            self.conversation.clear()
            if self.receiver:
                self.receiver.stop_event.set()
            if self.worker:
                self.worker.stop_event.set()
        if self._arriving is not None:
            self._arriving.close()
        receiver_finished = not self.receiver or self.receiver.stop(timeout=5)
        if self.web and self.web_thread and self.web_thread.is_alive():
            self.web.shutdown()
        if self.web:
            self.web.server_close()
        for thread in (self.web_thread,):
            if thread and thread is not threading.current_thread():
                thread.join(timeout=5)
        worker_finished = not self.worker or self.worker.stop(timeout=5)
        pending = [
            thread
            for thread in (
                getattr(self.receiver, "thread", None),
                getattr(self.worker, "thread", None),
            )
            if thread and thread.is_alive()
        ]
        if not worker_finished or not receiver_finished or pending:
            # A slow outgoing SeaTalk request can complete after window close.
            # Keep the process lock until it exits to prevent duplicate delivery.
            def release_when_stopped():
                for thread in pending:
                    if thread is not threading.current_thread():
                        thread.join()
                self._data_lock.close()

            threading.Thread(target=release_when_stopped, daemon=True, name="Bot-stop").start()
        else:
            self._data_lock.close()
