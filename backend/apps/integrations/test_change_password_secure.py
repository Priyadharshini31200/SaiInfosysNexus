"""AES-256-GCM envelope, replay, rate limit and log hygiene for auth/change-password. The client side below is written from the protocol
document with the raw primitive only (no Nexus helpers), so it also proves another backend can interoperate."""
import base64
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from unittest import mock

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.db import DatabaseError
from django.test import override_settings

from . import services as s
from .models import IntegrationAudit, IntegrationCustomer, IntegrationIdempotency
from .test_change_password import NEW, PATH, PasswordBase

KEY, OLD_KEY, GSTR_KEY = os.urandom(32), os.urandom(32), os.urandom(32)
b64 = lambda raw: base64.b64encode(raw).decode()  # noqa: E731
KEYS = json.dumps({"MOTHYS": {"mothys-key-v1": b64(OLD_KEY), "mothys-key-v2": b64(KEY)}, "GSTR001": {"gstr001-key-v1": b64(GSTR_KEY)}})


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=1)
        self.lines = []

    def emit(self, record):
        self.lines.append(self.format(record))


@override_settings(INTEGRATION_ENCRYPTION_KEYS=KEYS)
class SecureChangePasswordTests(PasswordBase):
    def envelope(self, payload=None, key=KEY, kid="mothys-key-v2", code="MOTHYS", cid=None, ts=None, rid=None, nonce=None):
        payload = payload or {"project_code": code, "user_id": self.user, "current_password": self.pw, "new_password": NEW}
        ts, rid, nonce = ts or int(time.time()), rid or str(uuid.uuid4()), nonce or os.urandom(12)
        aad = f"nexus.cpw|1|req|{code}|{cid or self.cid}|{kid}|{ts}|{rid}".encode()
        sealed = AESGCM(key).encrypt(nonce, json.dumps(payload).encode(), aad)
        return {"version": "1", "kid": kid, "nonce": b64(nonce), "ciphertext": b64(sealed[:-16]), "tag": b64(sealed[-16:]), "timestamp": ts, "request_id": rid}

    def send(self, body, cid=None, secret=None, **extra):
        return self.api.post("/api/integrations/v1/" + PATH, body, format="json", HTTP_X_CLIENT_ID=cid or self.cid, HTTP_X_CLIENT_SECRET=secret or self.secret, **extra)

    def opened(self, r, key=KEY, code="MOTHYS", cid=None, status=None):
        e = r.data
        self.assertEqual(set(e), {"version", "kid", "nonce", "ciphertext", "tag", "timestamp", "request_id"}, e)
        aad = f"nexus.cpw|1|res|{code}|{cid or self.cid}|{e['kid']}|{e['timestamp']}|{e['request_id']}|{status or r.status_code}".encode()
        return json.loads(AESGCM(key).decrypt(base64.b64decode(e["nonce"]), base64.b64decode(e["ciphertext"]) + base64.b64decode(e["tag"]), aad))

    def assert_refused(self, r, status=401, code="UNAUTHORIZED"):
        self.assertEqual((r.status_code, r.data["code"], r.data["success"]), (status, code, False), r.data)
        self.assert_unchanged()

    def test_encrypted_success_then_new_password_only(self):
        sent = self.envelope()
        self.assertNotIn(self.pw, json.dumps(sent))
        r = self.send(sent)
        body = self.opened(r)
        self.assertEqual((r.status_code, body["success"], body["code"], body["message"]), (200, True, "PASSWORD_CHANGED", "Password changed successfully"))
        self.assertEqual(r.data["request_id"], sent["request_id"])
        self.assertNotIn("PASSWORD_CHANGED", json.dumps(r.data))
        with self.assertRaises(InvalidTag):
            self.opened(r, status=500)  # the HTTP status is authenticated too
        self.assertEqual(self.call("auth/verify", {"user_id": self.user, "password": NEW}).status_code, 200)
        self.assertEqual(self.call("auth/verify", {"user_id": self.user, "password": self.pw}).status_code, 401)

    def test_older_kid_still_works_during_rotation(self):
        r = self.send(self.envelope(key=OLD_KEY, kid="mothys-key-v1"))
        self.assertEqual(self.opened(r, key=OLD_KEY)["code"], "PASSWORD_CHANGED")

    def test_tampering_and_wrong_keys_are_refused_alike(self):
        def flipped(name):
            e = self.envelope()
            raw = bytearray(base64.b64decode(e[name]))
            raw[0] ^= 1
            return {**e, name: b64(bytes(raw))}

        bad = [flipped("tag"), flipped("ciphertext"), flipped("nonce"), {**self.envelope(), "nonce": b64(os.urandom(8))}, {**self.envelope(), "tag": "!!"},
               self.envelope(key=os.urandom(32)), self.envelope(kid="mothys-key-v9"), self.envelope(key=GSTR_KEY, kid="gstr001-key-v1"),
               {**self.envelope(), "request_id": str(uuid.uuid4())}, {**self.envelope(), "timestamp": int(time.time()) - 1},
               self.envelope(ts=int(time.time()) - 301), self.envelope(ts=int(time.time()) + 400)]
        messages = set()
        for body in bad:
            r = self.send(body)
            self.assert_refused(r)
            messages.add(r.data["message"])
        self.assertEqual(len(messages), 1)
        self.assertFalse(IntegrationIdempotency.objects.filter(endpoint__startswith="cpw.").exists())  # nothing recorded for unauthenticated input

    def test_plaintext_and_malformed_envelopes_fail_closed(self):
        plain = {"project_code": "MOTHYS", "user_id": self.user, "current_password": self.pw, "new_password": NEW}
        self.assert_refused(self.send(plain), 422, "VALIDATION_ERROR")
        self.assert_refused(self.send({**self.envelope(), "version": "2"}), 422, "VALIDATION_ERROR")
        self.assert_refused(self.send({**self.envelope(), "request_id": "abc"}), 422, "VALIDATION_ERROR")
        self.assert_refused(self.send({**self.envelope(), "ciphertext": "A" * 9000}), 422, "VALIDATION_ERROR")
        with override_settings(INTEGRATION_ENCRYPTION_KEYS="{broken"):
            self.assert_refused(self.send(plain), 502, "NEXUS_OPERATION_FAILED")
        with override_settings(INTEGRATION_ENCRYPTION_KEYS="", INTEGRATION_ENCRYPTION_REQUIRED=True):
            self.assert_refused(self.send(plain), 422, "VALIDATION_ERROR")

    def test_replay_of_request_id_or_nonce(self):
        wrong = {"project_code": "MOTHYS", "user_id": self.user, "current_password": "nope-nope", "new_password": NEW}
        rid, nonce = str(uuid.uuid4()), os.urandom(12)
        first = self.envelope(wrong, rid=rid, nonce=nonce)
        self.assertEqual(self.opened(self.send(first))["code"], "INVALID_CURRENT_PASSWORD")  # encrypted error response
        for body in (first, self.envelope(rid=rid), self.envelope(nonce=nonce)):
            r = self.send(body)
            self.assertEqual((r.status_code, self.opened(r)["code"]), (409, "REPLAY_REQUEST"))
        self.assert_unchanged()
        self.assertEqual(IntegrationCustomer.objects.get().failed_logins, 1)

    def test_every_response_gets_a_fresh_96_bit_nonce(self):
        wrong = {"project_code": "MOTHYS", "user_id": self.user, "current_password": "nope-nope", "new_password": NEW}
        nonces = [base64.b64decode(self.send(self.envelope(wrong)).data["nonce"]) for _ in range(4)]
        self.assertEqual((len(set(nonces)), {len(n) for n in nonces}), (4, {12}))

    def test_removing_a_key_never_silently_reopens_plaintext(self):
        plain = {"project_code": "MOTHYS", "user_id": self.user, "current_password": self.pw, "new_password": NEW}
        with override_settings(INTEGRATION_PLAINTEXT_PASSWORD_PROJECTS=["MOTHYS"]):
            self.assert_refused(self.send(plain), 422, "VALIDATION_ERROR")  # a project with a key stays encrypted-only even if listed
        with override_settings(INTEGRATION_ENCRYPTION_KEYS="", INTEGRATION_ENCRYPTION_REQUIRED=True):
            self.assert_refused(self.send(plain), 422, "VALIDATION_ERROR")
            with override_settings(INTEGRATION_PLAINTEXT_PASSWORD_PROJECTS=["MOTHYS"]):
                self.assertEqual(self.send(plain).status_code, 200)
        self.assertTrue(IntegrationAudit.objects.filter(action="api.plaintext_accepted").exists())

    def test_production_settings_cannot_switch_security_off(self):
        env = {**os.environ, "DJANGO_DEBUG": "False", "INTEGRATION_ENCRYPTION_REQUIRED": "False", "INTEGRATION_REQUIRE_HTTPS": "False",
               "INTEGRATION_PLAINTEXT_PASSWORD_PROJECTS": "", "NEXUS_LAN_TEST_MODE": "False"}
        code = "import config.settings as c; print(c.INTEGRATION_ENCRYPTION_REQUIRED, c.INTEGRATION_REQUIRE_HTTPS, c.INTEGRATION_PLAINTEXT_PASSWORD_PROJECTS)"
        out = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), "True True []", out.stderr)

    @override_settings(INTEGRATION_REQUIRE_HTTPS=True, SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"))
    def test_https_is_detected_from_the_nginx_header(self):
        self.assert_refused(self.send(self.envelope()))
        self.assert_refused(self.send(self.envelope(), HTTP_X_FORWARDED_PROTO="http"))
        with override_settings(SECURE_PROXY_SSL_HEADER=None):  # without DJANGO_BEHIND_PROXY a client-supplied header is not trusted
            self.assert_refused(self.send(self.envelope(), HTTP_X_FORWARDED_PROTO="https"))
        self.assertEqual(self.send(self.envelope(), HTTP_X_FORWARDED_PROTO="https").status_code, 200)

    def test_authentication_https_and_mapping(self):
        self.assert_refused(self.send(self.envelope(), secret="wrong"))
        with override_settings(INTEGRATION_REQUIRE_HTTPS=True):
            self.assert_refused(self.send(self.envelope()))
            self.assertEqual(self.send(self.envelope({"project_code": "MOTHYS", "user_id": "900000000", "current_password": "x", "new_password": NEW}), secure=True).status_code, 404)
        r = self.send(self.envelope({"project_code": "GSTR001", "user_id": self.user, "current_password": self.pw, "new_password": NEW}))
        self.assertEqual((r.status_code, self.opened(r)["code"]), (403, "PROJECT_MISMATCH"))
        same = self.envelope({"project_code": "MOTHYS", "user_id": self.user, "current_password": self.pw, "new_password": self.pw})
        self.assertEqual(self.opened(self.send(same))["code"], "VALIDATION_ERROR")
        _, _, auth = self.other_project()
        self.assert_refused(self.send(self.envelope(), cid=auth["cid"], secret=auth["secret"]))  # a Mothys envelope under GSTR credentials
        r = self.send(self.envelope({"project_code": "GSTR001", "user_id": self.user, "current_password": self.pw, "new_password": NEW},
                                    key=GSTR_KEY, kid="gstr001-key-v1", code="GSTR001", cid=auth["cid"]), cid=auth["cid"], secret=auth["secret"])
        self.assertEqual((r.status_code, self.opened(r, key=GSTR_KEY, code="GSTR001", cid=auth["cid"])["code"]), (404, "USER_NOT_FOUND"))
        self.assert_unchanged()

    @override_settings(INTEGRATION_PASSWORD_CHANGE_ATTEMPTS=3)
    def test_rate_limit(self):
        wrong = {"project_code": "MOTHYS", "user_id": self.user, "current_password": "nope-nope", "new_password": NEW}
        for _ in range(3):
            self.assertEqual(self.send(self.envelope(wrong)).status_code, 400)
        r = self.send(self.envelope())
        self.assertEqual((r.status_code, self.opened(r)["code"]), (429, "RATE_LIMIT_EXCEEDED"))
        self.assert_unchanged()

    def test_database_failure_rolls_back_and_nothing_sensitive_is_logged(self):
        handler, root = Capture(), logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(1)
        try:
            with mock.patch.object(s, "_revoke_all", side_effect=DatabaseError(f"boom {NEW}")):
                r = self.send(self.envelope())
            self.assertEqual((r.status_code, self.opened(r)["code"]), (502, "NEXUS_OPERATION_FAILED"))
            self.assert_unchanged()
            self.assertEqual(self.send(self.envelope()).status_code, 200)
        finally:
            root.removeHandler(handler)
            root.setLevel(level)
        stored = json.dumps(list(IntegrationAudit.objects.values()) + list(IntegrationIdempotency.objects.filter(endpoint__startswith="cpw.").values()), default=str)
        logged = "\n".join(handler.lines)
        self.assertIn("change-password failed", logged)
        for secret in (self.pw, NEW, self.secret, b64(KEY)):
            self.assertNotIn(secret, logged)
            self.assertNotIn(secret, stored)
