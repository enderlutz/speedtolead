"""A deactivated account is locked out everywhere, not only at the login page
(2026-12-22). Before this, a phone that was already logged in kept working:
the token lasted 7 days and /auth/refresh renewed it on every app load.
Synthetic users only."""
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bcrypt  # noqa: E402
import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.security import HTTPAuthorizationCredentials  # noqa: E402

from api import auth  # noqa: E402
from database import User  # noqa: E402


@pytest.fixture
def users(db, monkeypatch):
    class _NoClose:
        """Hand auth the test session; its close() must not end the session."""
        def __init__(self, s):
            self._s = s

        def __getattr__(self, name):
            return getattr(self._s, name)

        def close(self):
            pass

    monkeypatch.setattr(auth, "get_db", lambda: _NoClose(db))
    auth._disabled_cache.update(at=0.0, names=frozenset())
    for name in ("worker_on", "worker_off"):
        db.add(User(id=str(uuid.uuid4()), username=name, display_name=name,
                    password_hash=bcrypt.hashpw(b"pw-" + name.encode(), bcrypt.gensalt()).decode(),
                    role="worker", disabled=(name == "worker_off")))
    db.commit()
    yield db
    auth._disabled_cache.update(at=0.0, names=frozenset())


def _creds(db, username):
    u = db.query(User).filter(User.username == username).first()
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=auth.make_token(u, []))


def test_active_account_still_works(users):
    assert auth.get_current_user(_creds(users, "worker_on"))["sub"] == "worker_on"
    assert auth.get_current_user_optional(_creds(users, "worker_on"))["sub"] == "worker_on"


def test_disabled_account_already_logged_in_is_refused(users):
    creds = _creds(users, "worker_off")
    with pytest.raises(HTTPException) as e:
        auth.get_current_user(creds)
    assert e.value.status_code == 401
    assert auth.get_current_user_optional(creds) is None


def test_disabled_account_cannot_log_in(users):
    with pytest.raises(HTTPException) as e:
        auth.login(auth.LoginRequest(username="worker_off", password="pw-worker_off"))
    assert e.value.status_code == 403


def test_refresh_never_renews_a_disabled_account(users):
    with pytest.raises(HTTPException) as e:
        auth.refresh(user={"sub": "worker_off", "role": "worker"})
    assert e.value.status_code == 401


def test_turning_an_account_off_takes_effect_after_the_cache(users):
    creds = _creds(users, "worker_on")
    assert auth.get_current_user(creds)["sub"] == "worker_on"
    u = users.query(User).filter(User.username == "worker_on").first()
    u.disabled = True
    users.commit()
    auth._disabled_cache["at"] = 0.0  # the 30-second window has passed
    with pytest.raises(HTTPException):
        auth.get_current_user(creds)


# ── Login history (2026-12-22) ───────────────────────────────────────────

class _Req:
    def __init__(self, ua="Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Mobile Safari/604.1",
                 ip="203.0.113.7"):
        self.headers = {"user-agent": ua, "x-forwarded-for": f"{ip}, 10.0.0.1"}
        self.client = None


def _events(db, username=None):
    from database import LoginEvent
    q = db.query(LoginEvent)
    if username is not None:
        q = q.filter(LoginEvent.username == username)
    return q.order_by(LoginEvent.at.asc()).all()


def test_good_login_is_saved_with_device_and_no_password(users):
    auth.login(auth.LoginRequest(username="worker_on", password="pw-worker_on"), _Req())
    (e,) = _events(users, "worker_on")
    assert (e.kind, e.ok, e.ip, e.device) == ("login", True, "203.0.113.7", "iPhone · Safari")
    assert "pw-" not in (e.typed + e.user_agent + e.name)


def test_wrong_password_blocked_and_unknown_name_are_saved(users):
    for name, pw in (("worker_on", "nope"), ("worker_off", "pw-worker_off"), ("nobody", "x")):
        with pytest.raises(HTTPException):
            auth.login(auth.LoginRequest(username=name, password=pw), _Req())
    kinds = {(e.username, e.kind, e.ok) for e in _events(users)}
    assert kinds == {("worker_on", "wrong_password", False), ("worker_off", "blocked", False),
                     ("", "unknown_user", False)}
    assert [e.typed for e in _events(users) if e.kind == "unknown_user"] == ["nobody"]


def test_app_open_is_saved_once_per_ten_minutes(users):
    for _ in range(3):
        auth.refresh(_Req(), user={"sub": "worker_on", "role": "worker"})
    assert [e.kind for e in _events(users, "worker_on")] == ["app_open"]


def test_a_logging_problem_never_stops_a_login(users, monkeypatch):
    def boom(**_):
        raise RuntimeError("history table unavailable")
    monkeypatch.setattr(auth, "LoginEvent", boom)
    out = auth.login(auth.LoginRequest(username="worker_on", password="pw-worker_on"), _Req())
    assert out["user"]["username"] == "worker_on"


def test_history_list_is_admin_only_and_last_login_shows(users, monkeypatch):
    from api import permissions as perms
    monkeypatch.setattr(perms, "get_db", auth.get_db)
    users.add(User(id=str(uuid.uuid4()), username="boss", display_name="Boss", role="admin",
                   password_hash=bcrypt.hashpw(b"pw-boss", bcrypt.gensalt()).decode()))
    users.commit()
    auth.login(auth.LoginRequest(username="worker_on", password="pw-worker_on"), _Req())
    out = perms.login_history(username="worker_on", limit=50, user={"sub": "boss", "role": "admin"})
    assert [e["kind"] for e in out["events"]] == ["login"]
    with pytest.raises(HTTPException):
        perms.login_history(user={"sub": "worker_on", "role": "worker"})
    u = users.query(User).filter(User.username == "worker_on").first()
    row = perms._user_row(users, u)
    assert row["last_login_at"] and row["disabled"] is False
