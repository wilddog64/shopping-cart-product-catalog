"""Who may change products: the four write routes need the catalog-admin role."""

import base64
import hashlib
import hmac
import json
import re
import time
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jose import jwk, jwt

from product_catalog import auth
from product_catalog.database import get_db
from product_catalog.main import app as real_app
from product_catalog.messaging import get_event_publisher
from product_catalog.routers import products

ISSUER = "http://keycloak.test/realms/shopping-cart"
PRODUCT = "/api/products/00000000-0000-0000-0000-000000000001"
WRITES = [
    ("POST", "/api/products", {"sku": "S-1", "name": "Mug", "price": "9.99", "category": "home"}),
    ("PATCH", PRODUCT, {"price": "0.01"}),
    ("DELETE", PRODUCT, None),
    ("POST", f"{PRODUCT}/inventory", {"quantity_change": 5, "reason": "test"}),
]
WRITE_NAMES = ["create", "update", "delete", "inventory"]


def pem(key: rsa.RSAPrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()


KEY = pem(rsa.generate_private_key(public_exponent=65537, key_size=2048))
OTHER_KEY = pem(rsa.generate_private_key(public_exponent=65537, key_size=2048))


def bearer(key: str = KEY, expires_in: int = 600, **claims: object) -> dict[str, str]:
    now = int(time.time())
    payload = {"sub": "u1", "iss": ISSUER, "iat": now, "exp": now + expires_in, **claims}
    token = jwt.encode(payload, key, algorithm="RS256", headers={"kid": "k1"})
    return {"Authorization": f"Bearer {token}"}


def public_key_forms() -> dict[str, bytes]:
    public = serialization.load_pem_private_key(KEY.encode(), None).public_key()
    encoding, form = serialization.Encoding, serialization.PublicFormat
    return {
        "PEM": public.public_bytes(encoding.PEM, form.SubjectPublicKeyInfo),
        "DER": public.public_bytes(encoding.DER, form.SubjectPublicKeyInfo),
        "PKCS1 PEM": public.public_bytes(encoding.PEM, form.PKCS1),
        "PKCS1 DER": public.public_bytes(encoding.DER, form.PKCS1),
    }


def unsigned_or_hmac(alg: str, secret: bytes) -> str:
    """A catalog-admin token made by hand, because a library may refuse to make it."""

    def part(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    now = int(time.time())
    claims = {"sub": "u1", "iss": ISSUER, "iat": now, "exp": now + 600, **realm("catalog-admin")}
    head = {"alg": alg, "typ": "JWT", "kid": "k1"}
    signed = ".".join(part(json.dumps(x).encode()) for x in (head, claims))
    mac = hmac.new(secret, signed.encode(), hashlib.sha256).digest() if alg == "HS256" else b""
    return f"{signed}.{part(mac)}"


def realm(*roles: str) -> dict[str, object]:
    return {"realm_access": {"roles": list(roles)}}


@pytest.fixture
def shop(monkeypatch):
    """The real product routes with real token checks. Only the database and the events are fakes."""

    def build(oauth2_enabled: bool = True):
        settings = SimpleNamespace(
            oauth2_enabled=oauth2_enabled,
            oauth2_issuer_uri=ISSUER,
            oauth2_client_id="product-catalog",
        )
        monkeypatch.setattr(auth, "get_settings", lambda: settings)
        oidc = auth.OIDCAuth()
        public = jwk.construct(KEY, "RS256").public_key().to_dict()
        oidc._jwks_cache = {"keys": [{**public, "kid": "k1"}]}

        db, events = MagicMock(), MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None
        app = FastAPI()
        app.include_router(products.router, prefix="/api/products")
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_event_publisher] = lambda: events
        app.dependency_overrides[auth.get_oidc_auth] = lambda: oidc
        return SimpleNamespace(client=TestClient(app), db=db, events=events)

    return build


def assert_refused(world, response, status: int) -> None:
    assert response.status_code == status, response.text
    assert world.db.mock_calls == []
    assert world.events.mock_calls == []


@pytest.mark.parametrize(("method", "path", "body"), WRITES, ids=WRITE_NAMES)
class TestWrites:
    def test_without_a_token(self, shop, method, path, body):
        world = shop()
        assert_refused(world, world.client.request(method, path, json=body), 401)

    @pytest.mark.parametrize(
        "claims",
        [
            {},
            realm("catalog-user"),
            realm("order-admin", "admin"),
            realm("platform-admin"),
            {"groups": ["/catalog-admins"]},
            {"groups": ["/platform-admins"]},
        ],
        ids=[
            "no role",
            "catalog-user",
            "other admins",
            "platform-admin",
            "catalog group",
            "platform group",
        ],
    )
    def test_without_the_role(self, shop, method, path, body, claims):
        world = shop()
        response = world.client.request(method, path, json=body, headers=bearer(**claims))
        assert_refused(world, response, 403)

    @pytest.mark.parametrize(
        "bad",
        [{"key": OTHER_KEY}, {"expires_in": -60}, {"iss": "http://other.test"}],
        ids=["wrong key", "expired", "wrong issuer"],
    )
    def test_with_a_bad_token(self, shop, method, path, body, bad):
        world = shop()
        headers = bearer(**bad, **realm("catalog-admin"))
        assert_refused(world, world.client.request(method, path, json=body, headers=headers), 401)

    @pytest.mark.parametrize(
        "headers", [{}, bearer(**realm("catalog-admin"))], ids=["no token", "token"]
    )
    def test_with_login_switched_off(self, shop, method, path, body, headers):
        """No login means no way to know who asks, so nobody may write."""
        world = shop(oauth2_enabled=False)
        assert_refused(world, world.client.request(method, path, json=body, headers=headers), 403)

    def test_with_the_role(self, shop, method, path, body):
        """The other side: the role opens the route, up to the database."""
        world = shop()
        if path == "/api/products":
            world.db.query.return_value.filter.return_value.first.return_value = object()
        response = world.client.request(
            method, path, json=body, headers=bearer(**realm("catalog-admin"))
        )
        assert response.status_code == (409 if path == "/api/products" else 404), response.text
        assert world.db.query.called


@pytest.mark.parametrize("oauth2_enabled", [True, False])
def test_reads_need_no_token(shop, oauth2_enabled):
    world = shop(oauth2_enabled)
    assert world.client.get(PRODUCT).status_code == 404
    assert world.client.get("/api/products/sku/S-1").status_code == 404


def test_each_writing_route_of_the_service_needs_the_role(shop, monkeypatch):
    """A write route added later without the check fails here. It asks the service, not FastAPI's route objects."""
    world = shop()
    monkeypatch.setattr(real_app, "dependency_overrides", world.client.app.dependency_overrides)
    monkeypatch.setattr(real_app, "openapi_schema", None)
    client = TestClient(real_app)
    writing = [
        (method.upper(), re.sub(r"\{[^}]*\}", str(UUID(int=1)), path))
        for path, methods in real_app.openapi()["paths"].items()
        for method in methods
        if method not in ("get", "head", "options")
    ]
    assert len(writing) == len(WRITES)
    for method, path in writing:
        assert_refused(world, client.request(method, path), 401)
        assert_refused(
            world, client.request(method, path, headers=bearer(**realm("catalog-user"))), 403
        )


@pytest.mark.parametrize("form", ["PEM", "DER", "PKCS1 PEM", "PKCS1 DER"])
def test_the_public_key_is_no_shared_secret(shop, form):
    """The key that checks tokens is public. A token signed with it as a password must not count."""
    world = shop()
    token = unsigned_or_hmac("HS256", public_key_forms()[form])
    for method, path, body in WRITES:
        response = world.client.request(
            method, path, json=body, headers={"Authorization": f"Bearer {token}"}
        )
        assert_refused(world, response, 401)


def test_a_token_without_a_signature(shop):
    world = shop()
    token = unsigned_or_hmac("none", b"")
    for method, path, body in WRITES:
        response = world.client.request(
            method, path, json=body, headers={"Authorization": f"Bearer {token}"}
        )
        assert_refused(world, response, 401)


def test_the_hand_made_token_is_well_formed():
    """Control for the two tests above: with its secret known, the token is valid."""
    secret = b"known to both sides"
    token = unsigned_or_hmac("HS256", secret)
    claims = jwt.decode(token, secret.decode(), algorithms=["HS256"], issuer=ISSUER)
    assert claims["realm_access"] == {"roles": ["catalog-admin"]}
