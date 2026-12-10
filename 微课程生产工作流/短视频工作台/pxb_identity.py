"""Persist verified 培训宝 identities and Studio's own sessions."""
from contextlib import closing, contextmanager
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from secrets import token_urlsafe
import sqlite3
from time import time
from uuid import uuid4


LOGIN_EXPIRED = "登录已过期，请重新使用培训宝登录。"
LOGIN_WINDOW_SECONDS = 600


class LoginError(ValueError):
    """An actionable login failure safe to show in the browser."""


class TenantActivationRequired(LoginError):
    """The enterprise workspace needs its first administrator sign-in."""


def identifier(value):
    if type(value) not in (str, int):
        return None
    value = str(value).strip()
    if value.isascii() and value.isdecimal() and len(value) <= 30:
        return value.lstrip("0") or None
    return None


def text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def digest(token):
    return sha256(token.encode()).hexdigest()


def workspace(root, tenant, user):
    return root / "accounts" / tenant / user


class IdentityStore:
    def __init__(self, root):
        self.root = Path(root)
        directory = self.root / ".auth"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / "pxb.sqlite3"
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tenants (
                    id TEXT PRIMARY KEY,
                    issuer TEXT NOT NULL,
                    company_id TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    UNIQUE (issuer, company_id)
                );
                CREATE TABLE IF NOT EXISTS identities (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL REFERENCES tenants(id),
                    issuer TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    student_id TEXT,
                    last_login INTEGER NOT NULL,
                    UNIQUE (issuer, subject),
                    UNIQUE (tenant_id, student_id),
                    UNIQUE (tenant_id, id)
                );
                CREATE TABLE IF NOT EXISTS members (
                    tenant_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    email TEXT,
                    phone TEXT,
                    employee_no TEXT,
                    org_id TEXT,
                    student_id TEXT,
                    role TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    is_owner INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (tenant_id, user_id),
                    FOREIGN KEY (tenant_id, user_id) REFERENCES identities(tenant_id, id)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_tenant_owner
                    ON members(tenant_id) WHERE is_owner = 1;
                CREATE TABLE IF NOT EXISTS login_states (
                    state_hash TEXT PRIMARY KEY,
                    browser_hash TEXT NOT NULL,
                    verifier TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    entrance TEXT NOT NULL,
                    next_path TEXT NOT NULL,
                    expires INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES identities(id),
                    csrf_hash TEXT NOT NULL,
                    entrance TEXT NOT NULL,
                    expires INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS session_browsers (
                    token_hash TEXT PRIMARY KEY REFERENCES sessions(token_hash) ON DELETE CASCADE,
                    browser_hash TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_by_browser ON session_browsers(browser_hash);
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @contextmanager
    def transaction(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def remember_login(self, state, browser, verifier, nonce, entrance, next_path):
        now = int(time())
        with self.transaction() as db:
            db.execute("DELETE FROM login_states WHERE expires <= ?", (now,))
            db.execute("INSERT INTO login_states VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (digest(state), digest(browser), verifier, nonce, entrance, next_path, now + LOGIN_WINDOW_SECONDS))

    def claim_login(self, state, browser):
        if not state or not browser:
            raise LoginError(LOGIN_EXPIRED)
        key = digest(state)
        with self.transaction() as db:
            row = db.execute("SELECT * FROM login_states WHERE state_hash = ?", (key,)).fetchone()
            if (not row or not row["verifier"] or row["expires"] <= time()
                    or not compare_digest(row["browser_hash"], digest(browser))):
                raise LoginError(LOGIN_EXPIRED)
            # Claim the proof once and keep the row cancellable during token exchange.
            db.execute("UPDATE login_states SET verifier = '' WHERE state_hash = ?", (key,))
            return row

    def sign_in(self, issuer, claims, entrance, ttl, *, login_flow=None):
        subject = claims.get("sub")
        company = identifier(claims.get("pxb_root_company_id"))
        if not isinstance(subject, str) or not subject.strip() or len(subject) > 500 or not company:
            raise LoginError("培训宝未返回有效的企业或账号标识，请确认该账号属于培训宝企业。")
        student = identifier(claims.get("pxb_student_id"))
        company_name = text(claims.get("pxb_company_name"), 200)
        name = text(claims.get("name"), 160)
        role = {"super_manager": "admin", "admin": "admin", "super_admin": "admin",
                "company_admin": "admin", "grade_manager": "manager"}.get(text(claims.get("pxb_role"), 40), "student")
        now = int(time())
        token, csrf = token_urlsafe(32), token_urlsafe(32)
        with self.transaction() as db:
            if login_flow is not None:
                consumed = db.execute("DELETE FROM login_states WHERE state_hash = ? AND verifier = '' AND expires > ?",
                                      (login_flow["state_hash"], now))
                if consumed.rowcount != 1:
                    raise LoginError(LOGIN_EXPIRED)
            identity = db.execute("SELECT * FROM identities WHERE issuer = ? AND subject = ?",
                                  (issuer, subject)).fetchone()
            tenant = db.execute("SELECT id FROM tenants WHERE issuer = ? AND company_id = ?",
                                (issuer, company)).fetchone()
            if identity and (not tenant or identity["tenant_id"] != tenant["id"]):
                raise LoginError("培训宝账号与已登记的企业归属不一致。")
            if not tenant:
                if entrance not in ("platform", "admin") or role not in ("admin", "manager"):
                    raise TenantActivationRequired(
                        "这个企业还没开通 Studio。请由培训宝企业超管或分管从管理端登录一次。"
                        "如果培训宝已登录其他账号，请先切换账号，或在无痕窗口打开 Studio。"
                    )
                tenant_id = uuid4().hex
                db.execute("INSERT INTO tenants VALUES (?, ?, ?, ?)", (tenant_id, issuer, company, company_name))
            else:
                tenant_id = tenant["id"]
                if company_name:
                    db.execute("UPDATE tenants SET name = ? WHERE id = ?", (company_name, tenant_id))
            if student:
                same_student = db.execute("SELECT id FROM identities WHERE tenant_id = ? AND student_id = ?",
                                          (tenant_id, student)).fetchone()
                if same_student and (not identity or same_student["id"] != identity["id"]):
                    raise LoginError("该学员已与另一个培训宝账号绑定。")
            if identity and student and identity["student_id"] not in (None, student):
                raise LoginError("该培训宝账号已绑定其他学员。")
            if identity:
                user_id = identity["id"]
                db.execute("UPDATE identities SET student_id = coalesce(student_id, ?), last_login = ? WHERE id = ?",
                           (student, now, user_id))
            else:
                user_id = uuid4().hex
                db.execute("INSERT INTO identities VALUES (?, ?, ?, ?, ?, ?)",
                           (user_id, tenant_id, issuer, subject, student, now))

            member = db.execute("SELECT * FROM members WHERE tenant_id = ? AND user_id = ?",
                                (tenant_id, user_id)).fetchone()
            if member and not member["active"]:
                raise LoginError("此工作台账号已停用，请联系企业管理员。")
            local_role = member["role"] if member else ("student" if entrance == "learner" else role)
            if entrance == "admin" and local_role == "student":
                raise LoginError("此账号请使用学员入口登录。")
            can_own = entrance != "learner" and local_role == "admin" and role == "admin"
            owner_exists = db.execute("SELECT 1 FROM members WHERE tenant_id = ? AND is_owner = 1",
                                      (tenant_id,)).fetchone()
            owner = int(bool(can_own and not owner_exists))
            profile = (text(claims.get("email"), 254) or None, text(claims.get("phone_number"), 80) or None,
                       text(claims.get("pxb_id_no"), 100) or None, identifier(claims.get("pxb_org_id")), student)
            if member:
                db.execute("""
                    UPDATE members SET name = coalesce(?, name), email = coalesce(?, email),
                        phone = coalesce(?, phone), employee_no = coalesce(?, employee_no),
                        org_id = coalesce(?, org_id), student_id = coalesce(student_id, ?),
                        is_owner = max(is_owner, ?)
                    WHERE tenant_id = ? AND user_id = ?
                """, (name or None, *profile, owner, tenant_id, user_id))
            else:
                db.execute("""
                    INSERT INTO members (tenant_id, user_id, name, email, phone, employee_no,
                                         org_id, student_id, role, is_owner)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (tenant_id, user_id, name or subject, *profile, local_role, owner))
            db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
            token_hash = digest(token)
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
                       (token_hash, user_id, digest(csrf), entrance, now + ttl))
            if login_flow is not None:
                db.execute("INSERT INTO session_browsers VALUES (?, ?)", (token_hash, login_flow["browser_hash"]))
        return token, csrf

    def session(self, token, issuer):
        if not token:
            return None
        with closing(self.connect()) as db:
            return db.execute("""
                SELECT m.user_id, m.tenant_id, m.name,
                       CASE WHEN s.entrance = 'learner' THEN 'student' ELSE m.role END AS role,
                       t.name AS tenant_name, s.csrf_hash
                FROM sessions s
                JOIN identities i ON i.id = s.user_id
                JOIN members m ON m.tenant_id = i.tenant_id AND m.user_id = i.id
                JOIN tenants t ON t.id = m.tenant_id
                WHERE s.token_hash = ? AND s.expires > ? AND i.issuer = ? AND m.active = 1
            """, (digest(token), int(time()), issuer)).fetchone()

    def sign_out(self, token, browser=None):
        with self.transaction() as db:
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (digest(token),))
            if browser:
                browser_hash = digest(browser)
                db.execute("DELETE FROM login_states WHERE browser_hash = ?", (browser_hash,))
                db.execute("""DELETE FROM sessions WHERE token_hash IN (
                    SELECT token_hash FROM session_browsers WHERE browser_hash = ?
                )""", (browser_hash,))

    def members(self, tenant):
        with closing(self.connect()) as db:
            rows = db.execute("""
                SELECT user_id, name, role, active, is_owner FROM members
                WHERE tenant_id = ? ORDER BY is_owner DESC, name, user_id
            """, (tenant,))
            return [dict(row) for row in rows]
