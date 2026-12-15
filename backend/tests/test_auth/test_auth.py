"""Dashboard sign-in (backend/app/auth.py, backend/app/auth_cli.py).

Each test builds its own app with create_app(require_auth=True, auth_dir=tmp_path): the suite-wide conftest turns
the sign-in off for the other API tests. No lifespan runs here, so no database is touched.
"""

import json
import re

import pytest
from fastapi.testclient import TestClient

from backend.app import auth_cli
from backend.app.auth import (
    COOKIE_NAME,
    FIRST_PASSWORD_FILE,
    LoginLimiter,
    OwnerStore,
    check_credentials,
    generate_password,
    make_session_token,
    read_session_token,
)
from backend.app.main import create_app

PASSWORD = "correct-horse-battery-9"


@pytest.fixture
def auth_dir(tmp_path):
    OwnerStore(tmp_path).save("owner", PASSWORD)
    return tmp_path


@pytest.fixture
def client(auth_dir):
    return TestClient(create_app(require_auth=True, auth_dir=str(auth_dir)))


def sign_in(client, username="owner", password=PASSWORD):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


# --- hashing and tokens ---------------------------------------------------------------------------------------

def test_password_is_stored_as_argon2id_hash_only(auth_dir):
    raw = (auth_dir / "owner.json").read_text(encoding="utf-8")
    data = json.loads(raw)
    assert data["password_hash"].startswith("$argon2id$")
    assert PASSWORD not in raw


def test_check_credentials(auth_dir):
    owner = OwnerStore(auth_dir).load()
    assert check_credentials(owner, "owner", PASSWORD)
    assert check_credentials(owner, " OWNER ", PASSWORD)  # the ID is not case-sensitive
    assert not check_credentials(owner, "owner", PASSWORD + "x")
    assert not check_credentials(owner, "someone", PASSWORD)


def test_session_token_rejects_tampering_expiry_and_old_password(auth_dir):
    store = OwnerStore(auth_dir)
    owner = store.load()
    token = make_session_token(owner, 3600, now=1_000_000)
    assert read_session_token(owner, token, now=1_000_100) == "owner"
    assert read_session_token(owner, token, now=1_003_600) is None  # expired
    body, sig = token.split(".")
    assert read_session_token(owner, body + "." + sig[:-2] + "AA", now=1_000_100) is None
    assert read_session_token(owner, "garbage", now=1_000_100) is None
    store.save("owner", "a-brand-new-password-1")
    assert read_session_token(store.load(), token, now=1_000_100) is None  # new password signs everyone out


def test_generated_password_shape():
    pw = generate_password()
    assert re.fullmatch(r"[a-z2-9]{5}(-[a-z2-9]{5}){3}", pw)
    assert not set(pw) & set("01ilo")
    assert generate_password() != pw


def test_store_refuses_short_password_and_empty_id(tmp_path):
    with pytest.raises(ValueError):
        OwnerStore(tmp_path).save("owner", "short")
    with pytest.raises(ValueError):
        OwnerStore(tmp_path).save("  ", PASSWORD)


# --- what is protected ----------------------------------------------------------------------------------------

def test_every_api_route_needs_a_session(client):
    # The OpenAPI schema lists every route with its methods (FastAPI keeps included routers nested in app.routes).
    paths = set()
    for path, operations in client.app.openapi()["paths"].items():
        if path.startswith("/api/") and path not in ("/api/v1/auth/login", "/api/v1/auth/logout"):
            for method in operations:
                paths.add((re.sub(r"\{[^}]+\}", "1", path), method.upper()))
    assert len(paths) > 80  # the whole v1 API (93 paths on 2026-12-04), not a handful
    for path, method in sorted(paths):
        res = client.request(method, path)
        assert res.status_code == 401, (method, path, res.status_code)
        assert res.json() == {"detail": "Sign in required"}


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/api/v1/does-not-exist", "/api"])
def test_docs_and_unknown_api_paths_need_a_session(client, path):
    assert client.get(path).status_code == 401


def test_health_stays_open(client):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "healthy"


# --- sign-in flow ---------------------------------------------------------------------------------------------

def test_sign_in_sets_httponly_cookie_and_opens_the_api(client):
    assert client.get("/api/v1/auth/me").status_code == 401
    res = sign_in(client)
    assert res.status_code == 200
    assert res.json() == {"username": "owner", "auth_required": True}
    cookie = res.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE_NAME}=")
    assert "HttpOnly" in cookie
    assert "samesite=lax" in cookie.lower()
    assert "Path=/" in cookie
    assert PASSWORD not in cookie
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["username"] == "owner"
    assert client.get("/openapi.json").status_code == 200


def test_wrong_password_and_wrong_id_are_refused(client):
    for body in ({"username": "owner", "password": "nope-nope-nope"}, {"username": "admin", "password": PASSWORD}):
        res = client.post("/api/v1/auth/login", json=body)
        assert res.status_code == 401
        assert res.json()["detail"] == "Wrong ID or password"
        assert "set-cookie" not in res.headers
    assert client.get("/api/v1/auth/me").status_code == 401


def test_forged_cookie_is_refused(client, tmp_path):
    other = OwnerStore(tmp_path / "other")
    forged = make_session_token(other.save("owner", PASSWORD), 3600)  # same ID, different secret
    client.cookies.set(COOKIE_NAME, forged)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_sign_out_clears_the_cookie(client):
    sign_in(client)
    assert client.get("/api/v1/auth/me").status_code == 200
    res = client.post("/api/v1/auth/logout")
    assert res.status_code == 200
    assert f'{COOKIE_NAME}=""' in res.headers["set-cookie"] or "Max-Age=0" in res.headers["set-cookie"]
    assert client.get("/api/v1/auth/me").status_code == 401


def test_new_password_signs_out_existing_sessions(client, auth_dir):
    sign_in(client)
    assert client.get("/api/v1/auth/me").status_code == 200
    OwnerStore(auth_dir).save("owner", "another-long-password-2")  # e.g. auth_cli set-password while running
    assert client.get("/api/v1/auth/me").status_code == 401
    assert sign_in(client, password="another-long-password-2").status_code == 200


def test_no_account_yet(tmp_path):
    client = TestClient(create_app(require_auth=True, auth_dir=str(tmp_path / "empty")))
    assert client.get("/api/v1/businesses").status_code == 401
    res = sign_in(client)
    assert res.status_code == 503
    assert "auth_cli init" in res.json()["detail"]


# --- wrong-guess limit ----------------------------------------------------------------------------------------

def test_wrong_guesses_are_rate_limited(client):
    for _ in range(5):
        assert sign_in(client, password="wrong-password-xx").status_code == 401
    res = sign_in(client)  # even the right password waits now
    assert res.status_code == 429
    assert int(res.headers["retry-after"]) > 0
    assert "Too many wrong attempts" in res.json()["detail"]


def test_limiter_window_reset_and_total_cap():
    limiter = LoginLimiter(window=900, per_client=3, total=5)
    for t in range(3):
        assert limiter.begin("a", 100.0 + t) == 0
    wait = limiter.begin("a", 103.0)
    assert 0 < wait <= 900
    assert limiter.begin("a", 100.0 + 900 + 1) == 0  # the first failure left the window
    # A success forgets the client's failures.
    limiter2 = LoginLimiter(window=900, per_client=3, total=50)
    limiter2.begin("b", 1.0)
    limiter2.begin("b", 2.0)
    started = 3.0
    assert limiter2.begin("b", started) == 0
    limiter2.succeeded("b", started)
    assert limiter2.begin("b", 4.0) == 0
    # The total cap stops guesses spread over many addresses.
    limiter3 = LoginLimiter(window=900, per_client=3, total=5)
    for i in range(5):
        assert limiter3.begin(f"ip{i}", 10.0 + i) == 0
    assert limiter3.begin("ip-new", 20.0) > 0


# --- command line ---------------------------------------------------------------------------------------------

def test_cli_init_writes_password_file_never_stdout(tmp_path, capsys):
    assert auth_cli.main(["--dir", str(tmp_path), "init"]) == 0
    out = capsys.readouterr().out
    text = (tmp_path / FIRST_PASSWORD_FILE).read_text(encoding="utf-8")
    password = re.search(r"Password: (\S+)", text).group(1)
    assert password not in out
    assert password not in (tmp_path / "owner.json").read_text(encoding="utf-8")
    owner = OwnerStore(tmp_path).load()
    assert owner.username == "owner" and check_credentials(owner, "owner", password)
    # A second init changes nothing.
    hash_before = owner.password_hash
    assert auth_cli.main(["--dir", str(tmp_path), "init"]) == 0
    assert OwnerStore(tmp_path).load().password_hash == hash_before


def test_cli_set_password_generate(tmp_path, capsys):
    auth_cli.main(["--dir", str(tmp_path), "init"])
    old = OwnerStore(tmp_path).load().password_hash
    assert auth_cli.main(["--dir", str(tmp_path), "set-password", "--generate"]) == 0
    assert OwnerStore(tmp_path).load().password_hash != old
    text = (tmp_path / FIRST_PASSWORD_FILE).read_text(encoding="utf-8")
    assert re.search(r"Password: (\S+)", text).group(1) not in capsys.readouterr().out


# --- built frontend -------------------------------------------------------------------------------------------

def test_frontend_files_are_served_without_a_session(auth_dir, tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>app</html>", encoding="utf-8")
    (dist / "assets" / "app-123.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside dist", encoding="utf-8")
    client = TestClient(create_app(require_auth=True, auth_dir=str(auth_dir), frontend_dist=str(dist)))
    assert client.get("/").text == "<html>app</html>"
    assert client.get("/assets/app-123.js").status_code == 200
    assert client.get("/some/page").text == "<html>app</html>"  # any other path is the page (hash routes)
    assert "outside dist" not in client.get("/..%2Fsecret.txt").text
    # The API is still closed, and an unknown API path is a JSON 404 once signed in, not the page.
    assert client.get("/api/v1/nope").status_code == 401
    sign_in(client)
    res = client.get("/api/v1/nope")
    assert res.status_code == 404 and res.json() == {"detail": "Not Found"}
