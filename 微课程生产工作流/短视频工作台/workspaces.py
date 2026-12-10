"""Team membership and editing permissions backed by verified Studio accounts."""
from contextlib import closing
import re
from time import time
from uuid import uuid4


PERSONAL = {"id": "", "name": "我的工作区", "role": "owner", "can_edit": True}
ROLES = {"admin", "editor", "reviewer"}
LEASE_SECONDS = 180


class Forbidden(ValueError):
    """The account is signed in but cannot perform this operation."""


def error(message="你没有访问这个团队工作区的权限"):
    return Forbidden(message)


class Workspaces:
    def __init__(self, identity):
        self.identity = identity
        with closing(identity.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS studio_teams (
                    id TEXT PRIMARY KEY, tenant TEXT NOT NULL REFERENCES tenants(id),
                    name TEXT NOT NULL, owner TEXT NOT NULL, created INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS studio_team_members (
                    team TEXT NOT NULL REFERENCES studio_teams(id), user TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('admin', 'editor', 'reviewer')),
                    librarian INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(team, user)
                );
                CREATE TABLE IF NOT EXISTS studio_team_invites (
                    id TEXT PRIMARY KEY, team TEXT NOT NULL REFERENCES studio_teams(id),
                    user TEXT NOT NULL, role TEXT NOT NULL, sender TEXT NOT NULL, created INTEGER NOT NULL,
                    UNIQUE(team, user)
                );
                CREATE TABLE IF NOT EXISTS studio_editors (
                    team TEXT NOT NULL, video TEXT NOT NULL, user TEXT NOT NULL, expires INTEGER NOT NULL,
                    PRIMARY KEY(team, video),
                    FOREIGN KEY(team, user) REFERENCES studio_team_members(team, user) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS studio_team_members_user ON studio_team_members(user);
                CREATE INDEX IF NOT EXISTS studio_team_invites_user ON studio_team_invites(user);
            """)

    def path(self, account, team):
        return self.identity.root / "teams" / account["tenant_id"] / team

    @staticmethod
    def _member(db, team, account):
        if not isinstance(team, str) or not re.fullmatch(r"[a-f0-9]{32}", team):
            raise error()
        row = db.execute("""
            SELECT t.id, t.name, t.owner, m.role, m.librarian
            FROM studio_teams t
            JOIN studio_team_members m ON m.team=t.id
            JOIN members p ON p.user_id=m.user AND p.tenant_id=t.tenant
            WHERE t.id=? AND t.tenant=? AND m.user=? AND p.active=1
        """, (team, account["tenant_id"], account["user_id"])).fetchone()
        if not row:
            raise error()
        return {**dict(row), "can_edit": row["role"] != "reviewer",
                "can_review_assets": row["role"] == "admin" or bool(row["librarian"])}

    def access(self, team, account):
        with closing(self.identity.connect()) as db:
            return self._member(db, team, account)

    def teams(self, account):
        with closing(self.identity.connect()) as db:
            rows = db.execute("""
                SELECT t.id, t.name, m.role FROM studio_teams t
                JOIN studio_team_members m ON m.team=t.id
                WHERE t.tenant=? AND m.user=? ORDER BY t.created, t.id
            """, (account["tenant_id"], account["user_id"]))
            return [dict(row) for row in rows]

    def create(self, account, name):
        if not isinstance(name, str) or not 0 < len(name.strip()) <= 80:
            raise ValueError("请填写团队名称，最多 80 个字")
        team, name = uuid4().hex, name.strip()
        with self.identity.transaction() as db:
            db.execute("INSERT INTO studio_teams VALUES (?, ?, ?, ?, ?)",
                       (team, account["tenant_id"], name, account["user_id"], int(time())))
            db.execute("INSERT INTO studio_team_members VALUES (?, ?, 'admin', 1)", (team, account["user_id"]))
        return {"id": team, "name": name}

    def _admin(self, db, team, account):
        membership = self._member(db, team, account)
        if membership["role"] != "admin":
            raise error("只有团队管理员可以邀请成员和管理角色")
        return membership

    def members(self, team, account, *, search=None):
        with closing(self.identity.connect()) as db:
            membership = self._member(db, team, account)
            members = [dict(row) for row in db.execute("""
                SELECT p.user_id AS id, p.name, m.role, m.librarian, p.org_id
                FROM studio_team_members m
                JOIN members p ON p.user_id=m.user AND p.tenant_id=?
                WHERE m.team=? AND p.active=1 ORDER BY p.name, p.user_id
            """, (account["tenant_id"], team))]
            if search is None:
                pending = []
                if membership["role"] == "admin":
                    pending = [dict(row) for row in db.execute("""
                        SELECT i.id, p.name, i.role FROM studio_team_invites i
                        JOIN members p ON p.user_id=i.user AND p.tenant_id=?
                        WHERE i.team=? AND p.active=1 ORDER BY i.created DESC
                    """, (account["tenant_id"], team))]
                return {"members": members, "pending": pending}
            self._admin(db, team, account)
            search = search.strip()[:80]
            rows = db.execute("""
                SELECT p.user_id AS id, p.name, p.org_id
                FROM members p WHERE p.tenant_id=? AND p.active=1
                  AND (instr(lower(p.name), lower(?)) > 0 OR p.org_id=?)
                  AND NOT EXISTS(SELECT 1 FROM studio_team_members m WHERE m.team=? AND m.user=p.user_id)
                  AND NOT EXISTS(SELECT 1 FROM studio_team_invites i WHERE i.team=? AND i.user=p.user_id)
                ORDER BY CASE WHEN instr(lower(p.name), lower(?)) = 1 THEN 0 ELSE 1 END, p.name, p.user_id
                LIMIT 60
            """, (account["tenant_id"], search, search, team, team, search))
            return {"members": [dict(row) for row in rows], "source": "已登录 Studio 的企业成员"}

    def invite(self, team, account, user, role):
        if role not in ROLES:
            raise ValueError("请选择团队角色")
        with self.identity.transaction() as db:
            self._admin(db, team, account)
            target = db.execute("SELECT name FROM members WHERE tenant_id=? AND user_id=? AND active=1",
                                (account["tenant_id"], user)).fetchone()
            if not target:
                raise error("请选择本企业已登录 Studio 的成员")
            if db.execute("SELECT 1 FROM studio_team_members WHERE team=? AND user=?", (team, user)).fetchone():
                raise ValueError("这位同事已加入团队")
            db.execute("""
                INSERT INTO studio_team_invites VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(team, user) DO UPDATE SET role=excluded.role
            """, (uuid4().hex, team, user, role, account["user_id"], int(time())))
        return {"name": target["name"]}

    def invitations(self, account):
        with closing(self.identity.connect()) as db:
            return [dict(row) for row in db.execute("""
                SELECT i.id, t.id AS team, t.name, i.role, p.name AS sender
                FROM studio_team_invites i JOIN studio_teams t ON t.id=i.team
                JOIN members p ON p.tenant_id=t.tenant AND p.user_id=i.sender
                WHERE i.user=? AND t.tenant=? ORDER BY i.created DESC
            """, (account["user_id"], account["tenant_id"]))]

    def answer(self, account, invitation, accept):
        with self.identity.transaction() as db:
            row = db.execute("""
                SELECT i.team, i.role FROM studio_team_invites i JOIN studio_teams t ON t.id=i.team
                WHERE i.id=? AND i.user=? AND t.tenant=?
            """, (invitation, account["user_id"], account["tenant_id"])).fetchone()
            if not row:
                raise error("这条邀请已处理或被撤回")
            if accept:
                db.execute("INSERT OR IGNORE INTO studio_team_members VALUES (?, ?, ?, 0)",
                           (row["team"], account["user_id"], row["role"]))
            db.execute("DELETE FROM studio_team_invites WHERE id=?", (invitation,))
            return {"team": row["team"]} if accept else {}

    def revoke_invite(self, team, account, invitation):
        with self.identity.transaction() as db:
            self._admin(db, team, account)
            db.execute("DELETE FROM studio_team_invites WHERE id=? AND team=?", (invitation, team))

    def change_member(self, team, account, user, role, librarian=False):
        if role not in ROLES and role != "remove":
            raise ValueError("请选择有效的角色")
        with self.identity.transaction() as db:
            membership = self._admin(db, team, account)
            if user == membership["owner"]:
                raise ValueError("团队创建者负责团队管理")
            if role == "remove":
                db.execute("DELETE FROM studio_team_members WHERE team=? AND user=?", (team, user))
            else:
                db.execute("UPDATE studio_team_members SET role=?, librarian=? WHERE team=? AND user=?",
                           (role, int(librarian), team, user))
                if role == "reviewer":
                    db.execute("DELETE FROM studio_editors WHERE team=? AND user=?", (team, user))

    def _editor(self, db, team, video, tenant):
        return db.execute("""
            SELECT e.user AS id, p.name FROM studio_editors e
            JOIN studio_team_members m ON m.team=e.team AND m.user=e.user
            JOIN members p ON p.tenant_id=? AND p.user_id=e.user
            WHERE e.team=? AND e.video=? AND e.expires>? AND m.role<>'reviewer' AND p.active=1
        """, (tenant, team, video, int(time()))).fetchone()

    def editor(self, team, video, account):
        with closing(self.identity.connect()) as db:
            self._member(db, team, account)
            row = self._editor(db, team, video, account["tenant_id"])
            return dict(row) if row else None

    def claim(self, team, video, account, target=None, *, release=False):
        with self.identity.transaction() as db:
            membership = self._member(db, team, account)
            if not membership["can_edit"]:
                raise error("你的角色可以审阅，请由团队编辑者保存修改")
            owner = self._editor(db, team, video, account["tenant_id"])
            user = account["user_id"]
            if owner and owner["id"] != user and not ((target or release) and membership["role"] == "admin"):
                raise error(f'{owner["name"]}正在编辑，请等对方交接后再修改')
            if release:
                db.execute("DELETE FROM studio_editors WHERE team=? AND video=?", (team, video))
                return None
            if target:
                other = self._member(db, team, {**dict(account), "user_id": target})
                if not other["can_edit"]:
                    raise error("请选择拥有编辑权限的成员")
                user = target
            db.execute("""
                INSERT INTO studio_editors VALUES (?, ?, ?, ?)
                ON CONFLICT(team, video) DO UPDATE SET user=excluded.user, expires=excluded.expires
            """, (team, video, user, int(time()) + LEASE_SECONDS))
            return dict(self._editor(db, team, video, account["tenant_id"]))
