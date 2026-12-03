"""AES-256-GCM application-layer envelope (protocol version 1) for auth/change-password. Protocol: docs/CHANGE-PASSWORD-API.md.

Used ON TOP of HTTPS and of the X-Client-Id / X-Client-Secret project authentication, never instead of them. The GCM tag also authenticates the
metadata (project, client id, key id, timestamp, request id, direction, HTTP status) through the associated data, so no separate HMAC is used.
Keys come only from the INTEGRATION_ENCRYPTION_KEYS environment setting: {"<PROJECT_CODE>": {"<kid>": "<base64 of 32 bytes>"}}."""
import base64
import json
import os
import re
import time
import uuid
from datetime import timedelta

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import IntegrationIdempotency
from .services import IntegrationError, audit

VERSION = "1"
NONCE_BYTES, TAG_BYTES, KEY_BYTES = 12, 16, 32
FIELDS = ("version", "kid", "nonce", "ciphertext", "tag", "timestamp", "request_id")
KID_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
REPLAY_REQUEST_ID, REPLAY_NONCE = "cpw.request_id", "cpw.nonce"


class KeyConfigError(Exception):
    """INTEGRATION_ENCRYPTION_KEYS is unreadable. Deliberately carries no key material."""


def _skew():
    return int(getattr(settings, "INTEGRATION_ENCRYPTION_SKEW_SECONDS", 300))


def _config():
    raw = str(getattr(settings, "INTEGRATION_ENCRYPTION_KEYS", "") or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return {str(code).upper(): dict(keys) for code, keys in data.items()}
    except (ValueError, TypeError, AttributeError):
        raise KeyConfigError("INTEGRATION_ENCRYPTION_KEYS is not valid JSON of the documented shape.") from None


def required_for(project):
    """Fail closed. A project with a key is always encrypted-only. A project without one may send plaintext only if it is explicitly
    named in INTEGRATION_PLAINTEXT_PASSWORD_PROJECTS, or encryption is not required at all (development)."""
    if project.code in _config():
        return True
    if project.code in getattr(settings, "INTEGRATION_PLAINTEXT_PASSWORD_PROJECTS", []):
        return False
    return bool(getattr(settings, "INTEGRATION_ENCRYPTION_REQUIRED", True))


def is_envelope(data):
    return "ciphertext" in data


def _key(project_code, kid):
    """Looked up ONLY under the authenticated project: one project's key can never open another project's request."""
    encoded = _config().get(project_code, {}).get(kid)
    if encoded is None:
        return None
    try:
        key = base64.b64decode(str(encoded), validate=True)
    except ValueError:
        key = b""
    if len(key) != KEY_BYTES:
        raise KeyConfigError("A configured encryption key is not base64 of exactly 32 bytes.")
    return key


def request_aad(project_code, client_id, kid, timestamp, request_id):
    return f"nexus.cpw|{VERSION}|req|{project_code}|{client_id}|{kid}|{timestamp}|{request_id}".encode()


def response_aad(project_code, client_id, kid, timestamp, request_id, status):
    return f"nexus.cpw|{VERSION}|res|{project_code}|{client_id}|{kid}|{timestamp}|{request_id}|{status}".encode()


def _refuse(project, reason, ip):
    """One public answer for every authentication failure; the precise reason is only in the Nexus audit log."""
    audit(project, "api.envelope_rejected", "", ok=False, ip=ip, detail=reason)
    return IntegrationError("UNAUTHORIZED", "The request could not be authenticated.", 401)


def _b64(value):
    if not isinstance(value, str):
        raise ValueError
    return base64.b64decode(value, validate=True)


def open_request(project, client_id, envelope, ip=""):
    """Authenticates and decrypts. Returns (payload, context); the context is what seal_response needs. Replay is checked separately."""
    if set(envelope) != set(FIELDS):
        raise IntegrationError("VALIDATION_ERROR", f"The encrypted envelope must contain exactly: {', '.join(FIELDS)}.", 422)
    kid, timestamp, request_id = envelope["kid"], envelope["timestamp"], envelope["request_id"]
    try:
        canonical = str(uuid.UUID(request_id)) == request_id
    except (ValueError, TypeError, AttributeError):
        canonical = False
    if envelope["version"] != VERSION or not isinstance(kid, str) or not KID_RE.fullmatch(kid) or type(timestamp) is not int or not canonical:
        raise IntegrationError("VALIDATION_ERROR", 'Invalid envelope: version "1", kid, integer timestamp (unix seconds) and a lower-case UUID request_id are required.', 422)
    try:
        nonce, ciphertext, tag = _b64(envelope["nonce"]), _b64(envelope["ciphertext"]), _b64(envelope["tag"])
    except ValueError:
        raise _refuse(project, "bad_encoding", ip) from None
    if len(nonce) != NONCE_BYTES or len(tag) != TAG_BYTES:
        raise _refuse(project, "bad_nonce_or_tag_length", ip)
    if abs(time.time() - timestamp) > _skew():
        raise _refuse(project, "stale_timestamp", ip)
    key = _key(project.code, kid)
    if key is None:
        raise _refuse(project, "unknown_kid", ip)
    try:
        plain = AESGCM(key).decrypt(nonce, ciphertext + tag, request_aad(project.code, client_id, kid, timestamp, request_id))
    except InvalidTag:
        raise _refuse(project, "authentication_failed", ip) from None
    try:
        payload = json.loads(plain.decode("utf-8"))
    except ValueError:
        payload = None
    context = {"key": key, "kid": kid, "request_id": request_id, "nonce": nonce, "project_code": project.code, "client_id": client_id}
    return payload, context


def claim(project, context, ip=""):
    """Burns the request id and the nonce (database unique constraint, so it holds across all workers)."""
    stale = timezone.now() - timedelta(seconds=3 * _skew())  # older entries are already refused by the timestamp check
    IntegrationIdempotency.objects.filter(project=project, endpoint__in=(REPLAY_REQUEST_ID, REPLAY_NONCE), created_at__lt=stale).delete()
    try:
        with transaction.atomic():
            for endpoint, value in ((REPLAY_REQUEST_ID, context["request_id"]), (REPLAY_NONCE, f"{context['kid']}:{context['nonce'].hex()}")):
                IntegrationIdempotency.objects.create(project=project, endpoint=endpoint, key=value, request_hash="", status_code=0, response="")
    except IntegrityError:
        audit(project, "api.replay_rejected", context["request_id"], ok=False, ip=ip)
        raise IntegrationError("REPLAY_REQUEST", "This request was already received. Send a new request_id and nonce.", 409) from None


def seal_response(context, body, status):
    nonce, timestamp = os.urandom(NONCE_BYTES), int(time.time())
    aad = response_aad(context["project_code"], context["client_id"], context["kid"], timestamp, context["request_id"], status)
    sealed = AESGCM(context["key"]).encrypt(nonce, json.dumps(body, default=str).encode("utf-8"), aad)
    text = lambda raw: base64.b64encode(raw).decode()  # noqa: E731
    return {"version": VERSION, "kid": context["kid"], "nonce": text(nonce), "ciphertext": text(sealed[:-TAG_BYTES]), "tag": text(sealed[-TAG_BYTES:]),
            "timestamp": timestamp, "request_id": context["request_id"]}
