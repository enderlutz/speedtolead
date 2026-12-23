"""Reply ingestion from the dedicated HOA mailbox (Phase 2B, 2026-12-21).

Provider-neutral: a MailboxSource returns new messages after a cursor.
Sources (Phase 3, 2026-12-22), chosen by HOA_REPLY_SOURCE, default none:
  gmail_api  Google Workspace, scope gmail.readonly only, through a service
             account with domain-wide delegation to ONE mailbox (recommended:
             the credential itself cannot send, delete or change mail).
  imap       any IMAP mailbox over TLS, opened read-only (EXAMINE + PEEK:
             nothing is marked read, moved or deleted). Note the credential
             (an app password) can do more than this code does.
Bulko's "hosted replies" and IMAP reply tracking are for its campaigns and
connected SMTP accounts, not the SMTP relay we use, so replies come to OUR
Reply-To mailbox and are read here.

Matching, in order:
  1. thread: In-Reply-To / References contains a Message-ID we saved;
     sender is that contact (or the same business domain) -> matched;
     sender from another domain -> "ambiguous": still stops that contact's
     sequence (safer) and asks a person.
  2. sender: no thread headers, but the From address is a known contact.
  3. otherwise unmatched: kept as metadata only (no body), no action.
Every matched reply - out-of-office, negative and referral included - stops
all pending steps for that contact before anyone triages it. An opt-out
wording suppresses globally. Nothing re-enrolls anyone.

Freshness: each successful poll stamps `inbound_last_ok`. If polling fails
or falls behind, sending stops (see inbound_fresh()) instead of assuming
there were no replies.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr

from hoa_models import HoaContact, HoaInboundMessage, HoaOutreachEvent, HoaWorkerState
from services.hoa_eligibility import audit, now_iso

FRESH_MINUTES = 30
CURSOR = "inbound_cursor"
LAST_OK = "inbound_last_ok"
_MSGID = re.compile(r"<[^<>\s]+>")
_OPT_OUT = re.compile(r"\b(unsubscribe|remove me|take me off|stop emailing|do not (email|contact)|don'?t (email|contact)|"
                      r"opt[- ]?out|no more emails)\b|^\s*stop\s*$", re.I | re.M)
_OOO_SUBJ = re.compile(r"(out of (the )?office|automatic reply|auto[- ]?reply|autoreply|away from my desk|on vacation)", re.I)


_DSN_FROM = re.compile(r"^(mailer-daemon|postmaster|mail-daemon)@", re.I)


class DisabledMailbox:
    name = "none"
    configured = False

    def fetch(self, cursor: str) -> tuple[list[dict], str]:  # pragma: no cover
        raise RuntimeError("no HOA reply mailbox is configured")


def _state(db, name: str) -> HoaWorkerState:
    row = db.get(HoaWorkerState, name)
    if row is None:
        row = HoaWorkerState(name=name, value="", updated_at=now_iso())
        db.add(row)
        db.flush()
    return row


def mark_fresh(db, at: datetime | None = None) -> None:
    _state(db, LAST_OK).value = (at or datetime.now(timezone.utc)).isoformat()
    db.commit()


def inbound_fresh(db, now: datetime | None = None) -> bool:
    row = db.get(HoaWorkerState, LAST_OK)
    if row is None or not row.value:
        return False
    try:
        last = datetime.fromisoformat(row.value)
    except ValueError:
        return False
    return (now or datetime.now(timezone.utc)) - last <= timedelta(minutes=FRESH_MINUTES)


def classify(msg: dict) -> str:
    h = {k.lower(): str(v) for k, v in (msg.get("headers") or {}).items()}
    sender = parseaddr(msg.get("from") or "")[1]
    if _DSN_FROM.match(sender) or "report-type=delivery-status" in h.get("content-type", "").lower():
        return "bounce_soft"          # a bounce notice sent to Reply-To: stops, a person checks, no suppression
    auto = h.get("auto-submitted", "").lower()
    if (auto and auto != "no") or "x-autoreply" in h or "x-autorespond" in h or h.get("precedence", "").lower() in ("auto_reply",):
        return "out_of_office"
    if _OOO_SUBJ.search(msg.get("subject") or ""):
        return "out_of_office"
    body = (msg.get("body") or "")[:4000]
    first = "\n".join(ln for ln in body.splitlines() if not ln.startswith(">"))[:1500]
    if _OPT_OUT.search(first) or _OPT_OUT.search(msg.get("subject") or ""):
        return "opt_out"
    return "reply"


def _thread_ids(msg: dict) -> list[str]:
    h = {k.lower(): str(v) for k, v in (msg.get("headers") or {}).items()}
    return _MSGID.findall(h.get("in-reply-to", "") + " " + h.get("references", ""))


def match(db, msg: dict) -> tuple[str, HoaContact | None, HoaOutreachEvent | None]:
    sender = parseaddr(msg.get("from") or "")[1].strip().lower()
    ids = _thread_ids(msg)
    ev = db.query(HoaOutreachEvent).filter(HoaOutreachEvent.mime_message_id.in_(ids)).first() if ids else None
    if ev is not None:
        c = db.get(HoaContact, ev.contact_id)
        if c is not None and c.email_norm and sender:
            if sender == c.email_norm:
                return "thread", c, ev
            if sender.split("@")[-1] == c.email_norm.split("@")[-1]:
                return "thread", c, ev          # a colleague at the same company answering the thread
        return "ambiguous", c, ev
    c = db.query(HoaContact).filter(HoaContact.email_norm == sender).first() if sender else None
    if c is not None:
        return "sender", c, None
    return "unmatched", None, None


def ingest(db, source, *, now: datetime | None = None) -> dict:
    """Read new mail after the saved cursor. Any error = not fresh; the
    cursor only moves after every message in the page was processed."""
    from services import hoa_outreach as ho
    now = now or datetime.now(timezone.utc)
    if not getattr(source, "configured", False):
        return {"ran": False, "why": "no reply mailbox configured"}
    cur = _state(db, CURSOR)
    try:
        msgs, next_cursor = source.fetch(cur.value or "")
    except Exception as e:  # noqa: BLE001 - stale ingestion pauses sending via inbound_fresh()
        audit(db, "system", "inbound_poll_failed", "", error=type(e).__name__)
        db.commit()
        return {"ran": False, "why": f"poll failed: {type(e).__name__}"}
    out = {"ran": True, "new": 0, "duplicate": 0, "matched": 0, "ambiguous": 0, "unmatched": 0, "own": 0}
    own = own_addresses(db)
    for m in msgs:
        mid = str(m.get("id") or (m.get("headers") or {}).get("Message-ID") or "")[:300]
        if not mid:
            continue
        if db.get(HoaInboundMessage, mid) is not None:
            out["duplicate"] += 1
            continue
        if parseaddr(m.get("from") or "")[1].strip().lower() in own:
            # Our own mail in the box (Alan answering from hoa@, a copy in
            # All Mail): never treated as the contact's reply.
            db.add(HoaInboundMessage(id=mid, source=getattr(source, "name", ""), received_at=str(m.get("date") or now.isoformat()),
                                     from_norm=parseaddr(m.get("from") or "")[1].lower()[:254], matched_contact_id="",
                                     matched_event_id="", match="own", classified_as="own", snippet="", processed_at=now_iso()))
            db.commit()
            out["own"] += 1
            continue
        how, c, ev = match(db, m)
        kind = classify(m) if c is not None else "unmatched"
        row = HoaInboundMessage(id=mid, source=getattr(source, "name", ""), received_at=str(m.get("date") or now.isoformat()),
                                from_norm=parseaddr(m.get("from") or "")[1].lower()[:254], matched_contact_id=c.id if c else "",
                                matched_event_id=ev.id if ev else "", match=how, classified_as=kind,
                                snippet=((m.get("body") or "")[:500] if c is not None else ""), processed_at=now_iso())
        db.add(row)
        db.commit()
        out["new"] += 1
        if c is None:
            out["unmatched"] += 1
            continue
        out["ambiguous" if how == "ambiguous" else "matched"] += 1
        detail = ("Reply on our thread from a different address: a person checks who it is. " if how == "ambiguous" else "") + \
                 (m.get("subject") or "")[:200]
        ho.record_inbound(db, c.email, kind, detail=detail,
                          provider_message_id=(ev.provider_message_id or "") if ev else "", at=now, by="mailbox")
        if kind == "opt_out":
            from services.hoa_unsubscribe import opt_out
            opt_out(db, contact=c, via="reply")
    cur.value, cur.updated_at = next_cursor or cur.value, now_iso()
    _state(db, LAST_OK).value = now.isoformat()
    db.commit()
    return out


def own_addresses(db) -> set[str]:
    import os

    from services import hoa_outreach as ho
    ident = ho.identity(db)
    out = {(ident.get("from_email") or "").lower(), (ident.get("reply_to_email") or "").lower()}
    out |= {a.strip().lower() for a in (os.environ.get("HOA_REPLY_OWN_ADDRESSES") or "").split(",")}
    return {a for a in out if "@" in a}


# ── Real mailbox sources (read-only) ─────────────────────────────────────

_KEEP_HEADERS = ("Message-ID", "In-Reply-To", "References", "Auto-Submitted", "X-Autoreply", "X-Autorespond",
                 "Precedence", "Content-Type")


def parse_raw(raw: bytes, fallback_id: str) -> dict:
    """RFC 822 bytes -> the dict ingest() reads. Body: plain text first."""
    import email
    from email import policy
    m = email.message_from_bytes(raw, policy=policy.default)
    body = ""
    try:
        part = m.get_body(preferencelist=("plain", "html"))
        if part is not None:
            body = part.get_content()
            if part.get_content_type() == "text/html":
                body = re.sub(r"<[^>]+>", " ", body)
    except Exception:  # noqa: BLE001 - odd MIME: headers still match the thread
        body = ""
    headers = {k: str(m.get(k)) for k in _KEEP_HEADERS if m.get(k) is not None}
    return {"id": str(m.get("Message-ID") or fallback_id).strip()[:300], "from": str(m.get("From") or ""),
            "subject": str(m.get("Subject") or ""), "date": str(m.get("Date") or ""), "headers": headers,
            "body": (body or "")[:20000]}


class ImapMailbox:
    """Read-only IMAP over TLS. Cursor = "<UIDVALIDITY>:<last UID>"."""
    name = "imap"

    def __init__(self, *, host: str, port: int, username: str, password: str, folder: str = "INBOX",
                 page: int = 50, imap_factory=None):
        self.host, self.port, self.folder, self.page = host, int(port or 993), folder or "INBOX", page
        self._user, self._pw, self._factory = username, password, imap_factory
        self.configured = bool(host and username and password)

    def _open(self):
        import imaplib
        import ssl
        if self._factory is not None:
            return self._factory(self)
        return imaplib.IMAP4_SSL(self.host, self.port, ssl_context=ssl.create_default_context(), timeout=30)

    def fetch(self, cursor: str) -> tuple[list[dict], str]:
        conn = self._open()
        try:
            conn.login(self._user, self._pw)
            folder = self.folder if self.folder.startswith('"') else f'"{self.folder}"'
            typ, _ = conn.select(folder, readonly=True)          # EXAMINE: never changes the mailbox
            if typ != "OK":
                raise RuntimeError("cannot open folder")
            uv = ""
            r = conn.response("UIDVALIDITY")[1]
            if r and r[0]:
                uv = (r[0].decode() if isinstance(r[0], bytes) else str(r[0])).strip()
            cur_uv, _, last = (cursor or "").partition(":")
            last_uid = int(last) if cur_uv == uv and last.isdigit() else 0
            typ, data = conn.uid("SEARCH", None, f"UID {last_uid + 1}:*")
            if typ != "OK":
                raise RuntimeError("search failed")
            uids = sorted(u for u in (int(x) for x in (data[0] or b"").split()) if u > last_uid)[: self.page]
            out = []
            for u in uids:
                typ, d = conn.uid("FETCH", str(u), "(BODY.PEEK[])")   # PEEK: stays unread
                if typ != "OK" or not d or not isinstance(d[0], tuple):
                    raise RuntimeError("fetch failed")
                out.append(parse_raw(d[0][1], f"imap:{uv}:{u}"))
            return out, f"{uv}:{uids[-1] if uids else last_uid}"
        finally:
            try:
                conn.logout()
            except Exception:  # noqa: BLE001
                pass


class GmailApiMailbox:
    """Google Workspace, gmail.readonly via a service account with
    domain-wide delegation to one user. Cursor = newest internalDate (ms)."""
    name = "gmail_api"
    SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    API = "https://gmail.googleapis.com/gmail/v1/users/me"

    def __init__(self, *, service_account_json: str, user: str, page: int = 50, http=None):
        import json
        try:
            self._sa = json.loads(service_account_json) if service_account_json else {}
        except ValueError:
            self._sa = {}
        self.user, self.page, self._http = user, page, http
        self.configured = bool(self._sa.get("client_email") and self._sa.get("private_key") and user)

    def _token(self, client) -> str:
        import time

        from jose import jwt
        now = int(time.time())
        assertion = jwt.encode({"iss": self._sa["client_email"], "sub": self.user, "scope": self.SCOPE,
                                "aud": self.TOKEN_URL, "iat": now, "exp": now + 600},
                               self._sa["private_key"], algorithm="RS256")
        r = client.post(self.TOKEN_URL, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                              "assertion": assertion})
        if r.status_code != 200:
            raise RuntimeError(f"token refused ({r.status_code})")
        tok = r.json()
        if self.SCOPE not in str(tok.get("scope", self.SCOPE)).split():
            raise RuntimeError("token is not gmail.readonly")
        return tok["access_token"]

    def fetch(self, cursor: str) -> tuple[list[dict], str]:
        import base64

        import httpx
        last_ms = int(cursor) if (cursor or "").isdigit() else 0
        with httpx.Client(transport=self._http, timeout=20) as client:
            auth = {"Authorization": f"Bearer {self._token(client)}"}
            q = f"after:{max(0, last_ms // 1000 - 60)}" if last_ms else "newer_than:7d"
            ids, token = [], None
            while len(ids) < 500:
                r = client.get(f"{self.API}/messages", headers=auth,
                               params={k: v for k, v in {"q": q, "maxResults": 100, "pageToken": token}.items() if v})
                if r.status_code != 200:
                    raise RuntimeError(f"list failed ({r.status_code})")
                d = r.json()
                ids += [m["id"] for m in d.get("messages") or []]
                token = d.get("nextPageToken")
                if not token:
                    break
            got = []
            for gid in ids:
                r = client.get(f"{self.API}/messages/{gid}", headers=auth, params={"format": "raw"})
                if r.status_code != 200:
                    raise RuntimeError(f"get failed ({r.status_code})")
                d = r.json()
                ms = int(d.get("internalDate") or 0)
                if ms <= last_ms:
                    continue
                got.append((ms, d))
            got.sort(key=lambda x: x[0])
            got = got[: self.page]
            out = [parse_raw(base64.urlsafe_b64decode(d["raw"] + "=" * (-len(d["raw"]) % 4)), f"gmail:{d['id']}")
                   for _, d in got]
            return out, str(got[-1][0] if got else last_ms)


class GmailOAuthMailbox(GmailApiMailbox):
    """Phase 4 (2026-12-22): gmail.readonly through an OAuth refresh token that
    the HOA mailbox user granted to an Internal OAuth client. Unlike domain-wide
    delegation, the token can only ever read the one mailbox that signed in.
    Refuses to read if the token is broader than gmail.readonly or belongs to a
    different address than HOA_REPLY_GMAIL_USER."""
    name = "gmail_oauth"

    def __init__(self, *, client_id: str, client_secret: str, refresh_token: str, user: str,
                 page: int = 50, http=None):
        self._cid, self._csec, self._rt = client_id, client_secret, refresh_token
        self.user, self.page, self._http = (user or "").strip().lower(), page, http
        self.configured = bool(client_id and client_secret and refresh_token and self.user)

    def _token(self, client) -> str:
        r = client.post(self.TOKEN_URL, data={"grant_type": "refresh_token", "client_id": self._cid,
                                              "client_secret": self._csec, "refresh_token": self._rt})
        if r.status_code != 200:
            raise RuntimeError(f"token refused ({r.status_code})")
        tok = r.json()
        scopes = set(str(tok.get("scope", "")).split())
        if scopes != {self.SCOPE}:
            raise RuntimeError("token must be gmail.readonly only")
        access = tok["access_token"]
        p = client.get(f"{self.API}/profile", headers={"Authorization": f"Bearer {access}"})
        if p.status_code != 200:
            raise RuntimeError(f"profile check failed ({p.status_code})")
        if (p.json().get("emailAddress") or "").strip().lower() != self.user:
            raise RuntimeError("token belongs to a different mailbox than HOA_REPLY_GMAIL_USER")
        return access


def mailbox_from_env():
    """The configured reply source, or DisabledMailbox. Names only, no values."""
    from services.hoa_transport import env
    kind = env("HOA_REPLY_SOURCE").lower()
    if kind == "gmail_oauth":
        mb = GmailOAuthMailbox(client_id=env("HOA_REPLY_OAUTH_CLIENT_ID"),
                               client_secret=env("HOA_REPLY_OAUTH_CLIENT_SECRET"),
                               refresh_token=env("HOA_REPLY_OAUTH_REFRESH_TOKEN"),
                               user=env("HOA_REPLY_GMAIL_USER"))
    elif kind == "gmail_api":
        mb = GmailApiMailbox(service_account_json=env("HOA_REPLY_GMAIL_SERVICE_ACCOUNT_JSON"),
                             user=env("HOA_REPLY_GMAIL_USER"))
    elif kind == "imap":
        mb = ImapMailbox(host=env("HOA_REPLY_IMAP_HOST"), port=int(env("HOA_REPLY_IMAP_PORT") or 993),
                         username=env("HOA_REPLY_IMAP_USERNAME"), password=env("HOA_REPLY_IMAP_PASSWORD"),
                         folder=env("HOA_REPLY_IMAP_FOLDER") or "INBOX")
    else:
        return DisabledMailbox()
    return mb if mb.configured else DisabledMailbox()
