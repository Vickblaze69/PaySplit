"""Provider adapters behind small "ports" (interfaces), so the app never talks to a vendor directly.

- VerificationProvider (KYC, PRD FR-04/FR-05): Dojah sandbox. NIN or BVN lookup, then a
  selfie liveness check and a face match against the ID record. Both must pass.
- PaymentProvider (FR-07, FR-32): Paystack test mode. Dedicated virtual (salary) account,
  test checkout for the admin pay-in, and server-side payment verification.

Secrets come only from environment variables. Responses can carry personal data (names,
photos, dates of birth); these adapters return none of it, only the outcome.
Tests swap in fakes through `set_providers`.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol

ID_PATTERN = re.compile(r"^\d{11}$")


# ---------------------------------------------------------------- HTTP helper
@dataclass
class HttpResult:
    status: int  # 0 means the request never got an answer (network error or timeout)
    body: Any
    error: str = ""


def http_json(method: str, url: str, headers: dict[str, str], payload: Any = None, timeout: int = 30) -> HttpResult:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", "User-Agent": "PaySplit/1.0", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode(errors="replace")
            return HttpResult(resp.status, json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {"message": raw[:300]}
        return HttpResult(exc.code, body)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return HttpResult(0, {}, f"could not be reached ({exc.__class__.__name__})")


def pick(obj: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def message_of(body: Any, fallback: str) -> str:
    for key in ("message", "msg", "error"):
        value = body.get(key) if isinstance(body, dict) else None
        if isinstance(value, str) and value.strip():
            return value.strip()[:300]
    return fallback


# ---------------------------------------------------------------- ports
@dataclass
class IdentityResult:
    outcome: str  # "found" | "not_found" | "error"
    message: str = ""
    reference: Optional[str] = None


@dataclass
class LivenessResult:
    outcome: str  # "passed" | "failed" | "error"
    message: str = ""


class VerificationProvider(Protocol):
    name: str

    def check_identity(self, id_type: str, id_number: str) -> IdentityResult: ...

    def check_liveness(self, id_type: str, id_number: str, selfie_base64: str) -> LivenessResult: ...


@dataclass
class ProvisionResult:
    status: str  # "Active" | "Pending" | "Failed"
    customer_code: Optional[str] = None
    account_number: Optional[str] = None
    account_name: Optional[str] = None
    bank_name: Optional[str] = None
    message: str = ""


class PaymentProvider(Protocol):
    name: str

    def provision_salary_account(self, *, user_id: int, email: str, first_name: str, last_name: str, phone: str) -> ProvisionResult: ...

    def create_test_checkout(self, *, email: str, amount_kobo: int, reference: str, callback_url: str, metadata: dict) -> str: ...

    def verify_payment(self, reference: str) -> dict: ...

    def list_banks(self) -> list[dict]: ...

    def resolve_account(self, *, bank_code: str, account_number: str) -> dict: ...

    def create_recipient(self, *, name: str, account_number: str, bank_code: str) -> dict: ...

    def transfer(self, *, amount_kobo: int, recipient_code: str, idempotency_key: str, reason: str) -> dict: ...

    def get_transfer(self, idempotency_key: str) -> dict: ...


class ProviderError(RuntimeError):
    """The provider could not answer. The message is safe to show a user."""


class ProviderNotConfigured(ProviderError):
    pass


# ---------------------------------------------------------------- Dojah
class DojahVerification:
    """Dojah KYC. Headers: AppId and Authorization (the secret key, no "Bearer").

    Sandbox base URL https://sandbox.dojah.io; test NIN 70123456789, test BVN 22222222222.
    """

    name = "dojah"

    def __init__(self, base_url: str, app_id: str, secret_key: str, match_threshold: int = 90,
                 http: Callable[..., HttpResult] = http_json):
        self.base_url = base_url.rstrip("/")
        self.headers = {"AppId": app_id, "Authorization": secret_key}
        self.threshold = match_threshold
        self.http = http

    def _error(self, result: HttpResult) -> str:
        if result.status == 0:
            return f"Dojah {result.error}. Try again."
        if result.status in (401, 403):
            return "Dojah rejected PaySplit's credentials. Check DOJAH_APP_ID and DOJAH_SECRET_KEY."
        if result.status == 402:
            return "The Dojah wallet has no balance for this check."
        if result.status == 429:
            return "Too many verification attempts. Wait a minute and try again."
        return message_of(result.body, f"Dojah answered {result.status}.")

    def check_identity(self, id_type: str, id_number: str) -> IdentityResult:
        if id_type not in ("nin", "bvn"):
            return IdentityResult("not_found", "Choose NIN or BVN.")
        if not ID_PATTERN.match(id_number):
            return IdentityResult("not_found", f"A {id_type.upper()} is 11 digits.")
        path = f"/api/v1/kyc/nin?nin={id_number}" if id_type == "nin" else f"/api/v1/kyc/bvn/full?bvn={id_number}"
        result = self.http("GET", self.base_url + path, self.headers)
        not_found = f"We could not find that {id_type.upper()}. Check the number and try again."
        if result.status == 404 or (result.status == 400 and re.search(r"not found|no record|invalid", message_of(result.body, ""), re.I)):
            return IdentityResult("not_found", not_found)
        if not 200 <= result.status < 300:
            return IdentityResult("error", self._error(result))
        entity = pick(result.body, "entity")
        if not isinstance(entity, dict) or not entity:
            return IdentityResult("not_found", not_found)
        return IdentityResult("found", reference=pick(result.body, "reference_id") or pick(entity, "reference_id"))

    def check_liveness(self, id_type: str, id_number: str, selfie_base64: str) -> LivenessResult:
        image = re.sub(r"^data:image/[a-z]+;base64,", "", selfie_base64 or "", flags=re.I)
        if len(image) < 1000:
            return LivenessResult("failed", "Take a clear selfie and try again.")
        live = self.http("POST", self.base_url + "/api/v1/ml/liveness", self.headers, {"image": image})
        if not 200 <= live.status < 300:
            return LivenessResult("error", self._error(live))
        match = self.http("POST", f"{self.base_url}/api/v1/kyc/{id_type}/verify", self.headers,
                          {id_type: id_number, "selfie_image": image, "threshold": self.threshold})
        if not 200 <= match.status < 300:
            return LivenessResult("error", self._error(match))
        is_live = pick(live.body, "entity", "liveness", "liveness_check") is True
        matched = pick(match.body, "entity", "selfie_verification", "match") is True
        if not is_live:
            return LivenessResult("failed", "The liveness check did not pass. Use a live photo, not a picture of a screen or print.")
        if not matched:
            return LivenessResult("failed", f"The selfie did not match your {id_type.upper()} record. Try again in good light.")
        return LivenessResult("passed")


# ---------------------------------------------------------------- Paystack
class PaystackPayments:
    """Paystack, restricted to test mode (the secret key must start with sk_test_)."""

    name = "paystack"

    def __init__(self, secret_key: str, preferred_bank: str = "test-bank", http: Callable[..., HttpResult] = http_json):
        if not secret_key.startswith("sk_test_"):
            raise ProviderNotConfigured("PaySplit only runs against Paystack test mode. Use an sk_test_ key.")
        self.headers = {"Authorization": f"Bearer {secret_key}"}
        self.preferred_bank = preferred_bank
        self.http = http

    def _call(self, method: str, path: str, payload: Any = None) -> HttpResult:
        return self.http(method, "https://api.paystack.co" + path, self.headers, payload)

    @staticmethod
    def _ok(result: HttpResult) -> bool:
        return 200 <= result.status < 300 and pick(result.body, "status") is True

    def provision_salary_account(self, *, user_id: int, email: str, first_name: str, last_name: str, phone: str) -> ProvisionResult:
        customer = self._call("POST", "/customer", {
            "email": email, "first_name": first_name, "last_name": last_name,
            **({"phone": phone} if phone else {}), "metadata": {"paysplit_user_id": user_id},
        })
        code = pick(customer.body, "data", "customer_code")
        if not self._ok(customer) or not code:
            return ProvisionResult("Failed", message=customer.error or message_of(customer.body, "Paystack could not create the customer."))

        def from_account(acct: Any) -> Optional[ProvisionResult]:
            number, name, bank = pick(acct, "account_number"), pick(acct, "account_name"), pick(acct, "bank", "name")
            if number and name and bank:
                return ProvisionResult("Active", code, str(number), str(name), str(bank))
            return None

        created = self._call("POST", "/dedicated_account", {
            "customer": code, "preferred_bank": self.preferred_bank,
            "first_name": first_name, "last_name": last_name, **({"phone": phone} if phone else {}),
        })
        if self._ok(created):
            return from_account(pick(created.body, "data")) or ProvisionResult("Pending", code, message="Paystack is still creating the account.")
        # A retry after a lost response: the customer may already have one. Read it back.
        existing = self._call("GET", f"/customer/{code}")
        if self._ok(existing):
            accounts = pick(existing.body, "data", "dedicated_accounts") or []
            for acct in accounts if isinstance(accounts, list) else [accounts]:
                found = from_account(acct)
                if found and pick(acct, "active") is not False:
                    return found
        return ProvisionResult("Failed", code, message=created.error or message_of(created.body, "Paystack could not create the account."))

    def create_test_checkout(self, *, email: str, amount_kobo: int, reference: str, callback_url: str, metadata: dict) -> str:
        result = self._call("POST", "/transaction/initialize", {
            "email": email, "amount": amount_kobo, "currency": "NGN", "reference": reference,
            "callback_url": callback_url, "metadata": metadata,
        })
        url = pick(result.body, "data", "authorization_url")
        if not self._ok(result) or not url:
            raise ProviderError(result.error or message_of(result.body, "Paystack could not start the checkout."))
        return str(url)

    def verify_payment(self, reference: str) -> dict:
        """Ask Paystack for the authoritative state of a payment. Never trust the webhook body alone."""
        if not re.fullmatch(r"[A-Za-z0-9_.=-]{1,100}", reference or ""):
            raise ProviderError("Invalid payment reference.")
        result = self._call("GET", f"/transaction/verify/{reference}")
        if result.status == 0:
            raise ProviderError(f"Paystack {result.error}. Try again.")
        if not self._ok(result):
            raise ProviderError(message_of(result.body, f"Paystack answered {result.status}."))
        return pick(result.body, "data") or {}

    def list_banks(self) -> list[dict]:
        result = self._call("GET", "/bank?country=nigeria&currency=NGN&perPage=100")
        if not self._ok(result):
            raise ProviderError(message_of(result.body, "Paystack bank list is unavailable."))
        rows = pick(result.body, "data") or []
        return sorted([{"name": str(pick(row, "name") or ""), "code": str(pick(row, "code") or ""),
                        "slug": pick(row, "slug")} for row in rows if isinstance(row, dict)
                       and pick(row, "active") is not False and pick(row, "code")], key=lambda x: x["name"].casefold())

    def resolve_account(self, *, bank_code: str, account_number: str) -> dict:
        if not re.fullmatch(r"\d{10}", account_number or "") or not re.fullmatch(r"[A-Za-z0-9_-]{1,30}", bank_code or ""):
            return {"ok": False, "reason": "Choose a bank and enter a valid 10-digit account number."}
        from urllib.parse import urlencode
        query = urlencode({"account_number": account_number, "bank_code": bank_code})
        result = self._call("GET", "/bank/resolve?" + query)
        account_name = pick(result.body, "data", "account_name")
        if not self._ok(result) or not account_name:
            return {"ok": False, "reason": message_of(result.body, "We could not verify that account.")}
        return {"ok": True, "account_name": str(account_name),
                "account_number": str(pick(result.body, "data", "account_number") or account_number)}

    def create_recipient(self, *, name: str, account_number: str, bank_code: str) -> dict:
        result = self._call("POST", "/transferrecipient", {"type": "nuban", "name": name[:100],
            "account_number": account_number, "bank_code": bank_code, "currency": "NGN"})
        code = pick(result.body, "data", "recipient_code")
        if not self._ok(result) or not code:
            return {"ok": False, "reason": result.error or message_of(result.body, "Paystack could not save this recipient.")}
        return {"ok": True, "recipient_code": str(code)}

    def transfer(self, *, amount_kobo: int, recipient_code: str, idempotency_key: str, reason: str) -> dict:
        if isinstance(amount_kobo, bool) or not isinstance(amount_kobo, int) or amount_kobo <= 0:
            return {"outcome": "failed", "reason": "Transfer amount is out of range."}
        if not re.fullmatch(r"[a-z0-9_-]{16,50}", idempotency_key or ""):
            return {"outcome": "failed", "reason": "Invalid transfer idempotency key."}
        result = self._call("POST", "/transfer", {"source": "balance", "amount": amount_kobo,
            "recipient": recipient_code, "reference": idempotency_key, "reason": reason[:100], "currency": "NGN"})
        transfer_code = pick(result.body, "data", "transfer_code")
        status = str(pick(result.body, "data", "status") or "").lower()
        if self._ok(result):
            if status == "success": return {"outcome": "success", "transfer_code": transfer_code}
            if status in {"failed", "abandoned", "rejected", "blocked"}:
                return {"outcome": "failed", "transfer_code": transfer_code, "reason": f"Paystack status: {status}"}
            return {"outcome": "pending", "transfer_code": transfer_code, "reason": ""}
        if result.status == 0 or result.status == 429 or result.status >= 500:
            return {"outcome": "uncertain", "reason": result.error or message_of(result.body, f"Paystack answered {result.status}.")}
        # A 4xx can still follow an accepted transfer; confirm by the same reference before refunding.
        lookup = self.get_transfer(idempotency_key)
        if lookup.get("found"):
            return {"outcome": lookup.get("status", "pending"), "transfer_code": lookup.get("transfer_code"), "reason": lookup.get("reason", "")}
        if lookup.get("found") is False:
            return {"outcome": "failed", "reason": message_of(result.body, f"Paystack answered {result.status}.")}
        return {"outcome": "uncertain", "reason": "Transfer result is unknown; reconcile before retrying."}

    def get_transfer(self, idempotency_key: str) -> dict:
        result = self._call("GET", "/transfer/verify/" + idempotency_key)
        if result.status == 404 or (result.status == 400 and "not found" in message_of(result.body, "").lower()):
            return {"found": False}
        if not self._ok(result):
            return {"found": None, "reason": result.error or message_of(result.body, f"Paystack answered {result.status}.")}
        status = str(pick(result.body, "data", "status") or "pending").lower()
        if status not in {"success", "reversed", "failed", "abandoned", "rejected", "blocked"}:
            status = "pending"
        elif status in {"abandoned", "rejected", "blocked"}:
            status = "failed"
        return {"found": True, "status": status, "transfer_code": pick(result.body, "data", "transfer_code"),
                "reason": pick(result.body, "data", "reason")}


# ---------------------------------------------------------------- wiring
_overrides: dict[str, Any] = {}


def set_providers(verification: Any = None, payments: Any = None) -> None:
    """Tests use this to swap in fakes. Pass nothing to go back to the environment's providers."""
    _overrides.clear()
    if verification is not None:
        _overrides["verification"] = verification
    if payments is not None:
        _overrides["payments"] = payments


def verification_provider() -> VerificationProvider:
    if "verification" in _overrides:
        return _overrides["verification"]
    app_id, secret = os.environ.get("DOJAH_APP_ID", "").strip(), os.environ.get("DOJAH_SECRET_KEY", "").strip()
    if not app_id or not secret:
        raise ProviderNotConfigured("Identity verification is not set up on this server (DOJAH_APP_ID, DOJAH_SECRET_KEY).")
    return DojahVerification(os.environ.get("DOJAH_BASE_URL", "https://sandbox.dojah.io"), app_id, secret)


def payment_provider() -> PaymentProvider:
    if "payments" in _overrides:
        return _overrides["payments"]
    secret = os.environ.get("PAYSTACK_SECRET_KEY", "").strip()
    if not secret:
        raise ProviderNotConfigured("Payments are not set up on this server (PAYSTACK_SECRET_KEY).")
    return PaystackPayments(secret, os.environ.get("PAYSTACK_PREFERRED_BANK", "test-bank"))
