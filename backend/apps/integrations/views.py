"""Server-to-server Universal Licensing API: /api/integrations/v1/... (X-Client-Id + X-Client-Secret, product-scoped)."""
import logging
import uuid

from django.conf import settings
from django.core.cache import cache
from django.db import InterfaceError, OperationalError
from django.utils import timezone
from rest_framework.exceptions import APIException, ParseError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import secure_envelope
from . import services as s
from . import universe
from .spec import VERSION
from .models import IntegrationCredential
from .services import IntegrationError

logger = logging.getLogger(__name__)


def client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return (forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR", ""))[:45]


class V1View(APIView):
    authentication_classes = []  # machine credentials only; no cookies, hence no CSRF surface
    permission_classes = []
    step = None  # verification step recorded after a successful call

    def _client(self, request):
        cred = s.authenticate_client(request.headers.get("X-Client-Id"), request.headers.get("X-Client-Secret"))
        if not cred:
            cid = request.headers.get("X-Client-Id", "")[:40]
            known = IntegrationCredential.objects.filter(client_id=cid).select_related("project").first() if cid else None
            # a known Client ID with a wrong/missing secret is shown in that project's Sync Logs (the secret itself is never logged)
            s.audit(known.project if known else None, "api.unauthenticated", cid, ok=False, ip=client_ip(request))
            raise IntegrationError("UNAUTHENTICATED", "Missing or invalid API credentials.", 401)
        if not cred.project.enabled:
            raise IntegrationError("INTEGRATION_DISABLED", "This integration is disabled in Nexus.", 403)
        limit = int(getattr(settings, "INTEGRATION_RATE_LIMIT_PER_MIN", 300))
        bucket = f"int:rl:{cred.client_id}:{int(timezone.now().timestamp() // 60)}"
        cache.add(bucket, 0, 70)
        if cache.incr(bucket) > limit:
            raise IntegrationError("RATE_LIMITED", "Rate limit exceeded; retry in a minute.", 429)
        return cred

    def open_body(self, cred, data, request):
        """Hook for endpoints with an encrypted body. Every other endpoint receives the JSON as sent."""
        return data

    def dispatch_call(self, request, **kwargs):
        rid = uuid.uuid4().hex
        try:
            cred = self._client(request)
            project = cred.project
            if request.method == "POST":
                try:
                    data = request.data
                except ParseError:
                    raise IntegrationError("INVALID_JSON", "The request body is not valid JSON.", 400)
                if not isinstance(data, dict):
                    raise IntegrationError("INVALID_JSON", "The request body must be a JSON object.", 400)
                data = self.open_body(cred, data, request)
                if str(data.get("project_code", "")).upper() != project.code:
                    s.audit(project, "api.project_mismatch", data.get("project_code", ""), ok=False, ip=client_ip(request))
                    raise IntegrationError("PROJECT_MISMATCH", "project_code does not match these credentials.", 403)
            else:
                data = {}
            out = self.process(project, data, request, **kwargs)
            status, body = out if isinstance(out, tuple) else (200, out)
            if self.step and status < 300:
                s.mark_step(project, self.step)
            return Response({"ok": True, "data": body, "request_id": rid}, status=status)
        except IntegrationError as exc:
            return Response({"ok": False, "error": {"code": exc.code, "message": exc.message, **exc.data}, "request_id": rid}, status=exc.status)

    def post(self, request, **kwargs):
        return self.dispatch_call(request, **kwargs)

    get = post


class RegisterView(V1View):
    step = "register"

    def process(self, project, data, request):
        key = (request.headers.get("Idempotency-Key") or str(data.get("idempotency_key") or ""))[:100]
        if universe.is_universe(project):  # UNIVERSE: queue for review; nothing is issued before Save & Allow
            prior = universe.Reg.objects.filter(project=project, external_customer_id=str(data.get("external_customer_id") or "").strip()).values_list("status", flat=True).first()
            try:
                reg, created = universe.ingest(project, data, data.get("tally") or {}, actor="push")
            except IntegrationError as exc:  # a rejected registration is visible in Sync Logs (code only - no personal data, no secrets)
                s.audit(project, "registration.rejected", str(data.get("external_customer_id") or "")[:60], ok=False, ip=client_ip(request), detail=exc.code)
                raise
            # Automatic 3-day Trial only for a NEW push registration, or one whose Tally verification has just completed. A registration an admin
            # already holds / queued (sync, manual) is never auto-approved by a repeated push.
            # A registration the project itself pushed is never left "waiting for approval": when it is verified (or Tally-free) it gets the automatic Trial,
            # including a repeat push of a still-pending one. Only HELD / REJECTED (an admin decision) and sync/manual queue entries stay with the admin.
            if reg.status == universe.Reg.PENDING_REVIEW and (created or prior == universe.Reg.PENDING_TALLY or reg.source == "PUSH"):
                return universe.auto_trial_response(reg)
            return universe.ingest_response(reg)
        if project.tally_serial_required:  # Tally-integrated project: Tally verification first (isolated service)
            from . import tally
            return tally.register_tally_customer(project, data, data.get("tally") or {}, idem_key=key)
        return s.register_customer(project, data, idem_key=key)


class WebhookTestView(V1View):
    """Safe connection test for an authenticated-webhook project: proves routing, credentials and project_code only.
    Creates NO customer or registration, never counts as a live registration (audit action 'webhook.test')."""
    step = None

    def process(self, project, data, request):
        s.audit(project, "webhook.test", "connection test", ok=True, ip=client_ip(request), detail="routing and authentication verified; no customer created")
        return {"routing": "ok", "authentication": "ok", "project_code": project.code, "customer_created": False,
                "live_registration_recorded": False}


class DeviceAuthorizeView(V1View):
    """UNIVERSE: Nexus authorises (or refuses) a device for a customer; the project backend enforces the answer."""
    step = "activation_verify"

    def process(self, project, data, request):
        if not universe.is_universe(project):
            raise IntegrationError("NOT_AVAILABLE", "devices/authorize is available to UNIVERSE projects only.", 404)
        return universe.authorize_device(project, data, client_ip(request))


class TallySubmitView(V1View):
    """UNIVERSE: secure connector path - the project backend submits Tally details for a pending registration."""

    def process(self, project, data, request):
        if not universe.is_universe(project):
            raise IntegrationError("NOT_AVAILABLE", "tally/submit is available to UNIVERSE projects only.", 404)
        return universe.submit_tally(project, data)


class UpdateView(V1View):
    def process(self, project, data, request):
        return s.sync_customer(project, data)


class ImportView(V1View):
    def process(self, project, data, request):
        items = data.get("customers")
        if not isinstance(items, list) or not 1 <= len(items) <= 200:
            raise IntegrationError("VALIDATION_ERROR", "customers must be a list of 1-200 customers.", 422)
        if universe.is_universe(project):
            results = []
            for i in [x for x in items if isinstance(x, dict)]:
                try:
                    reg, _ = universe.ingest(project, i, i.get("tally") or {}, actor="push")
                    results.append({"external_customer_id": reg.external_customer_id, "ok": True, "status": reg.status})
                except IntegrationError as exc:
                    results.append({"external_customer_id": str(i.get("external_customer_id") or ""), "ok": False, "error": exc.code})
        else:
            results = s.bulk_import(project, [i for i in items if isinstance(i, dict)], send_email=data.get("send_welcome_email", True) is not False)
        ok = sum(1 for r in results if r["ok"])
        return 200, {"imported": ok, "failed": len(results) - ok, "results": results}


class AuthVerifyView(V1View):
    step = "auth_verify"

    def process(self, project, data, request):
        return s.auth_verify(project, data, client_ip(request))


class ChangePasswordView(V1View):
    """The common envelope (ok / data / error / request_id) plus top-level success / code / message. With an AES-256-GCM request
    envelope (secure_envelope.py) every answer given after the request was authenticated is encrypted the same way."""
    MAX_BODY_BYTES = 8192
    sealing = None  # set once the request envelope has been authenticated

    def _client(self, request):
        if getattr(settings, "INTEGRATION_REQUIRE_HTTPS", False) and not request.is_secure():
            raise IntegrationError("UNAUTHORIZED", "HTTPS is required.", 401)
        cred = super()._client(request)
        try:
            size = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            size = self.MAX_BODY_BYTES + 1
        if size > self.MAX_BODY_BYTES:
            raise IntegrationError("VALIDATION_ERROR", "The request body is too large.", 422)
        return cred

    def open_body(self, cred, data, request):
        project, ip = cred.project, client_ip(request)
        if not secure_envelope.is_envelope(data):
            if secure_envelope.required_for(project):
                s.audit(project, "api.plaintext_refused", "", ok=False, ip=ip)
                raise IntegrationError("VALIDATION_ERROR", "Send this request as an encrypted envelope.", 422)
            s.audit(project, "api.plaintext_accepted", "", ip=ip, detail="change-password without encryption")
            logger.warning("change-password accepted WITHOUT encryption for project %s", project.code)
            return data
        payload, context = secure_envelope.open_request(project, cred.client_id, data, ip)
        self.sealing = context
        secure_envelope.claim(project, context, ip)
        if not isinstance(payload, dict):
            raise IntegrationError("VALIDATION_ERROR", "The encrypted payload must be a JSON object.", 422)
        return payload

    def process(self, project, data, request):
        return s.change_password(project, data, client_ip(request))

    def dispatch_call(self, request, **kwargs):
        try:
            response = super().dispatch_call(request, **kwargs)
        except APIException:
            raise
        except (OperationalError, InterfaceError) as exc:
            response = self._failure("NEXUS_UNAVAILABLE", "Nexus is temporarily unavailable. Please try again.", 503, exc)
        except Exception as exc:
            response = self._failure("NEXUS_OPERATION_FAILED", "The password could not be changed. Please try again.", 502, exc)
        body = response.data
        if body["ok"]:
            body.update(success=True, code="PASSWORD_CHANGED", message="Password changed successfully")
        else:
            code = body["error"]["code"]
            body["error"]["code"] = {"UNAUTHENTICATED": "UNAUTHORIZED", "RATE_LIMITED": "RATE_LIMIT_EXCEEDED"}.get(code, code)
            body.update(success=False, code=body["error"]["code"], message=body["error"]["message"])
        if self.sealing:
            response.data = secure_envelope.seal_response(self.sealing, body, response.status_code)
        return response

    @staticmethod
    def _failure(code, message, status, exc):
        logger.error("change-password failed: %s", type(exc).__name__)  # type only: never request data
        return Response({"ok": False, "error": {"code": code, "message": message}, "request_id": uuid.uuid4().hex}, status=status)


class ForgotPasswordView(V1View):
    def process(self, project, data, request):
        return s.forgot_password(project, data, client_ip(request))


class ResetPasswordView(V1View):
    def process(self, project, data, request):
        return s.reset_password_with_code(project, data, client_ip(request))


class ReconcileView(V1View):
    """POST {"external_customer_ids": [...]} -> which ids Nexus no longer holds (PURGED / UNKNOWN) so the project can drop stale mappings."""
    def process(self, project, data, request):
        return 200, s.reconcile_mappings(project, data.get("external_customer_ids"))


class LicenseValidateView(V1View):
    def process(self, project, data, request):
        return s.validate_license(project, data)


class ActivationRequestView(V1View):
    def process(self, project, data, request):
        return s.request_activation_key(project, data, client_ip(request))


class ActivationVerifyView(V1View):
    def process(self, project, data, request):
        return s.verify_activation(project, data, client_ip(request))


class TransferConfirmView(V1View):
    def process(self, project, data, request):
        return s.confirm_transfer(project, data, client_ip(request))


class IntrospectView(V1View):
    def process(self, project, data, request):
        return s.introspect(project, data)


class LogoutView(V1View):
    def process(self, project, data, request):
        return s.logout(project, data)


class UsageView(V1View):
    def process(self, project, data, request):
        return s.record_usage(project, data)


class ConfigView(V1View):
    def process(self, project, data, request, project_code):
        if project_code.upper() != project.code:
            raise IntegrationError("PROJECT_MISMATCH", "project_code does not match these credentials.", 403)
        return {
            "project_code": project.code, "name": project.name, "status": project.status, "frontend_url": project.frontend_url,
            "serial_length": project.serial_length, "serial_prefix": project.serial_prefix, "activation_key_length": project.activation_key_length,
            "device_limit": project.device_limit, "transfer_policy": project.transfer_policy, "trial_days": project.trial_days,
            "default_license_type": project.default_license_type, "usage_tracking": project.usage_tracking, "api_version": VERSION,
            "required_steps": list(project.REQUIRED_STEPS), "verified_steps": project.steps,
        }


class CustomerSetupView(APIView):
    """Public, token-authenticated: the customer sets their own password from the emailed one-time link. Nothing secret is returned."""
    permission_classes = []
    authentication_classes = []

    def post(self, request):
        from . import universe
        try:
            c = universe.complete_setup(request.data.get("token"), request.data.get("password"))
        except s.IntegrationError as exc:
            return Response({"message": exc.message, "code": exc.code}, status=exc.status)
        return Response({"ok": True, "user_id": c.user_id, "project": c.project.name})


class DeveloperCredentialRedeemView(APIView):
    """Public, single-use: the developer's one-time link + the out-of-band verification code -> a NEW API secret for the same Client ID (shown once)."""
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        try:
            out = s.redeem_handoff(request.data.get("token"), ip=client_ip(request))
        except IntegrationError as exc:
            return Response({"ok": False, "error": {"code": exc.code, "message": exc.message}}, status=exc.status)
        resp = Response({"ok": True, "data": out})
        resp["Cache-Control"] = "no-store"  # the secret must not be cached anywhere
        return resp
