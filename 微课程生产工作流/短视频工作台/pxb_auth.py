"""Server-side OpenID Connect client for 培训宝 platform registrations."""
from base64 import urlsafe_b64encode
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest
from http.cookies import CookieError, SimpleCookie
import json
import logging
import os
import re
from secrets import token_urlsafe
from socket import gaierror
from ssl import SSLError
from threading import RLock
from time import monotonic, time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pxb_identity import LOGIN_WINDOW_SECONDS, IdentityStore, LoginError, digest, identifier


CALLBACK = "/v1/auth/pxb/callback"
LOGIN = "/v1/auth/pxb/login"
SESSION_COOKIE = "__Host-studio-session"
CSRF_COOKIE = "__Host-studio-csrf"
BROWSER_COOKIE = "__Host-studio-oidc"
ENDPOINTS = ("authorization_endpoint", "token_endpoint", "userinfo_endpoint", "jwks_uri")
DEFAULT_SCOPE = "openid profile email phone pxb"
USER_AGENT = "TaokeStudio-OIDC/2026.12.09.1 (+https://vibe-course.91pxb.com)"


def https_origin(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or re.search(r"[\s\\]", url) or parsed.fragment or parsed.port == 0):
        raise ValueError("需要有效的 HTTPS 地址")
    authority = parsed.netloc.lower()
    if parsed.port == 443:
        authority = authority.rsplit(":", 1)[0]
    return f"https://{authority}"


def safe_next(value):
    if (not isinstance(value, str) or len(value) > 2048 or not value.startswith("/")
            or value.startswith("//") or re.search(r"[\x00-\x20\\]", value)):
        return "/"
    target = urlsplit(value)
    if target.scheme or target.netloc or target.fragment or target.path not in ("/", "/editor"):
        return "/"
    return quote(value, safe="/?&=+%;,~:@")


def request_cookie(headers, name):
    try:
        jar = SimpleCookie(headers.get("Cookie", ""))
    except CookieError:
        return ""
    cookie = jar.get(name)
    return cookie.value if cookie and re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie.value) else ""


def make_cookie(name, token, ttl, *, http_only=True):
    parts = [f"{name}={token}", "Path=/", "Secure", "SameSite=Lax", f"Max-Age={ttl}"]
    if http_only:
        parts.append("HttpOnly")
    return "; ".join(parts)


@dataclass(frozen=True)
class Client:
    id: str
    secret: str = field(repr=False)
    redirect: str


@dataclass(frozen=True)
class Settings:
    issuer: str
    discovery: str
    scope: str
    origin: str
    ttl: int
    clients: dict

    @classmethod
    def from_environment(cls, public_origin):
        env = os.environ
        mode = env.get("STUDIO_AUTH_MODE", "").strip().lower()
        configured = any(env.get("PXB_OIDC_CLIENT_ID" + suffix, "").strip() for suffix in ("", "_ADMIN", "_LEARNER"))
        if mode == "local" or (not mode and not configured):
            return None
        if mode not in ("", "pxb_oidc"):
            raise OSError("STUDIO_AUTH_MODE 必须是 local 或 pxb_oidc")
        try:
            issuer = env.get("PXB_OIDC_ISSUER", "").strip().rstrip("/")
            origin = https_origin(public_origin or "")
            if issuer not in ("https://dev.91pxb.com", "https://www.91pxb.com"):
                raise ValueError("PXB_OIDC_ISSUER 必须使用培训宝的开发或生产环境")
            discovery = env.get("PXB_OIDC_DISCOVERY_URL", "").strip()
            if discovery and https_origin(discovery) != issuer:
                raise ValueError("Discovery URL 必须与培训宝 Issuer 属于同一环境")
            scope = env.get("PXB_OIDC_SCOPE", DEFAULT_SCOPE).split()
            if not {"openid", "pxb"}.issubset(scope):
                raise ValueError("PXB_OIDC_SCOPE 必须包含 openid 和 pxb")
            ttl = int(env.get("PXB_OIDC_SESSION_TTL", "28800"))
            if not 0 < ttl <= 604800:
                raise ValueError("PXB_OIDC_SESSION_TTL 必须在 1 至 604800 秒之间")
            clients = {}
            for entrance, suffix in (("platform", ""), ("admin", "_ADMIN"), ("learner", "_LEARNER")):
                client_id = env.get("PXB_OIDC_CLIENT_ID" + suffix, "").strip()
                secret = env.get("PXB_OIDC_CLIENT_SECRET" + suffix, "").strip()
                redirect = env.get("PXB_OIDC_REDIRECT_URI" + suffix, "").strip() or origin + CALLBACK
                if not client_id and not secret:
                    continue
                if not client_id or not secret:
                    raise ValueError("请同时配置对应平台客户端的 Client ID 和 Client Secret")
                if (https_origin(redirect) != origin or urlsplit(redirect).query
                        or urlsplit(redirect).path not in (CALLBACK, "/auth/pxb/callback")):
                    raise ValueError("培训宝回调必须使用当前 Studio HTTPS 域名及已登记的回调路径")
                clients[entrance] = Client(client_id, secret, redirect)
            if not clients or ("platform" not in clients and set(clients) != {"admin", "learner"}):
                raise ValueError("请填写一套平台客户端，或分别填写管理与学员入口的平台客户端")
            import jwt
            if "RS256" not in jwt.algorithms.get_default_algorithms():
                raise ImportError("RS256 unavailable")
        except ImportError:
            raise OSError("培训宝登录需要安装工作台 requirements-oidc.txt 中的依赖") from None
        except ValueError as error:
            raise OSError(f"培训宝 OIDC 配置错误：{error}") from None
        return cls(issuer, discovery, " ".join(scope), origin, ttl, clients)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ProviderRequestError(LoginError):
    def __init__(self, url, cause):
        super().__init__("培训宝登录服务暂时无法完成请求，请返回后重试。")
        self.diagnostic = f"{urlsplit(url).hostname} · {cause}"


class Provider:
    def __init__(self, settings):
        self.settings = settings
        self.cache = {}
        self.lock = RLock()

    def request(self, url, *, form=None, token=None):
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = Request(url, data=urlencode(form).encode() if form is not None else None, headers=headers)
        try:
            with build_opener(NoRedirect()).open(req, timeout=8) as response:
                payload = response.read(2 * 1024 * 1024 + 1)
            if len(payload) > 2 * 1024 * 1024:
                raise ValueError("response too large")
            result = json.loads(payload)
            if isinstance(result, dict) and isinstance(result.get("data"), dict):
                result = result["data"]
            if isinstance(result, dict) and not result.get("error"):
                return result
            detail = "接口没有返回有效的登录配置"
        except HTTPError as exc:
            detail = f"HTTP {exc.code}"
        except (URLError, OSError) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            if isinstance(reason, gaierror):
                detail = "容器无法解析域名（DNS）"
            elif isinstance(reason, SSLError):
                detail = "HTTPS 证书或连接校验失败"
            elif isinstance(reason, TimeoutError):
                detail = "访问超时"
            else:
                detail = "无法连接登录服务"
        except (ValueError, UnicodeError):
            detail = "接口返回的内容无法读取"
        raise ProviderRequestError(url, detail)

    def cached(self, url, *, refresh=False):
        with self.lock:
            entry = self.cache.get(url)
            if refresh or not entry or entry[0] <= monotonic():
                entry = self.cache[url] = (monotonic() + 300, self.request(url))
            return entry[1]

    def metadata(self):
        issuer = self.settings.issuer
        if self.settings.discovery:
            data = self.cached(self.settings.discovery)
        else:
            try:
                data = self.cached(f"{issuer}/oauth/discovery.php")
            except LoginError:
                data = self.cached(f"{issuer}/.well-known/openid-configuration")
        claim = data.get("issuer")
        try:
            if not isinstance(claim, str) or claim.rstrip("/") != issuer:
                raise ValueError
            if any(https_origin(data[key]) != issuer for key in ENDPOINTS):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError):
            raise LoginError("培训宝登录配置与当前环境不一致，请联系管理员。") from None
        return data

    def claims(self, flow, client, code):
        metadata = self.metadata()
        tokens = self.request(metadata["token_endpoint"], form={
            "grant_type": "authorization_code", "client_id": client.id, "client_secret": client.secret,
            "redirect_uri": client.redirect, "code": code, "code_verifier": flow["verifier"],
        })
        id_token = tokens.get("id_token")
        access = tokens.get("access_token")
        verified = self.verify_id(id_token, metadata, client, flow["nonce"]) if id_token is not None else {}
        if "auth_time" in verified:
            authenticated = verified["auth_time"]
            started = flow["expires"] - LOGIN_WINDOW_SECONDS
            if (type(authenticated) not in (int, float) or
                    not started - 10 <= authenticated <= time() + 10):
                raise LoginError("培训宝沿用了之前的登录记录，请在培训宝登录页面重新认证。")
        if access is not None and (not isinstance(access, str) or len(access) > 16384 or not access.isascii()
                                   or any(item.isspace() or ord(item) < 32 for item in access)):
            raise LoginError("培训宝返回了无效的访问令牌。")
        if "at_hash" in verified:
            expected = urlsafe_b64encode(sha256((access or "").encode()).digest()[:16]).rstrip(b"=").decode()
            if not access or verified["at_hash"] != expected:
                raise LoginError("培训宝返回的访问令牌与身份令牌不匹配。")
        info = self.request(metadata["userinfo_endpoint"], token=access) if access else {}
        if info and (not isinstance(info.get("sub"), str) or not info["sub"].strip()
                     or (verified and verified["sub"] != info["sub"])):
            raise LoginError("培训宝的账户身份校验不一致，请重新登录。")
        if not verified:
            if not info.get("sub"):
                raise LoginError("培训宝未返回可验证的账户身份。")
            logging.info("培训宝授权响应仅使用 UserInfo 确认账户")
        for field in ("pxb_root_company_id", "pxb_student_id"):
            if identifier(verified.get(field)) and identifier(info.get(field)) and (
                identifier(verified[field]) != identifier(info[field])
            ):
                raise LoginError("培训宝返回的账户归属不一致，请重新登录。")
        return {**verified, **{key: value for key, value in info.items() if value not in (None, "")}}

    def verify_id(self, token, metadata, client, nonce):
        import jwt

        if not isinstance(token, str) or len(token) > 65536:
            raise LoginError("培训宝返回了无效的身份令牌。")
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
                raise ValueError
            uri = metadata["jwks_uri"]
            key = select_key(self.cached(uri), kid) or select_key(self.cached(uri, refresh=True), kid)
            if not key:
                raise ValueError
            claims = jwt.decode(token, jwt.PyJWK.from_dict(key, algorithm="RS256").key,
                                algorithms=["RS256"], audience=client.id,
                                options={"require": ["iss", "aud", "exp", "sub", "nonce"], "verify_iss": False})
            audience = claims["aud"]
            if isinstance(audience, list) and set(audience) != {client.id}:
                raise ValueError
            if (claims.get("azp", client.id) != client.id or claims["iss"].rstrip("/") != self.settings.issuer
                    or not isinstance(claims["nonce"], str)
                    or not compare_digest(claims["nonce"].encode(), nonce.encode())):
                raise ValueError
            return claims
        except (jwt.PyJWTError, TypeError, ValueError, KeyError, AttributeError):
            raise LoginError("培训宝返回的身份校验未通过，请重新登录。") from None


def select_key(document, kid):
    keys = document.get("keys")
    matches = [key for key in keys if isinstance(key, dict) and key.get("kid") == kid and key.get("kty") == "RSA"
               and key.get("use", "sig") == "sig" and key.get("alg", "RS256") == "RS256"] if isinstance(keys, list) else []
    return matches[0] if len(matches) == 1 else None


class Auth:
    def __init__(self, settings, data_root):
        self.settings = settings
        self.provider = Provider(settings)
        self.store = IdentityStore(data_root)

    def begin(self, headers, next_path, entrance):
        if not entrance:
            entrance = "platform" if "platform" in self.settings.clients else "learner"
        client = self.settings.clients.get(entrance)
        if not client:
            raise LoginError("该培训宝登录入口尚未配置。")
        url = self.provider.metadata()["authorization_endpoint"]
        state, nonce, verifier = (token_urlsafe(32) for _ in range(3))
        browser = request_cookie(headers, BROWSER_COOKIE) or token_urlsafe(32)
        self.store.remember_login(state, browser, verifier, nonce, entrance, safe_next(next_path))
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        args = {"response_type": "code", "client_id": client.id, "redirect_uri": client.redirect,
                "scope": self.settings.scope, "state": state, "nonce": nonce, "code_challenge": challenge,
                "code_challenge_method": "S256", "prompt": "login", "max_age": 0}
        return url + ("&" if "?" in url else "?") + urlencode(args), make_cookie(BROWSER_COOKIE, browser, LOGIN_WINDOW_SECONDS)

    def finish(self, headers, query, callback_path):
        state = query.get("state", [""])
        code = query.get("code", [""])
        if len(state) != 1 or len(code) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", state[0]):
            raise LoginError("登录链接无效，请重新使用培训宝登录。")
        flow = self.store.claim_login(state[0], request_cookie(headers, BROWSER_COOKIE))
        if query.get("error") or not code[0] or len(code[0]) > 4096:
            raise LoginError("培训宝登录未完成，请重新登录。")
        client = self.settings.clients.get(flow["entrance"])
        if not client or urlsplit(client.redirect).path != callback_path:
            raise LoginError("培训宝回调地址与登录入口不一致，请重新登录。")
        claims = self.provider.claims(flow, client, code[0])
        token, csrf = self.store.sign_in(self.settings.issuer, claims, flow["entrance"], self.settings.ttl,
                                         login_flow=flow)
        return self.settings.origin + flow["next_path"], (
            make_cookie(SESSION_COOKIE, token, self.settings.ttl),
            make_cookie(CSRF_COOKIE, csrf, self.settings.ttl, http_only=False),
        )

    def session(self, headers):
        return self.store.session(request_cookie(headers, SESSION_COOKIE), self.settings.issuer)

    def matches_page(self, headers, member):
        token = request_cookie(headers, CSRF_COOKIE)
        return bool(token and headers.get("X-Studio-CSRF") == token
                    and compare_digest(member["csrf_hash"], digest(token)))

    def accepts_origin(self, headers):
        allowed = {self.settings.origin}
        if urlsplit(self.settings.origin).port is None:
            allowed.add(f"{self.settings.origin}:443")
        return headers.get("Origin", "").lower() in allowed

    def accepts_write(self, headers, member):
        return self.accepts_origin(headers) and self.matches_page(headers, member)

    def logout(self, headers):
        self.store.sign_out(request_cookie(headers, SESSION_COOKIE), request_cookie(headers, BROWSER_COOKIE))
        return (make_cookie(SESSION_COOKIE, "", 0), make_cookie(CSRF_COOKIE, "", 0, http_only=False),
                make_cookie(BROWSER_COOKIE, "", 0))
