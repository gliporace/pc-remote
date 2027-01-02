"""
HTTPS/JSON server of PC Remote: routing, pairing and authentication.

It knows nothing about GTK and calls a "backend" to do the work (see service.py).

The certificate is self-signed. Phones remember its fingerprint when they pair,
and don't talk to anything else afterwards.
"""
import hashlib
import hmac
import json
import os
import secrets
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

API_VERSION = 1
MAX_BODY = 16 * 1024
MAX_IMAGE = 16 * 1024 * 1024
PAIRING_LIFETIME = 180  # seconds
NONCE_SIZE = 32
PERMISSIONS = ("apps", "power", "updates", "wallpaper")  # of a new phone. "keyboard", also for the mouse, allows everything, so it has to be chosen.


class ApiError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


def write_private(path, text):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


class Identity:
    """The key and the certificate of this computer, created the first time"""

    def __init__(self, directory):
        self.cert = os.path.join(directory, "cert.pem")
        self.key = os.path.join(directory, "key.pem")
        if not (os.path.exists(self.cert) and os.path.exists(self.key)):
            os.makedirs(directory, mode=0o700, exist_ok=True)
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                 "-nodes", "-days", "7300", "-subj", "/CN=pc-remote", "-keyout", self.key, "-out", self.cert],
                check=True, capture_output=True, umask=0o077)
        with open(self.cert, encoding="ascii") as f:
            self.fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()

    def context(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(self.cert, self.key)
        return context


class DeviceStore:
    """Paired phones and what they may do. Only a hash of each token is stored."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.devices = []
        try:
            with open(path, encoding="utf-8") as f:
                self.devices = json.load(f)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            print("Could not read the paired phones:", e)

    @staticmethod
    def _hash(token):
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def _save(self):
        write_private(self.path, json.dumps(self.devices))

    def add(self, name):
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.devices.append({
                "id": secrets.token_hex(8),
                "name": name,
                "token": self._hash(token),
                "permissions": list(PERMISSIONS),
            })
            self._save()
        return token

    def remove(self, device_id):
        with self.lock:
            self.devices = [d for d in self.devices if d["id"] != device_id]
            self._save()

    def set_permission(self, device_id, permission, allowed):
        with self.lock:
            for device in self.devices:
                if device["id"] == device_id:
                    others = [p for p in device["permissions"] if p != permission]
                    device["permissions"] = others + ([permission] if allowed else [])
            self._save()

    def check(self, token):
        digest = self._hash(token)
        with self.lock:
            for device in self.devices:
                if hmac.compare_digest(device["token"], digest):
                    return dict(device)
        return None

    def list(self):
        with self.lock:
            return [dict(d) for d in self.devices]


def pairing_commitment(fingerprint, nonce):
    return hashlib.sha256(b"pc-remote commit" + fingerprint + nonce).hexdigest()


def pairing_code(fingerprint, phone_nonce, nonce):
    digest = hashlib.sha256(b"pc-remote code" + fingerprint + phone_nonce + nonce).digest()
    return "%06d" % (int.from_bytes(digest, "big") % 1000000)


class Pairing:
    """
    Pairing by numeric comparison, as Bluetooth does.

    1. The phone asks to pair. The computer picks a random number and sends a
       commitment (a hash) to it and to its certificate.
    2. The phone sends its own random number, the computer reveals its one and
       the phone checks it against the commitment.
    3. Both compute a code from the certificate and the two numbers. The user
       checks that they're the same and accepts on the computer.

    Somebody in the middle has another certificate, so the codes differ. Because
    of the commitment they can't search for numbers which give the same code:
    they only have one chance in a million, and the user has to accept each try.
    """

    def __init__(self, fingerprint, devices, on_code):
        self.fingerprint = bytes.fromhex(fingerprint)
        self.devices = devices
        self.on_code = on_code  # called with (name of the phone, code)
        self.lock = threading.Lock()
        self.expires = 0
        self.request = None

    def open(self):
        with self.lock:
            self.expires = time.monotonic() + PAIRING_LIFETIME
            self.request = None

    def close(self):
        with self.lock:
            self.expires = 0

    def remaining(self):
        return max(0, int(self.expires - time.monotonic()))

    def _get(self, session, *states):
        request = self.request
        if request is None or not hmac.compare_digest(request["session"].encode(), session.encode("utf-8")):
            raise ApiError(403, "pairing_closed")
        if request["state"] not in states:
            raise ApiError(409, "bad_request")
        return request

    def start(self, name):
        with self.lock:
            if self.remaining() <= 0:
                raise ApiError(403, "pairing_closed")
            current = self.request
            if current is not None and (
                    current["state"] == "waiting" or
                    current["state"] == "new" and time.monotonic() - current["time"] < 10):
                raise ApiError(409, "pairing_busy")
            self.request = {
                "session": secrets.token_urlsafe(24),
                "nonce": secrets.token_bytes(NONCE_SIZE),
                "name": name,
                "state": "new",
                "time": time.monotonic(),
            }
            return {
                "session": self.request["session"],
                "commitment": pairing_commitment(self.fingerprint, self.request["nonce"]),
            }

    def exchange(self, session, phone_nonce):
        try:
            phone_nonce = bytes.fromhex(phone_nonce)
        except ValueError:
            raise ApiError(400, "bad_request")
        if len(phone_nonce) != NONCE_SIZE:
            raise ApiError(400, "bad_request")
        with self.lock:
            request = self._get(session, "new")
            request["state"] = "waiting"
            name, nonce = request["name"], request["nonce"]
        self.on_code(name, pairing_code(self.fingerprint, phone_nonce, nonce))
        return {"nonce": nonce.hex()}

    def decide(self, accept):
        """The answer of the user"""
        with self.lock:
            request = self.request
            if request is None or request["state"] != "waiting":
                return
            if accept:
                request["token"] = self.devices.add(request["name"])
            request["state"] = "accepted" if accept else "rejected"
            self.expires = 0

    def result(self, session):
        with self.lock:
            request = self._get(session, "waiting", "accepted", "rejected")
            if request["state"] == "accepted":
                self.request = None
                return {"status": "accepted", "token": request["token"]}
            return {"status": request["state"]}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "PCRemote"
    sys_version = ""
    timeout = 30  # drop idle connections
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _handle(self, method):
        try:
            image = method == "POST" and self.path == "/api/wallpaper/image"
            # Always consume the body, or it'd be parsed as the next request
            body = self._read_body() if method == "POST" and not image else {}
            if self.server.stopped:
                self.close_connection = True
                raise ApiError(503, "stopped")
            if image:
                self._send_json(200, self._receive_image())
                return
            url = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            result = self._route(method, url.path, query, body)
            if isinstance(result, bytes):
                self._send(200, result, "image/jpeg" if result.startswith(b"\xff\xd8") else "image/png")
            else:
                self._send_json(200, result)
        except ApiError as e:
            self._send_json(e.status, {"error": e.code})
        except OSError:
            self.close_connection = True
        except Exception as e:
            print("Error on %s: %r" % (urlsplit(self.path).path, e))
            self._send_json(500, {"error": "internal"})

    def _receive_image(self):
        # It's large: only read it from the phones which may send it
        close, self.close_connection = self.close_connection, True
        if "wallpaper" not in self._device()["permissions"]:
            raise ApiError(403, "forbidden")
        if self.headers.get("Content-Type") != "image/jpeg":
            raise ApiError(415, "bad_request")
        length = self._length(MAX_IMAGE)
        data = self.rfile.read(length)
        if len(data) < length:
            raise ApiError(400, "bad_request")
        self.close_connection = close
        self.server.backend.wallpaper.set_photo(data)
        return {"ok": True}

    def _length(self, limit):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > limit or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise ApiError(413, "bad_request")
        return length

    def _read_body(self):
        raw = self.rfile.read(self._length(MAX_BODY))
        # Requiring JSON keeps web pages from sending simple cross-site requests
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            raise ApiError(415, "bad_request")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ApiError(400, "bad_request")
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request")
        return body

    def _send_json(self, status, data):
        self._send(status, json.dumps(data).encode("utf-8"), "application/json")

    def _send(self, status, data, content_type):
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store" if content_type == "application/json" else "private, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            self.close_connection = True

    def _device(self):
        scheme, _sep, token = (self.headers.get("Authorization") or "").partition(" ")
        device = self.server.devices.check(token.strip()) if scheme == "Bearer" else None
        if device is None:
            raise ApiError(401, "unauthorized")
        return device

    def _route(self, method, path, query, body):
        backend = self.server.backend
        pairing = self.server.pairing
        request = (method, path)

        # Public endpoints
        if request == ("GET", "/api/info"):
            return {"app": "pc-remote", "api": API_VERSION, "name": socket.gethostname()}
        if request == ("POST", "/api/pair/start"):
            return pairing.start(str(body.get("device", "")).strip()[:60] or "Android")
        if request == ("POST", "/api/pair/exchange"):
            return pairing.exchange(str(body.get("session", "")), str(body.get("nonce", "")))
        if request == ("POST", "/api/pair/result"):
            return pairing.result(str(body.get("session", "")))

        device = self._device()

        def need(permission):
            if permission not in device["permissions"]:
                raise ApiError(403, "forbidden")

        if request == ("GET", "/api/state"):
            return backend.get_state(device["permissions"])
        if request == ("GET", "/api/icon"):
            need("apps")
            return backend.get_icon(query.get("id", ""))
        if request == ("POST", "/api/launch"):
            need("apps")
            backend.launch(str(body.get("id", "")))
            return {"ok": True}
        if request == ("POST", "/api/power"):
            need("power")
            backend.power(str(body.get("action", "")), device["name"])
            return {"ok": True}
        if request == ("POST", "/api/power/cancel"):
            need("power")
            backend.cancel_power()
            return {"ok": True}
        if request == ("POST", "/api/updates"):
            need("updates")
            backend.update(str(body.get("action", "")), device["name"])
            return {"ok": True}
        if request == ("GET", "/api/wallpapers"):
            need("wallpaper")
            return backend.wallpaper.get()
        if request == ("GET", "/api/wallpaper/thumbnail"):
            need("wallpaper")
            return backend.wallpaper.get_thumbnail(query.get("id", ""))
        if request == ("POST", "/api/wallpaper"):
            need("wallpaper")
            if "slideshow" in body:
                backend.wallpaper.set_slideshow(body["slideshow"] is True)
            else:
                backend.wallpaper.set(str(body.get("id", "")))
            return {"ok": True}
        if request == ("POST", "/api/mouse"):
            need("keyboard")
            backend.mouse.handle(body)
            return {"ok": True}
        if request == ("POST", "/api/keyboard"):
            need("keyboard")
            # Either some text or the name of a key
            if "key" in body:
                backend.keyboard.press(str(body["key"]))
            else:
                backend.keyboard.type(str(body.get("text", "")))
            return {"ok": True}
        raise ApiError(404, "not_found")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port, identity, backend, devices, pairing):
        self.context = identity.context()
        self.backend = backend
        self.devices = devices
        self.pairing = pairing
        self.stopped = False  # also ends connections which are kept alive
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(("0.0.0.0", port), Handler)

    def process_request(self, request, client_address):
        # Bound the number of threads anybody on the network can make us start
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            # The handshake is done here: a slow client must not block the others
            request.settimeout(10)
            try:
                request = self.context.wrap_socket(request, server_side=True)
            except OSError:
                self.shutdown_request(request)
                return
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def stop(self):
        self.stopped = True
        self.shutdown()
        self.server_close()
