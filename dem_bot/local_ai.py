"""Local-only Ollama transport; no credentials, redirects or cloud fallback."""

import json
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def complete(model, messages, schema):
    if not model or "cloud" in model.lower() or len(model) > 200:
        raise ValueError("A local model is required")
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    # Verify that the installed model is not a remote/cloud model before
    # sending any user text. Ollama cloud models may exist behind localhost.
    def post(path, payload, timeout=45):
        request = Request(
            "http://127.0.0.1:11434/api/" + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with opener.open(request, timeout=timeout) as response:
            body = response.read(65537)
        if len(body) > 65536:
            raise ValueError("Local response too large")
        return json.loads(body)

    info = post("show", {"model": model, "verbose": False})
    if info.get("remote_host") or info.get("remote_model") or not info.get("model_info"):
        raise ValueError("Cannot verify local model")
    # An empty generate request loads the model without sending user text.
    # Do this on every call: Ollama may unload it or restart between turns.
    # Match chat context size to avoid immediately loading a second runner.
    ready = post("generate", {
        "model": model, "stream": False, "keep_alive": "15m",
        "options": {"num_ctx": 8192},
    }, timeout=120)
    if ready.get("done") is not True:
        raise ValueError("Local model is not ready")
    payload = {
        "model": model, "messages": messages, "stream": False,
        "format": schema, "options": {"temperature": 0, "num_predict": 600, "num_ctx": 8192},
        "keep_alive": "15m",
    }
    if "thinking" in info.get("capabilities", []):
        payload["think"] = False
    result = post("chat", payload, timeout=90)
    if result.get("done") is not True or result.get("done_reason") != "stop":
        raise ValueError("Incomplete local response")
    answer = json.loads(result["message"]["content"])
    if not isinstance(answer, dict) or set(answer) != {"command", "question"}:
        raise ValueError("Invalid local response")
    if any(not isinstance(value, str) for value in answer.values()):
        raise ValueError("Invalid local fields")
    return answer
