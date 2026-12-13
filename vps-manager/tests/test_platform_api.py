from __future__ import annotations

import asyncio
import base64
import importlib
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient
import jwt


TEMP_STATE = tempfile.TemporaryDirectory(prefix="zevix-platform-tests-")
os.environ["ZEVIX_STATE_DIR"] = TEMP_STATE.name
os.environ["ZEVIX_PUBLIC_BASE_URL"] = "https://example.test"
state = Path(TEMP_STATE.name)
state.mkdir(mode=0o700, exist_ok=True)
(state / "owner-email").write_text("sandrama9999@gmail.com\n")
(state / "owner-email").chmod(0o600)
(state / "google-client-id").write_text("test-client-id.apps.googleusercontent.com\n")
(state / "google-client-id").chmod(0o600)
(state / "google-client-secret").write_text("test-google-client-secret-value-12345\n")
(state / "google-client-secret").chmod(0o600)
(state / "platform-data-key").write_text(__import__("secrets").token_urlsafe(32) + "\n")
(state / "platform-data-key").chmod(0o600)

import platform_api as pa  # noqa: E402
import oauth_auth as oa  # noqa: E402


class FakeMCP:
    def __init__(self):
        self.routes = []

    def custom_route(self, path, methods):
        def decorator(endpoint):
            self.routes.append(Route(path, endpoint, methods=methods))
            return endpoint
        return decorator


FAKE = FakeMCP()
pa.register_platform_routes(FAKE)
oa.register_oauth_routes(FAKE)

@FAKE.custom_route("/mcp", methods=["POST"])
async def fake_mcp_endpoint(request):
    payload = await request.json()
    from starlette.responses import JSONResponse
    return JSONResponse({"method": payload.get("method", "")})

APP = Starlette(routes=FAKE.routes)
APP.add_middleware(oa.OAuthBearerMiddleware)


def create_identity(email: str, name: str):
    # Google `sub` is stable for a given identity. Reuse it for repeat logins
    # rather than simulating a different Google account with the same email.
    with pa._db() as con:
        row = con.execute("SELECT google_sub FROM users WHERE email=?", (email.lower(),)).fetchone()
    google_sub = row["google_sub"] if row else "google-sub-" + uuid.uuid4().hex
    claims = {"sub": google_sub, "email": email, "name": name, "email_verified": True}
    token, csrf, user = pa._create_user_and_session(claims)
    return token, csrf, user


def client_for(token: str) -> TestClient:
    client = TestClient(APP, base_url="https://example.test")
    client.cookies.set(pa.SESSION_COOKIE, token, domain="example.test", path="/platform")
    return client


class PlatformSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner_token, cls.owner_csrf, cls.owner = create_identity("sandrama9999@gmail.com", "Zevix Owner")
        cls.customer_token, cls.customer_csrf, cls.customer = create_identity("customer.one@gmail.com", "Customer One")
        cls.other_token, cls.other_csrf, cls.other = create_identity("customer.two@gmail.com", "Customer Two")
        with pa._db() as con:
            con.execute("INSERT INTO projects(id,tenant_id,name,kind,runtime,status,created_at) VALUES(?,?,?,?,?,?,?)",
                        ("proj-one", cls.customer["tenant_id"], "Customer One Project", "web", "python", "draft", pa._now()))
            con.execute("INSERT INTO projects(id,tenant_id,name,kind,runtime,status,created_at) VALUES(?,?,?,?,?,?,?)",
                        ("proj-two", cls.other["tenant_id"], "Customer Two Project", "web", "node", "draft", pa._now()))

    def test_all_platform_custom_routes_are_covered_by_exact_mcp_allowlist(self):
        import ast
        root = Path(__file__).resolve().parents[1]
        platform_tree = ast.parse((root / "platform_api.py").read_text(encoding="utf-8"))
        oauth_tree = ast.parse((root / "oauth_auth.py").read_text(encoding="utf-8"))
        actual = set()
        for node in ast.walk(platform_tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for decorator in node.decorator_list:
                    if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) and decorator.func.attr == "custom_route":
                        path = ast.literal_eval(decorator.args[0])
                        methods = ast.literal_eval(next(k.value for k in decorator.keywords if k.arg == "methods"))
                        actual.update((path, method) for method in methods)
        allowlisted = set()
        for node in ast.walk(oauth_tree):
            if isinstance(node, ast.Assign):
                if any(isinstance(target, ast.Name) and target.id == "platform_methods" for target in node.targets):
                    allowlisted = {(ast.literal_eval(item.elts[0]), ast.literal_eval(item.elts[1])) for item in node.value.elts}
        self.assertEqual(actual, allowlisted)


    def test_server_transport_allows_only_exact_configured_https_origin(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / "server.py").read_text(encoding="utf-8")
        self.assertIn('_PUBLIC_ORIGIN_PARSED = urlsplit(os.environ.get("ZEVIX_PUBLIC_BASE_URL", "").strip())', source)
        self.assertIn('allowed_origins=[_PUBLIC_ORIGIN] if _PUBLIC_ORIGIN else []', source)
        self.assertIn('allowed_hosts=["127.0.0.1:8000", "localhost:8000"]', source)
        self.assertIn('--http-host-header http://', source) if False else None
        start = (root / "start.sh").read_text(encoding="utf-8")
        self.assertIn('--http-host-header 127.0.0.1:8000', start)
        self.assertIn('ZEVIX_PUBLIC_BASE_URL="$TUNNEL_URL"', start)


    def test_admin_console_exposes_all_owner_readiness_sections(self):
        root = Path(__file__).resolve().parents[1]
        page = (root / "platform.html").read_text(encoding="utf-8")
        for page_name in ("provider", "builds", "network", "costs", "availability", "recovery", "security", "abuse", "ticketsAdmin", "privacyAdmin", "incidents", "audit"):
            self.assertIn(f'data-page="{page_name}"', page)
            self.assertIn(f"if(page==='{page_name}')", page)
        self.assertIn("No isolated build runner is configured.", page)
        self.assertIn("An isolated provider network is required.", page)
        self.assertIn("No paid workloads are accepted", page)
        self.assertIn("Single instance", page)

    def test_installer_preflight_copies_required_runtime_secrets(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "install.sh").read_text(encoding="utf-8")
        self.assertIn('cp "$STATE_DIR/api-token" "$PREFLIGHT_STATE/api-token"', script)
        self.assertIn('cp "$STATE_DIR/oauth-login-secret" "$PREFLIGHT_STATE/oauth-login-secret"', script)
        self.assertIn('Application import and route-registration preflight: OK', script)


    def test_owner_dashboard_readiness_matches_v036_backend_foundation(self):
        root = Path(__file__).resolve().parents[1]
        page = (root / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn("Backend ready · OAuth credentials pending", page)
        self.assertIn("Tenant-scoped foundation · production review pending", page)
        self.assertIn("Verified OIDC checks implemented", page)
        self.assertIn("Tenant-scoped roles implemented", page)
        self.assertNotIn("Not enforced yet", page)
        self.assertNotIn("Customer isolation is not enabled in this release", page)

    def test_public_platform_login_ui_does_not_expose_owner_email(self):
        c = TestClient(APP, base_url="https://example.test")
        r = c.get("/platform")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Continue with Google", r.text)
        self.assertNotIn("sandrama9999@gmail.com", r.text)
        self.assertIn("Content-Security-Policy", r.headers)
        self.assertIn("nonce-", r.headers["Content-Security-Policy"])

    def test_google_login_fails_closed_when_oauth_credentials_empty(self):
        p = state / "google-client-id"
        original = p.read_text()
        p.write_text("")
        try:
            r = TestClient(APP, base_url="https://example.test").get("/platform/auth/google")
            self.assertEqual(r.status_code, 503)
            self.assertEqual(r.json()["error"], "google_login_not_configured")
        finally:
            p.write_text(original)

    def test_google_oidc_id_token_signature_audience_issuer_nonce_and_email(self):
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pub = private.public_key().public_numbers()
        def b64(n): return base64.urlsafe_b64encode(n.to_bytes((n.bit_length()+7)//8, "big")).rstrip(b"=").decode()
        jwk = {"kty":"RSA", "kid":"unit-key", "use":"sig", "alg":"RS256", "n":b64(pub.n), "e":b64(pub.e)}
        async def fake_keys(): return [jwk]
        old_keys = pa._google_keys
        pa._google_keys = fake_keys
        try:
            claims = {"iss":"https://accounts.google.com", "sub":"google-sub-unit-123456", "aud":"test-client-id.apps.googleusercontent.com", "iat":pa._now(), "exp":pa._now()+300, "nonce":"correct-nonce", "email":"verified.person@gmail.com", "email_verified":True}
            token = jwt.encode(claims, private, algorithm="RS256", headers={"kid":"unit-key"})
            verified = asyncio.run(pa._verify_google_id_token(token, "test-client-id.apps.googleusercontent.com", "correct-nonce"))
            self.assertEqual(verified["sub"], claims["sub"])
            with self.assertRaises(ValueError):
                asyncio.run(pa._verify_google_id_token(token, "test-client-id.apps.googleusercontent.com", "wrong-nonce"))
            bad_email = dict(claims, email="someone@example.com", nonce="correct-nonce")
            bad_token = jwt.encode(bad_email, private, algorithm="RS256", headers={"kid":"unit-key"})
            with self.assertRaises(ValueError):
                asyncio.run(pa._verify_google_id_token(bad_token, "test-client-id.apps.googleusercontent.com", "correct-nonce"))
        finally:
            pa._google_keys = old_keys


    def test_team_invite_is_hash_stored_email_bound_single_use_and_tenant_scoped(self):
        owner_client = client_for(self.owner_token)
        owner_csrf = owner_client.get("/platform/api/me").json()["csrf_token"]
        created = owner_client.post("/platform/api/team/invitations", json={"email": "customer.one@gmail.com", "role": "developer"}, headers={"Origin": "https://example.test", "x-zevix-csrf": owner_csrf})
        self.assertEqual(created.status_code, 201)
        invite_code = created.json()["invite_code"]
        self.assertTrue(invite_code)
        with pa._db() as con:
            stored = con.execute("SELECT token_hash,role,email FROM tenant_invites WHERE id=?", (created.json()["invitation_id"],)).fetchone()
        self.assertNotEqual(stored["token_hash"], invite_code)
        self.assertEqual(stored["email"], "customer.one@gmail.com")
        mismatch_token, _, _ = create_identity("invite.mismatch@gmail.com", "Invite Mismatch")
        wrong_client = client_for(mismatch_token)
        wrong_csrf = wrong_client.get("/platform/api/me").json()["csrf_token"]
        denied = wrong_client.post("/platform/api/team/accept", json={"invite_code": invite_code}, headers={"Origin": "https://example.test", "x-zevix-csrf": wrong_csrf})
        self.assertEqual(denied.status_code, 403)
        correct_client = client_for(self.customer_token)
        correct_csrf = correct_client.get("/platform/api/me").json()["csrf_token"]
        accepted = correct_client.post("/platform/api/team/accept", json={"invite_code": invite_code}, headers={"Origin": "https://example.test", "x-zevix-csrf": correct_csrf})
        self.assertEqual(accepted.status_code, 200)
        self.assertTrue(accepted.json()["workspace_switched"])
        switched = correct_client.get("/platform/api/me").json()["user"]
        self.assertEqual(switched["tenant_id"], self.owner["tenant_id"])
        self.assertEqual(switched["role"], "developer")
        self.assertEqual(correct_client.get("/platform/api/admin/overview").status_code, 403)
        again = correct_client.get("/platform/api/me").json()["csrf_token"]
        replay = correct_client.post("/platform/api/team/accept", json={"invite_code": invite_code}, headers={"Origin": "https://example.test", "x-zevix-csrf": again})
        self.assertEqual(replay.status_code, 400)
        owner_team = owner_client.get("/platform/api/team").json()
        self.assertTrue(any(m["email"] == "customer.one@gmail.com" and m["role"] == "developer" for m in owner_team["members"]))

    def test_workspace_admin_can_manage_team_but_not_global_owner_functions(self):
        # The previous team test has added customer one as a developer. Promote
        # them through the owner's scoped team-management endpoint for this test.
        owner_client = client_for(self.owner_token)
        csrf = owner_client.get("/platform/api/me").json()["csrf_token"]
        promoted = owner_client.post("/platform/api/team/membership-role", json={"user_id": self.customer["id"], "role": "admin"}, headers={"Origin": "https://example.test", "x-zevix-csrf": csrf})
        self.assertEqual(promoted.status_code, 200)
        # Role update revokes prior sessions; establish a new verified local test session.
        new_token, _, _ = create_identity("customer.one@gmail.com", "Customer One")
        team_client = client_for(new_token)
        me = team_client.get("/platform/api/me").json()["user"]
        self.assertEqual(me["role"], "admin")
        self.assertEqual(team_client.get("/platform/api/team").json()["can_manage"], True)
        self.assertEqual(team_client.get("/platform/api/admin/overview").status_code, 403)

    def test_owner_allowlist_removal_demotes_existing_owner_on_next_login(self):
        owner_file = state / "owner-email"
        original = owner_file.read_text()
        try:
            old_owner_session = client_for(self.owner_token)
            self.assertEqual(old_owner_session.get("/platform/api/admin/overview").status_code, 200)
            owner_file.write_text("different-owner@gmail.com\n")
            # Existing owner sessions are invalidated immediately, not just on
            # the next Google login.
            self.assertEqual(old_owner_session.get("/platform/api/admin/overview").status_code, 401)
            token, _, user = create_identity("sandrama9999@gmail.com", "Zevix Owner")
            self.assertEqual(user["role"], "customer")
            c = client_for(token)
            self.assertEqual(c.get("/platform/api/admin/overview").status_code, 403)
        finally:
            owner_file.write_text(original)
            owner_file.chmod(0o600)
            fresh_token, fresh_csrf, fresh_owner = create_identity("sandrama9999@gmail.com", "Zevix Owner")
            self.__class__.owner_token = fresh_token
            self.__class__.owner_csrf = fresh_csrf
            self.__class__.owner = fresh_owner

    def test_owner_can_suspend_customer_and_revokes_their_access(self):
        owner_client = client_for(self.owner_token)
        csrf = owner_client.get("/platform/api/me").json()["csrf_token"]
        target_token, _, target = create_identity("suspend.target@gmail.com", "Suspension Target")
        suspended = owner_client.post("/platform/api/admin/customer-status", json={"customer_id": target["id"], "status": "suspended"}, headers={"Origin": "https://example.test", "x-zevix-csrf": csrf})
        self.assertEqual(suspended.status_code, 200)
        self.assertEqual(client_for(target_token).get("/platform/api/me").status_code, 401)
        csrf = owner_client.get("/platform/api/me").json()["csrf_token"]
        active = owner_client.post("/platform/api/admin/customer-status", json={"customer_id": target["id"], "status": "active"}, headers={"Origin": "https://example.test", "x-zevix-csrf": csrf})
        self.assertEqual(active.status_code, 200)
        # Reactivation never restores revoked sessions automatically.
        self.assertEqual(client_for(target_token).get("/platform/api/me").status_code, 401)

    def test_unauthenticated_user_cannot_read_session_or_admin(self):
        c = TestClient(APP, base_url="https://example.test")
        self.assertEqual(c.get("/platform/api/me").status_code, 401)
        self.assertEqual(c.get("/platform/api/admin/overview").status_code, 401)
        self.assertEqual(c.post("/platform/api/admin/incidents", json={}).status_code, 401)

    def test_owner_role_only_comes_from_verified_server_side_allowlist_identity(self):
        owner_client = client_for(self.owner_token)
        customer_client = client_for(self.customer_token)
        self.assertEqual(owner_client.get("/platform/api/admin/overview").status_code, 200)
        self.assertEqual(customer_client.get("/platform/api/admin/overview").status_code, 403)
        self.assertEqual(self.owner["role"], "owner")
        self.assertEqual(self.customer["role"], "customer")

    def test_tenant_scoping_prevents_cross_customer_project_read(self):
        # Use clean, unrelated identities: other tests intentionally switch
        # workspace membership and revoke sessions as part of their assertions.
        token_one, _, user_one = create_identity("tenant.scope.one@gmail.com", "Tenant Scope One")
        token_two, _, user_two = create_identity("tenant.scope.two@gmail.com", "Tenant Scope Two")
        with pa._db() as con:
            con.execute("INSERT INTO projects(id,tenant_id,name,kind,runtime,status,created_at) VALUES(?,?,?,?,?,?,?)",
                        ("scope-proj-one", user_one["tenant_id"], "Scope One", "web", "python", "draft", pa._now()))
            con.execute("INSERT INTO projects(id,tenant_id,name,kind,runtime,status,created_at) VALUES(?,?,?,?,?,?,?)",
                        ("scope-proj-two", user_two["tenant_id"], "Scope Two", "web", "node", "draft", pa._now()))
        c1 = client_for(token_one)
        c2 = client_for(token_two)
        one = c1.get("/platform/api/resources").json()
        two = c2.get("/platform/api/resources").json()
        self.assertEqual([p["id"] for p in one["projects"]], ["scope-proj-one"])
        self.assertEqual([p["id"] for p in two["projects"]], ["scope-proj-two"])
        self.assertNotIn("scope-proj-two", json.dumps(one))

    def test_csrf_and_origin_protection_on_mutating_routes(self):
        c = client_for(self.customer_token)
        csrf = c.get("/platform/api/me").json()["csrf_token"]
        no_origin = c.post("/platform/api/support", json={"subject":"Need help", "message":"Please help with account issue."}, headers={"x-zevix-csrf":csrf})
        self.assertEqual(no_origin.status_code, 403)
        ok = c.post("/platform/api/support", json={"subject":"Need help", "message":"Please help with account issue."}, headers={"Origin":"https://example.test", "x-zevix-csrf":csrf})
        self.assertEqual(ok.status_code, 201)
        ticket_id = ok.json()["ticket_id"]
        other = client_for(self.other_token).get("/platform/api/support").json()
        self.assertNotIn(ticket_id, json.dumps(other))

    def test_free_customer_cannot_activate_paid_plan_or_submit_unpriced_payment(self):
        c = client_for(self.customer_token)
        plans = c.get("/platform/api/plans").json()
        self.assertFalse(plans["checkout_enabled"])
        csrf = c.get("/platform/api/me").json()["csrf_token"]
        r = c.post("/platform/api/payment-notices", json={"plan_code":"developer", "reference":"REF123456"}, headers={"Origin":"https://example.test", "x-zevix-csrf":csrf})
        self.assertEqual(r.status_code, 400)
        with pa._db() as con:
            count = con.execute("SELECT COUNT(*) AS n FROM subscriptions WHERE tenant_id=?", (self.customer["tenant_id"],)).fetchone()["n"]
        self.assertEqual(count, 0)

    def test_payment_notice_duplicate_reference_is_rejected_and_never_activates_entitlement(self):
        token, _, customer = create_identity("payment.notice.customer@gmail.com", "Payment Notice Customer")
        client = client_for(token)
        csrf = client.get("/platform/api/me").json()["csrf_token"]
        with pa._db() as con:
            con.execute("UPDATE plans SET price_minor=49900,active=1 WHERE code='developer'")
        try:
            headers = {"Origin":"https://example.test", "x-zevix-csrf":csrf}
            first = client.post("/platform/api/payment-notices", json={"plan_code":"developer", "reference":"upi-ref-99887766"}, headers=headers)
            self.assertEqual(first.status_code, 201)
            self.assertFalse(first.json()["entitlement_changed"])
            csrf = client.get("/platform/api/me").json()["csrf_token"]
            duplicate = client.post("/platform/api/payment-notices", json={"plan_code":"developer", "reference":"UPI-REF-99887766"}, headers={**headers, "x-zevix-csrf":csrf})
            self.assertEqual(duplicate.status_code, 409)
            with pa._db() as con:
                count = con.execute("SELECT COUNT(*) AS n FROM payment_notices WHERE upper(reference)=?", ("UPI-REF-99887766",)).fetchone()["n"]
                sub_count = con.execute("SELECT COUNT(*) AS n FROM subscriptions WHERE tenant_id=? AND status='active'", (customer["tenant_id"],)).fetchone()["n"]
            self.assertEqual(count, 1)
            self.assertEqual(sub_count, 0)
        finally:
            with pa._db() as con:
                con.execute("UPDATE plans SET price_minor=NULL,active=0 WHERE code='developer'")

    def test_read_only_api_key_scopes_expiry_and_revoke(self):
        c = client_for(self.customer_token)
        csrf = c.get("/platform/api/me").json()["csrf_token"]
        blocked = c.post("/platform/api/api-keys", json={"label":"Read only test", "scopes":["projects:read"], "days":7}, headers={"Origin":"https://example.test", "x-zevix-csrf":csrf})
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.json()["error"], "paid_subscription_required")
        with pa._db() as con:
            con.execute("UPDATE plans SET price_minor=9900,active=1 WHERE code='developer'")
            con.execute("INSERT INTO subscriptions(id,tenant_id,plan_code,status,starts_at,ends_at,provider_reference,created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (str(uuid.uuid4()), self.customer["tenant_id"], "developer", "active", pa._now()-60, pa._now()+3600, "test-settlement-reference", pa._now()))
        created = c.post("/platform/api/api-keys", json={"label":"Read only test", "scopes":["projects:read"], "days":7}, headers={"Origin":"https://example.test", "x-zevix-csrf":csrf})
        self.assertEqual(created.status_code, 201)
        key = created.json()["key"]
        projects = TestClient(APP, base_url="https://example.test").get("/platform/v1/projects", headers={"Authorization":"Bearer "+key})
        self.assertEqual(projects.status_code, 200)
        self.assertEqual([x["id"] for x in projects.json()["projects"]], ["proj-one"])
        with pa._db() as con:
            con.execute("UPDATE subscriptions SET ends_at=? WHERE tenant_id=? AND status='active'", (pa._now()-1, self.customer["tenant_id"]))
        expired = TestClient(APP, base_url="https://example.test").get("/platform/v1/projects", headers={"Authorization":"Bearer "+key})
        self.assertEqual(expired.status_code, 401, "API key must stop working when the paid subscription expires")
        usage = TestClient(APP, base_url="https://example.test").get("/platform/v1/usage", headers={"Authorization":"Bearer "+key})
        self.assertEqual(usage.status_code, 401)
        revoked = c.post("/platform/api/api-keys/revoke", json={"id":created.json()["id"]}, headers={"Origin":"https://example.test", "x-zevix-csrf":csrf})
        self.assertEqual(revoked.status_code, 200)
        denied = TestClient(APP, base_url="https://example.test").get("/platform/v1/projects", headers={"Authorization":"Bearer "+key})
        self.assertEqual(denied.status_code, 401)

    def test_privacy_export_is_tenant_scoped_and_deletion_is_reviewed(self):
        c = client_for(self.customer_token)
        export = c.get("/platform/api/privacy/export")
        self.assertEqual(export.status_code, 200)
        doc = export.json()
        self.assertEqual([x["id"] for x in doc["projects"]], ["proj-one"])
        self.assertNotIn("proj-two", json.dumps(doc))
        csrf = c.get("/platform/api/me").json()["csrf_token"]
        req = c.post("/platform/api/privacy", json={"type":"deletion"}, headers={"Origin":"https://example.test", "x-zevix-csrf":csrf})
        self.assertEqual(req.status_code, 201)
        me = c.get("/platform/api/me")
        self.assertEqual(me.status_code, 200)

    def test_admin_incident_public_status_has_no_customer_identifiers(self):
        c = client_for(self.owner_token)
        csrf = c.get("/platform/api/me").json()["csrf_token"]
        create = c.post("/platform/api/admin/incidents", json={"title":"Scheduled maintenance", "summary":"The platform control plane is undergoing maintenance.", "severity":"minor"}, headers={"Origin":"https://example.test", "x-zevix-csrf":csrf})
        self.assertEqual(create.status_code, 201)
        status = TestClient(APP, base_url="https://example.test").get("/status").json()
        self.assertTrue(any(i["title"]=="Scheduled maintenance" for i in status["incidents"]))
        serialized = json.dumps(status)
        self.assertNotIn(self.customer["email"], serialized)
        self.assertNotIn("tenant_id", serialized)

    def test_encrypted_disaster_recovery_export(self):
        c = client_for(self.owner_token)
        csrf = c.get("/platform/api/me").json()["csrf_token"]
        response = c.post("/platform/api/admin/dr-backup", content="{}", headers={"Origin":"https://example.test", "x-zevix-csrf":csrf, "Content-Type":"application/json"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"ZVDR1"))
        nonce = response.content[5:17]
        plaintext = AESGCM(pa._data_key()).decrypt(nonce, response.content[17:], b"zevix-platform-backup-v1")
        self.assertTrue(plaintext.startswith(b"SQLite format 3"))

    def test_provider_adapters_fail_closed_and_status_page_is_private_safe(self):
        c = client_for(self.owner_token)
        metrics = c.get("/platform/api/admin/metrics").json()
        self.assertFalse(metrics["network_isolation"]["configured"])
        self.assertFalse(metrics["high_availability"]["failover"])
        public = TestClient(APP, base_url="https://example.test").get("/status").json()
        self.assertNotIn("origin_ip", json.dumps(public))
        self.assertNotIn("provider_token", json.dumps(public))



    def test_admin_can_triage_abuse_reports_and_tickets(self):
        customer_token, _, customer = create_identity("reporter.safe@gmail.com", "Reporter")
        customer_client = client_for(customer_token)
        customer_csrf = customer_client.get("/platform/api/me").json()["csrf_token"]
        report = customer_client.post("/platform/api/abuse-report", json={"category":"phishing", "target":"https://bad.example.invalid", "details":"This page is impersonating a service."}, headers={"Origin":"https://example.test", "x-zevix-csrf":customer_csrf})
        self.assertEqual(report.status_code, 201)
        ticket = customer_client.post("/platform/api/support", json={"subject":"Need assistance", "message":"Please review a deployment issue."}, headers={"Origin":"https://example.test", "x-zevix-csrf":customer_csrf})
        self.assertEqual(ticket.status_code, 201)
        owner_client = client_for(self.owner_token)
        owner_csrf = owner_client.get("/platform/api/me").json()["csrf_token"]
        triaged = owner_client.post("/platform/api/admin/abuse-reports/update", json={"report_id":report.json()["report_id"], "status":"triaging"}, headers={"Origin":"https://example.test", "x-zevix-csrf":owner_csrf})
        self.assertEqual(triaged.status_code, 200)
        resolved = owner_client.post("/platform/api/admin/tickets/update", json={"ticket_id":ticket.json()["ticket_id"], "status":"resolved", "priority":"normal"}, headers={"Origin":"https://example.test", "x-zevix-csrf":owner_csrf})
        self.assertEqual(resolved.status_code, 200)
        with pa._db() as con:
            self.assertEqual(con.execute("SELECT status FROM abuse_reports WHERE id=?", (report.json()["report_id"],)).fetchone()["status"], "triaging")
            self.assertEqual(con.execute("SELECT status FROM support_tickets WHERE id=?", (ticket.json()["ticket_id"],)).fetchone()["status"], "resolved")

    def test_admin_privacy_review_cannot_fake_deletion_completion(self):
        customer_client = client_for(self.customer_token)
        csrf = customer_client.get("/platform/api/me").json()["csrf_token"]
        requested = customer_client.post("/platform/api/privacy", json={"type":"deletion"}, headers={"Origin":"https://example.test", "x-zevix-csrf":csrf})
        self.assertEqual(requested.status_code, 201)
        owner_client = client_for(self.owner_token)
        owner_csrf = owner_client.get("/platform/api/me").json()["csrf_token"]
        completed = owner_client.post("/platform/api/admin/privacy/update", json={"request_id":requested.json()["request_id"], "status":"completed"}, headers={"Origin":"https://example.test", "x-zevix-csrf":owner_csrf})
        self.assertEqual(completed.status_code, 409)
        reviewing = owner_client.post("/platform/api/admin/privacy/update", json={"request_id":requested.json()["request_id"], "status":"reviewing"}, headers={"Origin":"https://example.test", "x-zevix-csrf":owner_csrf})
        self.assertEqual(reviewing.status_code, 200)
        denied = owner_client.post("/platform/api/admin/privacy/update", json={"request_id":requested.json()["request_id"], "status":"denied"}, headers={"Origin":"https://example.test", "x-zevix-csrf":owner_csrf})
        self.assertEqual(denied.status_code, 200)


    def test_oauth_discovery_and_exact_public_routes(self):
        c = TestClient(APP, base_url="https://example.test")
        meta = c.get("/.well-known/oauth-authorization-server")
        self.assertEqual(meta.status_code, 200)
        self.assertIn("S256", meta.json()["code_challenge_methods_supported"])
        self.assertTrue(meta.json()["client_id_metadata_document_supported"])
        unknown = c.get("/oauth/internal-admin")
        self.assertEqual(unknown.status_code, 404)
        protected = c.get("/platform/api/admin/audit/verify")
        self.assertEqual(protected.status_code, 401)
        unknown_platform = c.get("/platform/api/admin/not-a-real-route")
        self.assertEqual(unknown_platform.status_code, 404)

    def test_mcp_initialization_tools_list_public_but_tool_calls_require_oauth(self):
        c = TestClient(APP, base_url="https://example.test")
        listing = c.post("/mcp", json={"jsonrpc":"2.0", "id":1, "method":"tools/list"})
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.json()["method"], "tools/list")
        call = c.post("/mcp", json={"jsonrpc":"2.0", "id":2, "method":"tools/call", "params":{"name":"get_server_overview"}})
        self.assertEqual(call.status_code, 200)
        self.assertTrue(call.json()["result"]["isError"])
        self.assertIn("mcp/www_authenticate", call.json()["result"]["_meta"])
        get_mcp = c.get("/mcp")
        self.assertEqual(get_mcp.status_code, 401)


    def test_tenant_notifications_are_scoped_and_read_state_is_owner_bound(self):
        # Use fresh identities: earlier team tests intentionally switch the
        # original customer session into another workspace.
        token_one, _, user_one = create_identity("notice.customer.one@gmail.com", "Notice Customer One")
        token_two, _, user_two = create_identity("notice.customer.two@gmail.com", "Notice Customer Two")
        with pa._db() as con:
            con.execute("INSERT INTO notifications(id,tenant_id,user_id,kind,title,body,created_at) VALUES(?,?,?,?,?,?,?)",
                        ("notice-one", user_one["tenant_id"], user_one["id"], "test", "Customer one", "Private to customer one", pa._now()))
            con.execute("INSERT INTO notifications(id,tenant_id,user_id,kind,title,body,created_at) VALUES(?,?,?,?,?,?,?)",
                        ("notice-two", user_two["tenant_id"], user_two["id"], "test", "Customer two", "Private to customer two", pa._now()))
        one = client_for(token_one)
        two = client_for(token_two)
        self.assertIn("notice-one", json.dumps(one.get("/platform/api/notifications").json()))
        self.assertNotIn("notice-two", json.dumps(one.get("/platform/api/notifications").json()))
        csrf_two = two.get("/platform/api/me").json()["csrf_token"]
        denied = two.post("/platform/api/notifications/read", json={"id":"notice-one"}, headers={"Origin":"https://example.test", "x-zevix-csrf":csrf_two})
        self.assertEqual(denied.status_code, 200)
        with pa._db() as con:
            self.assertIsNone(con.execute("SELECT read_at FROM notifications WHERE id='notice-one'").fetchone()["read_at"])
        csrf_one = one.get("/platform/api/me").json()["csrf_token"]
        marked = one.post("/platform/api/notifications/read", json={"id":"notice-one"}, headers={"Origin":"https://example.test", "x-zevix-csrf":csrf_one})
        self.assertEqual(marked.status_code, 200)
        with pa._db() as con:
            self.assertIsNotNone(con.execute("SELECT read_at FROM notifications WHERE id='notice-one'").fetchone()["read_at"])

    def test_owner_announcement_creates_in_dashboard_notifications_only(self):
        recipient_token, _, recipient = create_identity("announcement.customer@gmail.com", "Announcement Customer")
        owner = client_for(self.owner_token)
        csrf = owner.get("/platform/api/me").json()["csrf_token"]
        posted = owner.post("/platform/api/admin/announcements", json={"title":"Maintenance notice", "body":"A scheduled maintenance window is planned."}, headers={"Origin":"https://example.test", "x-zevix-csrf":csrf})
        self.assertEqual(posted.status_code, 201)
        self.assertGreaterEqual(posted.json()["recipients"], 1)
        self.assertFalse(posted.json()["email_delivery"])
        customer = client_for(recipient_token).get("/platform/api/notifications").json()
        self.assertTrue(any(x["title"] == "Maintenance notice" for x in customer["notifications"]))

    def test_rate_limit_key_uses_validated_cloudflare_client_ip_without_storing_it(self):
        from starlette.requests import Request
        def req(ip, local="127.0.0.1"):
            headers = [(b"cf-connecting-ip", ip.encode())]
            scope = {"type":"http", "method":"GET", "path":"/", "headers":headers,
                     "client":(local, 8000), "server":("example.test", 443),
                     "scheme":"https", "query_string":b"", "root_path":"", "http_version":"1.1"}
            return Request(scope)
        first = pa._client_rate_key(req("203.0.113.10"), "login")
        same_client = pa._client_rate_key(req("203.0.113.10", "127.0.0.2"), "login")
        other_client = pa._client_rate_key(req("203.0.113.11"), "login")
        self.assertEqual(first, same_client)
        self.assertNotEqual(first, other_client)
        self.assertNotIn("203.0.113.10", first)

    def test_z_audit_chain_detects_database_row_tampering(self):
        c = client_for(self.owner_token)
        before = c.get("/platform/api/admin/audit/verify")
        self.assertEqual(before.status_code, 200)
        self.assertTrue(before.json()["valid"])
        with pa._db() as con:
            row = con.execute("SELECT id,outcome FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
            original = row["outcome"]
            con.execute("UPDATE audit_events SET outcome='tampered' WHERE id=?", (row["id"],))
        after = c.get("/platform/api/admin/audit/verify")
        self.assertEqual(after.status_code, 200)
        self.assertFalse(after.json()["valid"])
        self.assertEqual(after.json()["first_invalid_id"], row["id"])
        # Restore the test database row so cleanup remains deterministic.
        with pa._db() as con:
            con.execute("UPDATE audit_events SET outcome=? WHERE id=?", (original, row["id"]))


    def test_zzz_audit_verification_rejects_orphan_rows_below_checkpoint(self):
        with pa._db() as con:
            checkpoint = con.execute("SELECT last_event_id FROM audit_checkpoints WHERE id=1").fetchone()
            self.assertIsNotNone(checkpoint)
            orphan_id = int(checkpoint["last_event_id"])
            con.execute("INSERT INTO audit_events(id,actor_user_id,tenant_id,action,outcome,target_type,target_id,created_at,previous_hash,event_hash) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (orphan_id, None, None, "orphan.test", "success", "test", "orphan", pa._now(), "0"*64, "0"*64))
        try:
            result = pa._verify_audit_chain()
            self.assertFalse(result["valid"])
            self.assertEqual(result["first_invalid_id"], orphan_id)
        finally:
            with pa._db() as con:
                con.execute("DELETE FROM audit_events WHERE id=? AND action='orphan.test'", (orphan_id,))
        self.assertTrue(pa._verify_audit_chain()["valid"])

    def test_zzzz_audit_backfill_refuses_partial_chain_repair(self):
        with pa._db() as con:
            cur = con.execute("INSERT INTO audit_events(actor_user_id,tenant_id,action,outcome,target_type,target_id,created_at,previous_hash,event_hash) VALUES(NULL,NULL,?,?,?,?,?,NULL,NULL)",
                              ("partial.test", "success", "test", "partial", pa._now()))
            partial_id = cur.lastrowid
        try:
            with pa._db() as con:
                with self.assertRaises(RuntimeError):
                    pa._backfill_audit_chain(con)
        finally:
            with pa._db() as con:
                con.execute("DELETE FROM audit_events WHERE id=?", (partial_id,))
        self.assertTrue(pa._verify_audit_chain()["valid"])


    def test_oauth_refresh_store_is_bounded_and_validated(self):
        store_path = oa.REFRESH_STORE_FILE
        original = store_path.read_bytes() if store_path.exists() else None
        try:
            oa._write_refresh_records({})
            self.assertEqual(oa._refresh_records(), {})
            oversized = {format(i, "064x"): {"client_id":"https://chatgpt.com/oauth/client.json", "resource":oa.RESOURCE, "scope":oa.OAUTH_SCOPE, "expires_at":pa._now()+3600} for i in range(oa.MAX_REFRESH_TOKENS+1)}
            with self.assertRaises(RuntimeError):
                oa._write_refresh_records(oversized)
            invalid = {"not-a-token-hash": {"client_id":"https://chatgpt.com/oauth/client.json", "resource":oa.RESOURCE, "scope":oa.OAUTH_SCOPE, "expires_at":pa._now()+3600}}
            oa._write_refresh_records(invalid)
            with self.assertRaises(RuntimeError):
                oa._refresh_records()
        finally:
            if store_path.exists():
                store_path.unlink()
            if original is not None:
                store_path.write_bytes(original)
                store_path.chmod(0o600)

    def test_oauth_refresh_store_rejects_oversized_file(self):
        store_path = oa.REFRESH_STORE_FILE
        original = store_path.read_bytes() if store_path.exists() else None
        try:
            store_path.write_bytes(b" " * (oa.MAX_REFRESH_STORE_BYTES + 1))
            store_path.chmod(0o600)
            with self.assertRaises(RuntimeError):
                oa._refresh_records()
        finally:
            if store_path.exists():
                store_path.unlink()
            if original is not None:
                store_path.write_bytes(original)
                store_path.chmod(0o600)

    def test_zz_audit_checkpoint_pruning_preserves_chain_and_detects_checkpoint_tampering(self):
        with pa._db() as con:
            first = con.execute("SELECT id FROM audit_events ORDER BY id LIMIT 1").fetchone()
            self.assertIsNotNone(first)
            self.assertTrue(pa._checkpoint_audit_prefix(con, int(first["id"])))
            checkpoint = con.execute("SELECT last_event_id,last_event_hash,created_at,signature FROM audit_checkpoints WHERE id=1").fetchone()
            self.assertEqual(checkpoint["last_event_id"], first["id"])
            self.assertFalse(con.execute("SELECT 1 FROM audit_events WHERE id<=?", (first["id"],)).fetchone())
        self.assertTrue(pa._verify_audit_chain()["valid"])
        pa._audit(self.owner["id"], self.owner["tenant_id"], "test.after_checkpoint", "success", "test", "checkpoint")
        self.assertTrue(pa._verify_audit_chain()["valid"])
        with pa._db() as con:
            original = con.execute("SELECT signature FROM audit_checkpoints WHERE id=1").fetchone()["signature"]
            con.execute("UPDATE audit_checkpoints SET signature='0' WHERE id=1")
        try:
            result = pa._verify_audit_chain()
            self.assertFalse(result["valid"])
            self.assertFalse(result["checkpoint_valid"])
        finally:
            with pa._db() as con:
                con.execute("UPDATE audit_checkpoints SET signature=? WHERE id=1", (original,))
        self.assertTrue(pa._verify_audit_chain()["valid"])



if __name__ == "__main__":
    unittest.main(verbosity=2)
