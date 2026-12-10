"""Exercise the Studio login and account boundary through the HTTP handlers."""
from base64 import urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, RLock
from time import time
import unittest
from urllib.parse import parse_qs, urlencode, urlsplit
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from media_jobs import AccountMediaJobs, MediaJobs
import model as m
import pxb_auth as pxb
from pxb_identity import LoginError, workspace
import production as flow
import server
from test_startup import run_service


ISSUER = "https://dev.91pxb.com"
ORIGIN = "https://studio.example.test"
SETTINGS = {
    "STUDIO_AUTH_MODE": "pxb_oidc",
    "STUDIO_PUBLIC_ORIGIN": ORIGIN,
    "PXB_OIDC_ISSUER": ISSUER,
    "PXB_OIDC_DISCOVERY_URL": ISSUER + "/oidc-metadata",
    "PXB_OIDC_CLIENT_ID": "studio-test-platform",
    "PXB_OIDC_CLIENT_SECRET": "fake-test-secret",
}


def student(subject, company="100", member="501", role="student", **profile):
    return {"sub": subject, "pxb_root_company_id": company, "pxb_student_id": member,
            "pxb_role": role, **profile}


class OidcTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key()))
        cls.jwk.update(kid="test-rsa", use="sig", alg="RS256")

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory)
        self.enterContext(patch.object(m, "DATA", self.root))
        self.enterContext(patch.dict(os.environ, SETTINGS, clear=True))
        self.service = server.StudioServer(("127.0.0.1", 0), server.StudioHandler)
        self.port = self.enterContext(run_service(self.service))

    def request(self, path, method="GET", *, body=None, cookies=None, csrf=None, headers=None):
        request_headers = {"Host": urlsplit(ORIGIN).netloc, **(headers or {})}
        if cookies:
            request_headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in cookies.items())
        if csrf:
            request_headers["X-Studio-CSRF"] = csrf
        if method == "POST":
            request_headers.setdefault("Origin", ORIGIN)
        if isinstance(body, dict):
            body = json.dumps(body).encode()
            request_headers["Content-Type"] = "application/json"
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=4)) as connection:
            connection.request(method, path, body, request_headers)
            response = connection.getresponse()
            return response.status, response.headers, response.read()

    def token(self, nonce, **override):
        claims = {"iss": ISSUER + "/", "aud": SETTINGS["PXB_OIDC_CLIENT_ID"],
                  "exp": int(time()) + 60, "sub": "pxb.owner", "nonce": nonce, **override}
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "test-rsa"})

    def login(self, claims, entrance="platform"):
        token, csrf = self.service.auth.store.sign_in(ISSUER, claims, entrance, 60)
        return {pxb.SESSION_COOKIE: token, pxb.CSRF_COOKIE: csrf}, csrf

    def test_oidc_callback_uses_pkce_and_creates_a_revocable_session(self):
        starts = {name: ISSUER + "/" + name for name in pxb.ENDPOINTS}
        info = student("pxb.owner", role="super_manager", name="测试管理员")
        status, headers, _ = self.request("/")
        self.assertEqual(status, 302)
        self.assertTrue(headers["Location"].startswith(ORIGIN + "/login?"))
        self.assertEqual(self.request("/api/workspace")[0], 401)
        self.assertEqual(self.request("/api/health")[0], 200)
        self.assertIn("使用培训宝登录", self.request("/login")[2].decode())
        seen = {}

        def provider(url, *, form=None, token=None):
            if url == SETTINGS["PXB_OIDC_DISCOVERY_URL"]:
                return {"issuer": ISSUER + "/", **starts}
            if url == starts["token_endpoint"]:
                challenge = urlsafe_b64encode(sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
                self.assertEqual(challenge, seen["code_challenge"][0])
                self.assertEqual(form["redirect_uri"], ORIGIN + pxb.CALLBACK)
                self.assertEqual(form["client_secret"], SETTINGS["PXB_OIDC_CLIENT_SECRET"])
                return {"id_token": self.token(seen["nonce"][0], auth_time=int(time())), "access_token": "test-access"}
            if url == starts["jwks_uri"]:
                return {"keys": [self.jwk]}
            self.assertEqual((url, token), (starts["userinfo_endpoint"], "test-access"))
            return info

        with patch.object(self.service.auth.provider, "request", side_effect=provider):
            status, headers, _ = self.request(pxb.LOGIN + "?next=%2Feditor")
            self.assertEqual(status, 302)
            self.assertEqual(urlsplit(headers["Location"]).netloc, urlsplit(ISSUER).netloc)
            seen.update(parse_qs(urlsplit(headers["Location"]).query))
            self.assertEqual(seen["code_challenge_method"], ["S256"])
            self.assertEqual(seen["prompt"], ["login"])
            self.assertEqual(seen["max_age"], ["0"])
            self.assertNotIn("client_secret", headers["Location"])
            first_cookie = SimpleCookie(headers["Set-Cookie"])
            sent = {pxb.BROWSER_COOKIE: first_cookie[pxb.BROWSER_COOKIE].value}
            callback = pxb.CALLBACK + "?" + urlencode({"state": seen["state"][0], "code": "test-code"})
            self.assertEqual(self.request(callback)[0], 400)
            status, headers, _ = self.request(callback, cookies=sent)
            self.assertEqual(status, 302)
            self.assertEqual(headers["Location"], ORIGIN + "/editor")
            returned = SimpleCookie()
            for header in headers.get_all("Set-Cookie"):
                returned.load(header)
            self.assertTrue(returned[pxb.SESSION_COOKIE]["secure"])
            self.assertTrue(returned[pxb.SESSION_COOKIE]["httponly"])
            self.assertFalse(returned[pxb.CSRF_COOKIE]["httponly"])
            session = {key: morsel.value for key, morsel in returned.items()}
            csrf = session[pxb.CSRF_COOKIE]
            self.assertEqual(self.request(callback, cookies=sent)[0], 400)
        self.assertEqual(self.request("/api/workspace", cookies=session)[0], 200)
        self.assertEqual(self.request("/api/auth/logout", "POST", body={}, cookies=session)[0], 403)
        self.assertEqual(self.request("/api/auth/logout", "POST", body={}, cookies=session, csrf=csrf)[0], 200)
        self.assertEqual(self.request("/api/workspace", cookies=session)[0], 401)

    def begin_login(self, cookies=None):
        status, headers, _ = self.request(pxb.LOGIN + "?entry=platform", cookies=cookies)
        self.assertEqual(status, 302)
        target = urlsplit(headers["Location"])
        self.assertEqual(target.netloc, urlsplit(ISSUER).netloc)
        browser = SimpleCookie(headers["Set-Cookie"])[pxb.BROWSER_COOKIE].value
        return parse_qs(target.query), {**(cookies or {}), pxb.BROWSER_COOKIE: browser}

    def finish_login(self, parameters, cookies):
        callback = urlencode({"state": parameters["state"][0], "code": "test-code"})
        return self.request(pxb.CALLBACK + "?" + callback, cookies=cookies)

    def test_logout_returns_to_studio_and_cancels_the_previous_browser_authorizations(self):
        claims = student("owner", role="super_manager")
        session, csrf = self.login(claims)
        provider = self.service.auth.provider
        with patch.object(provider, "metadata", return_value={"authorization_endpoint": ISSUER + "/authorize"}) as metadata, \
                patch.object(provider, "claims", return_value=claims) as exchange:
            completed, browser = self.begin_login(session)
            status, headers, _ = self.finish_login(completed, browser)
            self.assertEqual(status, 302)
            callback_cookie = SimpleCookie(headers["Set-Cookie"])[pxb.SESSION_COOKIE].value
            pending, browser = self.begin_login(browser)

            status, headers, _ = self.request("/api/auth/logout", "POST", body={}, cookies=browser, csrf=csrf)
            self.assertEqual(status, 200)
            self.assertIsNone(headers.get("Location"))
            cleared = SimpleCookie()
            for value in headers.get_all("Set-Cookie"):
                cleared.load(value)
            self.assertEqual(set(cleared), {pxb.SESSION_COOKIE, pxb.CSRF_COOKIE, pxb.BROWSER_COOKIE})
            self.assertTrue(all(cookie["max-age"] == "0" and not cookie["domain"] for cookie in cleared.values()))
            self.assertEqual(self.request("/api/workspace", cookies={pxb.SESSION_COOKIE: callback_cookie})[0], 401)
            self.assertEqual(self.finish_login(pending, browser)[0], 400)
            status, headers, body = self.request("/login")
            self.assertEqual(status, 200)
            self.assertIsNone(headers.get("Location"))
            self.assertIn("使用培训宝登录", body.decode())
            self.assertEqual(metadata.call_count, 2)
            exchange.assert_called_once()

            fresh, new_browser = self.begin_login()
            self.assertEqual(fresh["prompt"], ["login"])
            for parameter in ("state", "nonce", "code_challenge"):
                self.assertNotEqual(pending[parameter], fresh[parameter])
            self.assertNotEqual(browser[pxb.BROWSER_COOKIE], new_browser[pxb.BROWSER_COOKIE])
            self.assertEqual(self.finish_login(fresh, new_browser)[0], 302)

    def test_logout_cancels_an_authorization_already_waiting_for_token_exchange(self):
        claims = student("owner", role="super_manager")
        session, csrf = self.login(claims)
        provider = self.service.auth.provider
        exchange_started, exchange_may_finish = Event(), Event()

        def exchange(*args):
            exchange_started.set()
            self.assertTrue(exchange_may_finish.wait(6))
            return claims

        with patch.object(provider, "metadata", return_value={"authorization_endpoint": ISSUER + "/authorize"}), \
                patch.object(provider, "claims", side_effect=exchange), ThreadPoolExecutor(max_workers=1) as worker:
            pending, browser = self.begin_login(session)
            callback = worker.submit(self.finish_login, pending, browser)
            try:
                self.assertTrue(exchange_started.wait(3))
                self.assertEqual(self.request("/api/auth/logout", "POST", body={}, cookies=browser, csrf=csrf)[0], 200)
            finally:
                exchange_may_finish.set()
            self.assertEqual(callback.result(timeout=3)[0], 400)

    def test_logout_in_an_expired_tab_is_local_and_idempotent(self):
        auth = self.service.auth
        expired, csrf = auth.store.sign_in(ISSUER, student("owner", role="super_manager"), "platform", -1)
        provider = auth.provider
        cookies = {pxb.SESSION_COOKIE:expired, pxb.CSRF_COOKIE:csrf, "training_site_session":"preserved"}
        with patch.object(provider, "metadata", return_value={"authorization_endpoint": ISSUER + "/authorize"}):
            old, cookies = self.begin_login(cookies)
            self.assertEqual(self.request("/api/auth/logout", "POST", body={}, cookies=cookies,
                                          headers={"Origin": ISSUER})[0], 403)
            status, headers, _ = self.request("/api/auth/logout", "POST", body={}, cookies=cookies)
            self.assertEqual(status,200)
            self.assertEqual(headers["Cache-Control"],"no-store")
            self.assertIsNone(headers.get("Location"))
            cleared = SimpleCookie()
            for value in headers.get_all("Set-Cookie"):
                cleared.load(value)
            self.assertEqual(set(cleared),{pxb.SESSION_COOKIE,pxb.CSRF_COOKIE,pxb.BROWSER_COOKIE})
            self.assertTrue(all(not cookie["domain"] for cookie in cleared.values()))
            self.assertEqual(self.finish_login(old,cookies)[0],400)
            self.assertEqual(self.request("/api/auth/logout", "POST", body={})[0],200)
            new,_ = self.begin_login()
            self.assertEqual(new["prompt"],["login"])
            self.assertEqual(new["max_age"],["0"])
            self.assertNotEqual(old["state"],new["state"])

    def test_previous_training_login_cannot_complete_a_fresh_studio_request(self):
        provider = self.service.auth.provider
        endpoints = {name: ISSUER + "/" + name for name in pxb.ENDPOINTS}
        with patch.object(provider,"metadata",return_value=endpoints), patch.object(
                provider,"cached",return_value={"keys":[self.jwk]}), patch.object(provider,"request") as request:
            parameters,cookies = self.begin_login()
            request.return_value = {"id_token":self.token(parameters["nonce"][0],auth_time=int(time())-3600),
                                    "access_token":"test-access"}
            status, headers, page = self.finish_login(parameters,cookies)
        self.assertEqual(status,400)
        self.assertIn("请在培训宝登录页面重新认证",page.decode())
        self.assertIsNone(headers.get("Set-Cookie"))
        request.assert_called_once()

    def test_oidc_requests_identify_studio(self):
        provider = self.service.auth.provider
        endpoints = {name: ISSUER + "/" + name for name in pxb.ENDPOINTS}
        replies = [
            {"issuer": ISSUER, **endpoints},
            {"id_token": self.token("nonce"), "access_token": "test-access"},
            {"keys": [self.jwk]},
            {"sub": "pxb.owner"},
        ]
        with patch.object(pxb, "build_opener") as build_opener:
            open_request = build_opener.return_value.open
            response = open_request.return_value.__enter__.return_value
            response.read.side_effect = [json.dumps(reply).encode() for reply in replies]
            provider.claims(
                {"nonce": "nonce", "verifier": "test-verifier"},
                provider.settings.clients["platform"],
                "test-code",
            )

        urls = [SETTINGS["PXB_OIDC_DISCOVERY_URL"], endpoints["token_endpoint"],
                endpoints["jwks_uri"], endpoints["userinfo_endpoint"]]
        requests = [call.args[0] for call in open_request.call_args_list]
        user_agent = "TaokeStudio-OIDC/2026.12.09.1 (+https://vibe-course.91pxb.com)"
        self.assertEqual([(req.full_url, req.get_header("User-agent")) for req in requests],
                         [(url, user_agent) for url in urls])

    def test_unopened_company_retries_through_configured_admin_entry(self):
        auth = self.service.auth
        platform = auth.settings.clients["platform"]

        def complete(entrance, claims):
            location, cookie = auth.begin({}, "/", entrance)
            state = parse_qs(urlsplit(location).query)["state"][0]
            browser = SimpleCookie(cookie)[pxb.BROWSER_COOKIE].value
            callback = pxb.CALLBACK + "?" + urlencode({"state": state, "code": "test-code"})
            with patch.object(auth.provider, "claims", return_value=claims):
                return self.request(callback, cookies={pxb.BROWSER_COOKIE: browser})

        with patch.object(auth.provider, "metadata", return_value={"authorization_endpoint": ISSUER + "/authorize"}):
            status, headers, body = complete("platform", student("member", member="502"))
            self.assertEqual(status, 403)
            self.assertIsNone(headers.get("Set-Cookie"))
            self.assertIn("entry=platform", body.decode())
            platform_manager = student("other-manager", company="200", role="grade_manager")
            self.assertEqual(complete("platform", platform_manager)[0], 302)

            with patch.dict(auth.settings.clients, {"admin": platform, "learner": platform}, clear=True):
                manager = student("manager", member="503", role="grade_manager")
                owner = student("owner", role="super_manager")
                status, headers, body = complete("learner", manager)
                self.assertEqual(status, 403)
                self.assertIsNone(headers.get("Set-Cookie"))
                self.assertIn("通过管理端开通企业", body.decode())
                self.assertIn("超管或分管", body.decode())
                self.assertIn("entry=admin", body.decode())
                self.assertNotIn("entry=learner", body.decode())
                status, headers, _ = complete("admin", manager)
                self.assertEqual((status, headers["Location"]), (302, ORIGIN + "/"))
                cookie = SimpleCookie(headers["Set-Cookie"])[pxb.SESSION_COOKIE].value
                account = auth.store.session(cookie, ISSUER)
                self.assertEqual(account["role"], "manager")
                tenant = account["tenant_id"]
                self.assertEqual([member["is_owner"] for member in auth.store.members(tenant)], [0])
                self.assertEqual(complete("learner", student("member", member="502"))[0], 302)
                self.assertEqual(complete("admin", owner)[0], 302)
                self.assertEqual({member["role"]: member["is_owner"] for member in auth.store.members(tenant)},
                                 {"admin": 1, "manager": 0, "student": 0})

    def test_id_token_validation_and_userinfo_consistency(self):
        config = self.service.auth.settings
        provider = self.service.auth.provider
        client = config.clients["platform"]
        endpoints = {name: ISSUER + "/" + name for name in pxb.ENDPOINTS}
        with patch.object(provider, "cached", return_value={"keys": [self.jwk]}):
            self.assertEqual(provider.verify_id(self.token("test"), endpoints, client, "test")["sub"], "pxb.owner")
            for invalid in (self.token("wrong"), self.token("test", aud="other"), self.token("test", iss="https://else.test"),
                            self.token("test", exp=int(time()) - 10)):
                with self.assertRaises(LoginError):
                    provider.verify_id(invalid, endpoints, client, "test")
            with patch.object(provider, "metadata", return_value=endpoints), patch.object(
                    provider, "request", side_effect=[
                        {"access_token": "a", "id_token": self.token("test")}, {"sub": "pxb.different"},
                    ]):
                with self.assertRaises(LoginError):
                    provider.claims({"verifier": "test", "nonce": "test"}, client, "code")

    def test_private_projects_assets_templates_and_exports(self):
        owner, csrf = self.login(student("owner-a", role="super_manager"))
        other, other_csrf = self.login(student("student-a", member="502"))
        external, _ = self.login(student("owner-b", company="200", role="super_manager"))
        created = self.request("/api/new", "POST", body={"name": "私密工程", "ratio": "16:9"}, cookies=owner, csrf=csrf)
        self.assertEqual(created[0], 200, created[2])
        video = json.loads(created[2])["id"]
        upload = self.request("/api/upload?name=private.png", "POST", body=b"\x89PNG\r\n\x1a\nprivate-test",
                              cookies=owner, csrf=csrf)
        self.assertEqual(upload[0], 200, upload[2])
        asset = json.loads(upload[2])["url"]
        account = self.service.auth.store.session(owner[pxb.SESSION_COOKIE], ISSUER)
        root = workspace(self.root, account["tenant_id"], account["user_id"])
        job = "abc123456789abcd"
        export = root / "exports" / job
        m.save_json(export / "job.json", {"status": "done"})
        (export / "video.mp4").write_bytes(b"private-export")
        with m.use_account_data(root):
            template = flow.save_template(flow.DEFAULT, "Owner template", m.default_project(m.asset_index()),
                                          m.asset_index())["id"]
        private_paths = (f"/api/state?project={video}", asset, f"/api/template-cover?id={template}",
                         f"/api/export/{job}", f"/preview/{job}.mp4", f"/export/{job}/video.mp4")
        for path in private_paths:
            self.assertEqual(self.request(path, cookies=owner)[0], 200, path)
            for peer in (other, external):
                self.assertEqual(self.request(path, cookies=peer)[0], 404, path)
            self.assertEqual(self.request(path)[0], 401, path)
        self.assertEqual(self.request("/api/workspace", cookies=other, csrf=csrf)[0], 401)
        forged = self.request("/api/save", "POST", body={"id": video, "project": {}}, cookies=other, csrf=other_csrf)
        self.assertEqual(forged[0], 400)
        self.assertIn("文件或项目", self.request(f"/api/production?id={video}", cookies=other)[2].decode())
        self.assertEqual(self.request("/api/auth/members", cookies=other)[0], 403)
        self.assertEqual(len(json.loads(self.request("/api/auth/members", cookies=owner)[2])["members"]), 2)
        self.assertEqual(len(json.loads(self.request("/api/auth/members", cookies=external)[2])["members"]), 1)

    def test_team_collaboration_through_http(self):
        owner, owner_csrf = self.login(student("owner-team", role="super_manager", name="陈佳"))
        editor, editor_csrf = self.login(student("editor-team", member="502", name="林晓"))
        viewer, viewer_csrf = self.login(student("viewer-team", member="503", name="周然"))
        other, _ = self.login(student("another-tenant", company="200", role="super_manager", name="林外部"))

        def get(path, credentials=owner, code=200):
            status, _, body = self.request(path, cookies=credentials)
            self.assertEqual(status, code, (path, body))
            return json.loads(body)

        def post(path, values, credentials=owner, csrf=owner_csrf, code=200):
            status, _, body = self.request(path, "POST", body=values, cookies=credentials, csrf=csrf)
            self.assertEqual(status, code, (path, body))
            return json.loads(body)

        team = post("/api/team-new", {"name": "课程制作"})["id"]
        scoped = "?space=" + team
        profile = get("/api/workspace", editor)["account"]
        viewer_id = get("/api/workspace", viewer)["account"]["id"]
        members = get(f"/api/team-members?team={team}&q=")["members"]
        self.assertEqual({row["name"] for row in members}, {"林晓", "周然"})
        surname = urlencode({"team": team, "q": "林"})
        self.assertEqual([row["name"] for row in get("/api/team-members?" + surname)["members"]], ["林晓"])
        outsider_id = get("/api/workspace", other)["account"]["id"]
        post("/api/team-invite", {"team": team, "user": outsider_id, "role": "editor"}, code=403)
        get("/api/workspace"+scoped, editor, 403)
        get("/api/workspace"+scoped, other, 403)
        for user, role, cookies, csrf in ((profile["id"], "editor", editor, editor_csrf),
                                          (viewer_id, "reviewer", viewer, viewer_csrf)):
            post("/api/team-invite", {"team": team, "user": user, "role": role})
            invite = get("/api/teams", cookies)["invitations"][0]["id"]
            post("/api/team-answer", {"id": invite, "accept": True}, cookies, csrf)

        project = post("/api/new"+scoped, {"name": "同题制作", "ratio": "16:9"})
        video = project["id"]
        get("/api/state?project="+video, editor, 404)
        get("/api/state"+scoped+"&project="+video, viewer)
        post("/api/edit-control"+scoped, {"id": video})
        post("/api/edit-control"+scoped, {"id": video}, editor, editor_csrf, 403)
        post("/api/chat-note"+scoped, {"id": video, "request_id": "note-678", "text": "字幕这里需要审阅",
                                      "start": .5, "end": 1.0}, viewer, viewer_csrf)
        written = get("/api/production"+scoped+"&id="+video, editor)["state"]["messages"][0]
        self.assertEqual((written["author"], written["scope"]["end"]), ("周然", 1.0))
        post("/api/edit-control"+scoped, {"id": video, "target": profile["id"]})
        draft = post("/api/new", {"name": "个人项目", "ratio": "16:9"}, editor, editor_csrf)
        details = get("/api/project-copy?id="+draft["id"], editor)
        team_copy = post("/api/project-copy", {"id": draft["id"], "revision": details["revision"],
                                               "team": team, "folder": flow.DEFAULT}, editor, editor_csrf)
        self.assertNotEqual(team_copy["id"], draft["id"])
        get("/api/state?project="+team_copy["id"], editor, 404)
        self.assertEqual(get("/api/state"+scoped+"&project="+team_copy["id"], viewer)["project"]["name"], "个人项目")

        proposal = {"project": {**project["project"], "name": "林晓的修改"}, "summary": ["改标题"],
                    "selection": {"start": 0, "end": 3, "tracks": []}}
        with patch.object(server.edits, "propose_chat", return_value=proposal):
            previews = [post("/api/team-preview"+scoped, {"id": video, "text": "改标题", "request_id": key},
                             editor, editor_csrf)["state"]["messages"][-1]["id"] for key in ("one", "two")]
        revision = get("/api/production"+scoped+"&id="+video, editor)["state"]["version"]
        apply = {"id": video, "version": revision, "text": "应用", "action": "apply-edit",
                 "request_id": "apply-one", "source": previews[0]}
        result = post("/api/chat"+scoped, apply, editor, editor_csrf)
        self.assertEqual(result["project"]["name"], "林晓的修改")
        self.assertEqual(result["change"]["actor"], "林晓")
        stale = post("/api/chat"+scoped, {**apply, "source": previews[1], "request_id": "apply-two",
                                        "version": result["state"]["version"]}, editor, editor_csrf)
        self.assertTrue(stale["state"]["messages"][-1]["error"])
        history = get("/api/history"+scoped+"&id="+video, viewer)
        copy = post("/api/history-copy"+scoped, {"id": video, "number": 1, "name": "短版"}, editor, editor_csrf)
        self.assertNotEqual(copy["id"], video)
        self.assertEqual(get("/api/production"+scoped+"&id="+copy["id"])["project"]["name"], "短版")
        restore = {"id": video, "number": 1, "latest": history["latest"]}
        post("/api/history-restore"+scoped, restore, viewer, viewer_csrf, 403)
        post("/api/history-restore"+scoped, restore, editor, editor_csrf)
        restored = get("/api/production"+scoped+"&id="+video, viewer)
        self.assertEqual(restored["project"]["name"], "同题制作")
        self.assertGreater(restored["change"]["number"], history["latest"])
        self.assertEqual(restored["state"]["messages"][0]["text"], "字幕这里需要审阅")
        post("/api/team-member", {"team": team, "user": viewer_id, "role": "remove"})
        get("/api/production"+scoped+"&id="+video, viewer, 403)

    def test_team_library_requires_the_target_teams_approval(self):
        owner, csrf = self.login(student("library-owner", role="super_manager", name="管理员"))
        member, member_csrf = self.login(student("library-member", member="502", name="投稿人"))
        guest, _ = self.login(student("library-guest", member="503", name="旁人"))

        def post(path, data, cookies=owner, token=csrf, expected=200):
            status, _, body = self.request(path, "POST", body=data, cookies=cookies, csrf=token)
            self.assertEqual(status, expected, body)
            return json.loads(body)

        team = post("/api/team-new", {"name": "资产团队"})["id"]
        profile = json.loads(self.request("/api/workspace", cookies=member)[2])["account"]
        post("/api/team-invite", {"team": team, "user": profile["id"], "role": "editor"})
        invite = json.loads(self.request("/api/teams", cookies=member)[2])["invitations"][0]["id"]
        post("/api/team-answer", {"id": invite, "accept": True}, member, member_csrf)
        asset = self.request("/api/upload?"+urlencode({"name": "角色.png"}), "POST", cookies=member, csrf=member_csrf,
                             body=b"\x89PNG\r\n\x1a\ntest-asset")
        # The HTTP path uses the same URL encoding as the browser uploader.
        self.assertEqual(asset[0], 200)
        asset_id = json.loads(asset[2])["id"]
        pending = post("/api/asset-submit", {"team": team, "asset": asset_id}, member, member_csrf)
        self.assertEqual(pending["status"], "pending")
        scope = "?space="+team
        self.assertEqual(json.loads(self.request("/api/space-assets"+scope, cookies=owner)[2])["assets"], [])
        self.assertEqual(self.request("/media/"+asset_id+scope, cookies=owner)[0], 404)
        self.assertEqual(self.request("/review-asset/"+pending["id"]+"?team="+team, cookies=guest)[0], 403)
        request = {"team": team, "id": pending["id"], "choice": "approved"}
        post("/api/asset-review", request, member, member_csrf, 403)
        approved = post("/api/asset-review", request)
        self.assertEqual((approved["reviewer"], approved["team_asset"]), ("管理员", asset_id))
        post("/api/asset-review", request)
        shared = json.loads(self.request("/api/space-assets"+scope, cookies=member)[2])["assets"]
        self.assertEqual([row["id"] for row in shared], [asset_id])
        folder = post("/api/folder-new"+scope, {"name": "另一个项目"})["id"]
        self.assertEqual(self.request("/media/"+asset_id+scope, cookies=member)[0], 200)
        assets = json.loads(self.request(f"/api/folder{scope}&id={folder}", cookies=member)[2])["assets"]
        self.assertIn(asset_id, {row["id"] for row in assets})
        self.assertEqual(self.request("/media/"+asset_id, cookies=owner)[0], 404)

    def test_membership_keys_do_not_merge_emails_or_promote_a_returning_member(self):
        identities = self.service.auth.store
        with self.assertRaises(LoginError):
            self.login(student("first-ordinary"))
        owner, _ = self.login(student("owner", role="super_manager"))
        initial, _ = self.login(student("learner", member="502", email="a@example.test"))
        later, _ = self.login(student("learner", member="502", role="super_manager"), "learner")
        first = identities.session(initial[pxb.SESSION_COOKIE], ISSUER)
        second = identities.session(later[pxb.SESSION_COOKIE], ISSUER)
        self.assertEqual((first["user_id"], first["role"]), (second["user_id"], "student"))
        self.assertIsNone(identities.session(owner[pxb.SESSION_COOKIE], "https://www.91pxb.com"))
        learner_session, _ = self.login(student("owner", role="super_manager"), "learner")
        self.assertEqual(identities.session(learner_session[pxb.SESSION_COOKIE], ISSUER)["role"], "student")
        for duplicate in (student("not-learner", member="502"),
                          student("learner", company="201", member="502", role="super_manager")):
            with self.assertRaises(LoginError):
                self.login(duplicate)
        new_actor, _ = self.login(student("other-learner", member="503", email="a@example.test"))
        self.assertNotEqual(first["user_id"], identities.session(new_actor[pxb.SESSION_COOKIE], ISSUER)["user_id"])

    def test_recovered_worker_writes_to_the_correct_account(self):
        recovery = self.root / "recovery"
        manager = AccountMediaJobs(recovery, RLock())
        roots = [workspace(recovery, "a" * 32, "b" * 32), recovery / "teams" / ("a" * 32) / ("c" * 32)]
        received = []
        finished = Event()
        stop = Event()
        for root in roots:
            queue = manager.for_account(root).queue
            queue.enqueue("same-job", "wan", "", {"owner": root.name}, {"status": "queued"})

        def generate(media, job):
            m.register_asset("worker.txt", job.payload["owner"].encode())
            media.queue.update(job.id, {"status": "done"})
            received.append(m.data_dir())
            if len(received) == len(roots):
                finished.set()

        with patch.object(MediaJobs, "generate_wan", generate):
            workers = AccountMediaJobs(recovery, RLock()).start(stop)
            try:
                self.assertTrue(finished.wait(10))
                self.assertCountEqual(received, roots)
                for root in roots:
                    self.assertEqual(len(list((root / "assets").glob("*.txt"))), 1)
                self.assertFalse((self.root / "assets").exists())
            finally:
                stop.set()
                for worker in workers:
                    worker.join(2)


if __name__ == "__main__":
    unittest.main()
