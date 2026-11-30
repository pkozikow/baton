"""Send one tool-free prompt through the user's configured OpenCode v2 server."""

import base64
from collections.abc import Iterator
from contextlib import contextmanager
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time
from urllib.parse import urlencode, urlsplit


class InferenceError(Exception):
    pass


def cli(executable: str, *args: str, environment: dict[str, str] | None = None) -> str:
    result = subprocess.run([executable, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, env=environment)
    if result.returncode:
        raise InferenceError(f"OpenCode command failed: {' '.join(args)} (exit {result.returncode}).")
    return result.stdout.strip()


def service_password(directory: Path, url: str) -> str:
    # OpenCode's service registration is also its native client's discovery source.
    if not directory.is_absolute():
        raise InferenceError("OpenCode did not report an absolute state directory.")
    for path in directory.glob("service*.json"):
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor) as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    continue
                record = json.load(handle)
            if isinstance(record, dict) and record.get("url") == url and isinstance(record.get("password"), str):
                if record["password"]:
                    return record["password"]
        except (OSError, ValueError):
            continue
    raise InferenceError("Could not verify the OpenCode service's private registration.")


@contextmanager
def endpoint(executable: str) -> Iterator[tuple[str, str, Path]]:
    disabled = cli(executable, "service", "get", "disabled")
    if disabled == "false":
        url = cli(executable, "service", "start")
        state = Path(cli(executable, "debug", "paths", "state"))
        environment = dict(os.environ)
        for key in ("HOME", "XDG_CONFIG_HOME", "OPENCODE_CONFIG_DIR"):
            value = cli(executable, "service", "get", "env", key)
            if value:
                environment[key] = value
        config = Path(cli(executable, "debug", "paths", "config", environment=environment))
        yield url, service_password(state, url), config
        return
    if disabled != "true":
        raise InferenceError("Could not read OpenCode's background service setting.")
    # The stdin lease and readiness record are the same protocol OpenCode uses
    # when its own CLI falls back to a standalone server.
    config = Path(cli(executable, "debug", "paths", "config"))
    password = secrets.token_urlsafe(32)
    args = [executable, "serve", "--stdio", "--hostname", "127.0.0.1", "--port", "0"]
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, env=dict(os.environ, OPENCODE_PASSWORD=password)) as server:
        assert server.stdout is not None and server.stdin is not None
        try:
            try:
                url = json.loads(server.stdout.readline())["url"]
                if not isinstance(url, str):
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                raise InferenceError("OpenCode did not report a standalone server address.") from None
            yield url, password, config
        finally:
            server.stdin.close()
            try:
                server.wait(timeout=2)
            except subprocess.TimeoutExpired:
                server.kill()


def generate(url: str, password: str, config: Path, payload: dict) -> str:
    parsed = urlsplit(url)
    try:
        address = ipaddress.ip_address(parsed.hostname or "")
    except ValueError:
        raise InferenceError("OpenCode did not report a loopback address.") from None
    if (not address.is_loopback or parsed.scheme != "http" or not parsed.port or parsed.username is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise InferenceError("OpenCode did not report a direct loopback HTTP endpoint.")
    token = base64.b64encode(f"opencode:{password}".encode()).decode()
    # Direct HTTP keeps the full review input and credentials out of process arguments.
    connection = http.client.HTTPConnection(str(address), parsed.port)
    headers = {"Content-Type": "application/json", "Authorization": f"Basic {token}"}

    def exchange(method: str, path: str, body: bytes | None = None) -> tuple[int, dict]:
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        try:
            record = json.loads(response.read())
        except ValueError:
            record = None
        return response.status, record if isinstance(record, dict) else {}

    try:
        if not config.is_absolute():
            raise InferenceError("OpenCode did not report an absolute config directory.")
        config = config.resolve()
        query = urlencode({"location[directory]": str(config)})
        # The stateless endpoint uses this Location. On cold startup the model
        # catalog can be visible before its configured endpoints and auth are applied.
        required = {"opencode.config.provider", "opencode.config.policy"}
        if payload.get("model", {}).get("providerID") in (None, "openai"):
            required.add("opencode.provider.chatgpt")
        while True:
            status, inventory = exchange("GET", "/api/plugin?" + query)
            location, entries = inventory.get("location"), inventory.get("data")
            if (status != 200 or not isinstance(location, dict) or location.get("directory") != str(config)
                    or not isinstance(entries, list)):
                raise InferenceError("Could not verify OpenCode's model configuration location.")
            try:
                plugins = {entry["id"]: entry["state"]["status"] for entry in entries}
            except (TypeError, KeyError):
                raise InferenceError("Invalid OpenCode plugin inventory.") from None
            if plugins:
                if not required <= plugins.keys() or "failed" in {plugins[name] for name in required}:
                    raise InferenceError("OpenCode's provider configuration failed to load.")
                if all(plugins[name] in ("active", "disabled") for name in required):
                    break
            time.sleep(0.1)
        status, catalog = exchange("GET", "/api/model?" + query)
        models = catalog.get("data")
        location = catalog.get("location")
        if (status != 200 or not isinstance(location, dict) or location.get("directory") != str(config)
                or not isinstance(models, list)):
            raise InferenceError("Could not verify OpenCode's configured model catalog.")
        model = payload.get("model")
        if model and not any(entry.get("providerID") == model["providerID"] and entry.get("id") == model["id"]
                             for entry in models if isinstance(entry, dict)):
            raise InferenceError("Selected model is unavailable in the configured OpenCode server.")
        status, record = exchange("POST", "/api/experimental/generate/text",
                                  json.dumps(payload, ensure_ascii=False).encode())
    finally:
        connection.close()
    if status != 200:
        reason = record.get("reason") if isinstance(record, dict) else None
        detail = {
            "authentication": "provider authentication failed",
            "rate_limit": "provider rate limit",
            "overloaded": "provider overloaded",
        }.get(reason if isinstance(reason, str) else None, "text generation failed")
        raise InferenceError(f"OpenCode {detail} (HTTP {status}).")
    try:
        text = record["data"]["text"]
    except (KeyError, TypeError):
        text = None
    if not isinstance(text, str):
        raise InferenceError("Invalid OpenCode text-generation response.")
    return text


def main(executable: str, selection: str) -> int:
    try:
        version = re.fullmatch(r"opencode v2\.(\d+)\.(\d+)", cli(executable, "--version"))
        if version is None or tuple(map(int, version.groups())) < (4, 1):
            raise InferenceError("OpenCode reviews require OpenCode v2.4.1 or a newer v2 release.")
        payload = {"prompt": sys.stdin.buffer.read().decode("utf-8")}
        if selection != "default":
            provider, _, model_ref = selection.partition("/")
            model, variant_separator, variant = model_ref.partition("#")
            if not provider or not model or (variant_separator and not variant):
                raise InferenceError("OpenCode model must be provider/model or provider/model#variant.")
            payload["model"] = {"providerID": provider, "id": model, **({"variant": variant} if variant else {})}
        with endpoint(executable) as (url, password, config):
            output = generate(url, password, config, payload)
        sys.stdout.buffer.write(output.encode("utf-8"))
    except (InferenceError, OSError, ValueError, http.client.HTTPException) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
