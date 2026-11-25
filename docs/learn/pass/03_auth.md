# Learning pass · Topic 3 (+ 19, part of 2 and 4): Auth, from login to "may Priya approve this?"

> Taught 25 Nov 2026. Real values from our code and demo data; tokens and hashes are **fake and shortened** (the real ones are long random strings).
> Code: `backend\src\cashflow\auth\` (`tokens.py`, `keys.py`, `passwords.py`, `service.py`, `login_limits.py`, `permissions.py`, `approvals.py`), `backend\src\cashflow\api\auth.py`, `api\deps.py`, `tenancy\context.py`, `frontend\src\api\client.ts`.
> Exams: 1.4a (login, tokens), 1.4b (approvals, limits), 2.7 (SSO).

---

## 0. The four words, sorted out first

| Word | What it is | Is it "our auth"? |
|---|---|---|
| **OAuth 2.0** | A standard for **handing out permission** ("let app X act for me"). It defines flows (e.g. *authorization code + PKCE*), access tokens, refresh tokens | We **borrow its shapes**: the `Bearer` token header, the `/token`-style JSON (`access_token`, `expires_in`), refresh tokens, PKCE in SSO. We are not an OAuth provider |
| **OIDC** (OpenID Connect) | A thin layer **on top of OAuth 2.0** that answers **"who is this person?"** with a signed **ID token** | Used **only at SSO login** (2.7), to ask Microsoft/Google who the person is |
| **SSO** (single sign-on) | The *experience*: "Sign in with Microsoft", one company login for many apps | Microsoft (Entra ID) and Google, both **via OIDC** |
| **JWT** (JSON Web Token) | A **format**: a JSON payload + a signature, as `header.payload.signature` | **Our access token is a JWT** (ES256). Microsoft's ID token is also a JWT |

**One sentence:** a person proves who they are **either** with a password **or** with Microsoft/Google (OIDC SSO); after that, **both ways get the same two tokens from us**: a 15-minute **JWT access token** and a 7-day **refresh token**.

```
password ─┐
          ├─▶ we know the user ─▶ OUR tokens (JWT access 15 min + refresh 7 d) ─▶ every API call
SSO (OIDC)┘
```

---

## 1. The cast

| Name | Example value | What it is | Where it lives |
|---|---|---|---|
| Priya | `priya@rimalcrest-distribution.example.com`, role **analyst** | The user | `users` row (tenant Rimalcrest) |
| Tenant | slug `rimalcrest`, id `t-7a1…` | The company | `tenants` |
| Password | `Demo-Rimalcrest-2026` (the demo one) | What Priya types | her head; never stored |
| Password hash | `$argon2id$v=19$m=65536,t=3,p=4$Qk1x…$9fZ…` | Argon2id of the password (64 MiB, 3 passes) | `users.password_hash` |
| Signing key pair | private `jwt.pem`, public `jwt.pub`, kid `N3qL…` | ES256 (P-256) keys | `var\keys\` on the laptop; Secrets Manager / Key Vault in the cloud |
| Access token | `eyJhbGciOiJFUzI1NiIsImtpZCI6Ik4zcUwifQ.eyJzdWIiOi….Mx9a…` | Signed JWT, **15 min** | **the web app's memory** (a JS variable), never localStorage |
| Refresh token | `r1-Kq8vZ…` (32 random bytes) | Opaque random string, **7 days**, **works once** | browser **HttpOnly cookie** `__Secure-refresh`, path `/api/v1/auth` |
| Refresh hash | `sha256(r1-Kq8vZ…)` = `a3f9…` | What the DB keeps | `refresh_tokens.token_hash` |
| Family | `fam-55c…` | All refresh tokens of one login | `refresh_tokens.family_id` |
| Login limits | L1 5 fails/15 min per IP+email · L2 30 tries/min per IP · L3 100 fails/24 h → user locked | Brute-force brakes | Redis (L1–L2), `users.locked_at` (L3) |
| Permission matrix | analyst = read, approve, upload | Role → what you may do | `permissions.py` (code) |
| Approval limit | analyst **AED 25,000**, controller **AED 250,000** | How much you may approve | `approval_limits` (per tenant) |
| The payment | Demo 2: AED 24,085 → INV-2026-0076 Al Noor, AI 0.70 | What Priya approves | `payment_allocations` (`pending_review`) |
| Tenant setting | `app.tenant_id = t-7a1…` | What RLS filters on | Postgres, **per transaction** |

---

## Part 1 · Login with a password (`POST /api/v1/auth/login`)

1. `{tenant: "rimalcrest", email: "priya@…", password: "Demo-Rimalcrest-2026"}` → **limits check** (L1, L2 in Redis) → OK. *(Redis down → `503`: we fail **closed**, otherwise nothing stops guessing.)*
2. **Pre-tenant lookup:** we don't know the tenant id yet, and RLS hides every row without it. So `auth_find_local_user('rimalcrest', 'priya@…')` → a **SECURITY DEFINER** SQL function (a tiny, fixed door that runs with more rights) → returns only Priya's id, tenant id, role, hash, active/locked. *(Topic 2.)*
3. `ARGON2ID_VERIFY("$argon2id$…", "Demo-Rimalcrest-2026")` → ✅. *(No such user? We still check against a dummy hash so the answer takes the same time: nobody can tell which emails exist.)*
4. `new_refresh_token()` → `secrets.token_urlsafe(32)` → `r1-Kq8vZ…`, and `SHA256(r1-Kq8vZ…)` → `a3f9…`.
5. **One tenant transaction** (`set_config('app.tenant_id', 't-7a1…', true)`): insert `refresh_tokens` (hash `a3f9…`, **new family** `fam-55c…`, expires +7 d) + `users.last_login_at` + audit `user.login` `{"method":"password"}`.
6. `SIGN_ES256(private key, {sub: Priya's id, tid: t-7a1…, role: "analyst", iss, aud: "cashflow-api", iat, exp: iat+900, jti})` → access token `eyJhbG….Mx9a…`.
7. Response: body `{"access_token": "eyJ…", "token_type": "Bearer", "expires_in": 900}` + header `Set-Cookie: __Secure-refresh=r1-Kq8vZ…; HttpOnly; Secure; SameSite=Strict; Path=/api/v1/auth; Max-Age=604800` + `Cache-Control: no-store`.
8. The web app keeps `eyJ…` in a **JS variable** (`client.ts`: `let accessToken`). The cookie is kept by the **browser**; JavaScript can't read it.

**What's inside the access token** (the middle part, base64-decoded, anyone can read it; only the signature can't be faked):
```json
{"iss":"https://app.cashflow.local","aud":"cashflow-api","sub":"u-91b…","tid":"t-7a1…",
 "role":"analyst","iat":1764050000,"exp":1764050900,"jti":"4c2e…"}
```
No email, no name, no limits: the less in it, the less leaks.

---

## Part 2 · Every API call: authentication → authorization (Priya approves the AED 24,085 match)

`POST /api/v1/proposals/<proposal_id>/approve` with `Authorization: Bearer eyJ…`

| # | Check | INPUT → OPERATION → OUTPUT | Fails with |
|---|---|---|---|
| 1 | **Who are you?** (authentication) | `eyJ…` → `VERIFY_ES256(public key for kid N3qL…)` + `exp` not passed (30 s leeway) + right `iss`/`aud` + all claims present → `Principal(Priya, t-7a1…, analyst)`. **No database call.** | `401` |
| 2 | **Not too fast** | Redis `t:t-7a1…:rl:user:u-91b…` (A1) and `t:t-7a1…:rl:tenant` (A2) → under the limit | `429` |
| 3 | **May your role do this?** (authorization, coarse) | `has_permission(analyst, APPROVE)` → ✅ | `403` |
| 4 | **Only your company's rows** (authorization, data) | `set_config('app.tenant_id', 't-7a1…', true)` → RLS: every query sees only Rimalcrest rows. The tenant **comes from the token**, never the URL or body | row "not found" → `404` |
| 5 | **May you approve *this amount*?** (authorization, fine) | AED 24,085 ≤ analyst limit 25,000 → **final approval** → applied, audit `payment_proposal.approved` | — |

*Same call for INV-2026-0078 (AED 40,145)? Step 5: 40,145 > 25,000 → Priya's approval is **step 1** (`awaiting_controller`); Omar (controller, 250,000) must finish, and he must be a **different person** (maker-checker). Above 250,000: nobody can; it becomes a manual task.*

**Authentication** = steps 1 (who). **Authorization** = steps 3–5 (what, which rows, how much). The JWT carries just enough (`sub`, `tid`, `role`) for both.

---

## Part 3 · 15 minutes later: refresh with rotation (`POST /api/v1/auth/refresh`)

1. A call returns `401` (token expired) → `client.ts` calls `refresh()` once (in one tab, parallel callers share one request) → the browser **attaches the cookie by itself** `r1-Kq8vZ…`.
2. `SHA256(r1-Kq8vZ…)` → `a3f9…` → `auth_find_refresh_token('a3f9…')` (pre-tenant door again) → state **active**.
3. Rate limit L4: 10 refreshes/min per user.
4. Tenant transaction, row **locked** (`SELECT … FOR UPDATE`): not replaced, not revoked, not expired, Priya still active and not locked → insert **new** token `r2-Hx3m…` (hash `b71c…`, **same family** `fam-55c…`) → old row: `used_at = now`, `replaced_by = <new id>`.
5. New access token, with the role **as it is now** in `users` (if Priya was made viewer at 10:05, the new token says viewer).
6. Response: new `eyJ…` in the body + `Set-Cookie: __Secure-refresh=r2-Hx3m…`. The retried call goes through.

---

## Part 4 · The theft story: reuse detection, and logout

A thief copied `r1-Kq8vZ…` (say, from a stolen laptop's cookie file) **before** Priya's refresh.

1. Priya refreshed at 10:15: `r1` → `r2` (Part 3). `r1` is now **used**.
2. 10:40 the thief sends `r1` → `SHA256` → `a3f9…` → state **used** → **someone holds a copy** (we can't tell who) → **revoke the whole family** `fam-55c…` (`r1`, `r2`, …) + audit `user.refresh_token_reused`.
3. Result: thief gets `401`; Priya's next refresh also fails → she logs in again → a **new family**. The thief's window was at most until the first double-use.

Logout: `POST /auth/logout` → revoke the family + expire the cookie. The **access token still works until its `exp`** (≤ 15 min); that is the price of stateless checks.

---

## Part 5 · SSO login (Microsoft), where it joins the same road

1. Priya clicks "Sign in with Microsoft" → we send the browser to Microsoft with a random `state`, `nonce` and a **PKCE** challenge (`SHA256(verifier)`), and remember them in a **sealed 10-min cookie** (AES-256-GCM).
2. Microsoft checks her password + MFA → sends the browser back with a one-time **code**.
3. Our server swaps code + PKCE verifier for Microsoft's **ID token** (a JWT signed by Microsoft) → we check signature (Microsoft's JWKS), `iss`, `aud`, `exp`, `nonce`.
4. Identify by **`tid` + `oid`** (directory + object id), **never email** → find her `sso_identities` row (first time: she must be invited and her email domain allowed).
5. → the **same `_open_session`** as Part 1 step 5 → **our** tokens. From here on, nobody can tell how she logged in.
(Details: `docs\learn\sso\README.md`, Doubt 50. Live Microsoft login ⏳ until the new Azure account.)

---

## 2. The stored rows (after Part 3, then Part 4)

`refresh_tokens` (tenant Rimalcrest):

| id | token_hash | family_id | expires_at | used_at | replaced_by | revoked_at |
|---|---|---|---|---|---|---|
| `rt-1` | `a3f9…` | `fam-55c…` | 2 Dec 10:00 | 25 Nov 10:15 | `rt-2` | 25 Nov 10:40 (Part 4) |
| `rt-2` | `b71c…` | `fam-55c…` | 2 Dec 10:15 | — | — | 25 Nov 10:40 (Part 4) |

`users`: `email priya@…`, `role analyst`, `password_hash $argon2id$…`, `is_active true`, `locked_at null`, `last_login_at 25 Nov 10:00`.
`audit_log`: `user.login {"method":"password"}` → `payment_proposal.approved` → `user.refresh_token_reused {"family_id":"fam-55c…","result":"token family revoked"}`.
**Nowhere:** the password, the refresh token itself, the access token. The access token is never stored at all.

---

## 3. What if

| Someone has / something happens | They try… | Result |
|---|---|---|
| An XSS bug (injected script) | read the tokens | Access token: it's in memory, so a script running in the page *could* use it, but only for ≤ 15 min and it can't get the next one. Refresh cookie: **HttpOnly**, script can't read it ✅ |
| Another website | make Priya's browser call `/auth/refresh` | `SameSite=Strict`: the browser won't send the cookie ✅ |
| A user of tenant B | edit the URL to Rimalcrest's proposal id | Tenant comes from the signed `tid`; RLS hides the row → `404` ✅ |
| Priya | edit her JWT: `"role":"controller"` | Signature no longer matches → `401` ✅ |
| An attacker | `"alg":"none"` or swap to HS256 | We only accept `ES256`, never the token's own `alg` → `401` ✅ |
| A stolen DB backup | log in with `a3f9…` | It's a hash; the cookie needs `r1-Kq8vZ…` → useless ✅ |
| Guessing Priya's password | 5 wrong tries from one IP | L1: that IP+email pair locked 15 min (`429`); 100 fails/24 h from a botnet → L3 locks her user row ✅ |
| Priya is deactivated at 10:05 | keep working | Access token still valid until 10:15 (stateless); next refresh → `user_disabled` → family revoked ⚠️ accepted trade-off |
| Analyst Priya | approve AED 40,145 | Only step 1; Omar must finish ✅ |
| Priya **opens two tabs at the same moment** (both refresh with `r1`) | normal use | One wins (`FOR UPDATE`), the other looks like reuse → **family revoked, Priya logged out** ⚠️ **Open finding (25 Nov):** `service.py` says the web app must refresh under a cross-tab **Web Lock**; `client.ts` only shares the refresh inside one tab. Small fix, to agree before building |

---

## 4. Why this design (and not the simpler one)

- **Short JWT + stateful refresh = the best of both.** The JWT is checked with no DB call (fast, works on any pod). The refresh token is a DB row, so we *can* revoke, rotate and spot theft. "JWT is stateless" is true for the access token only; the *session* is stateful.
- **JWT in memory, refresh in an HttpOnly cookie:** localStorage is readable by any script on the page; an HttpOnly cookie isn't. The access token in memory dies with the tab, which is fine: the cookie gets a new one.
- **ES256 (public/private) instead of HS256 (one shared secret):** other processes (workers, MCP later) verify with the **public** key from `/.well-known/jwks.json` and can never mint tokens.
- **Permissions in code, limits in data:** routes ask for a *permission*, not a role; amount limits are per-tenant rows, because every company sets its own.

---

## 5. How this runs at high scale (production)

| Concern | What we do / would do |
|---|---|
| 50 API pods | Any pod verifies a JWT with the public key in memory: **no shared session store**, no DB call per request |
| Key safety | Private key from Secrets Manager / Key Vault; next step is signing **inside KMS** so the key never leaves it |
| Key rotation | Publish the new key in JWKS first (`kid`), sign with it, keep the old one 15 min until its tokens expire |
| Refresh load | One DB write per user per 15 min: 10,000 active users ≈ 11 writes/s, trivial for Postgres |
| Limits across pods | Redis counters are shared, so a guesser can't spread over pods; Redis down → login fails closed (`503`) |
| Instant revocation (if a customer demands < 15 min) | A Redis deny-list of `jti` checked per request, at the cost of one Redis call (**not built**; trigger: a customer requirement) |
| Enterprise customers | SSO with their Entra/Google directory; SCIM user provisioning later (not built) |
| Multi-region | Access tokens verify anywhere (public key); refresh needs the user's home-region DB (M6 design) |

---

## 6. Your version | the real version

| Your version | The real version |
|---|---|
| "Is it OAuth 2.0, JWT or SSO?" | All four words, different jobs: OAuth 2.0 = the token *shapes*; OIDC = "who is this" at SSO login; SSO = Microsoft/Google button; JWT = the *format* of our access token |
| "The JWT is stored in browser storage" | ❌ Not localStorage/sessionStorage. Access JWT = **a JS variable in memory**; refresh token = **HttpOnly cookie** (and it is **not** a JWT, just random bytes) |
| "JWT is stateless" | ✅ for the access token. The **session** is stateful: the refresh token's DB row is what lets us rotate, revoke and catch theft |

---

## 7. Mind map
```
password | SSO(OIDC) → we know Priya → [JWT 15 min in memory + refresh 7 d HttpOnly cookie, hash in DB]
→ each call: verify JWT (who) → rate limit → permission (role) → RLS (tenant) → approval limit (amount)
→ expired: refresh = rotate (r1→r2, same family) · old r1 again = theft → revoke family
```
