# SSO as built (phase 2.7): one "Sign in with Microsoft", traced through our code

> Read Doubt 50 in `../DOUBTS.md` first (what OIDC is and why we need it). This file follows the **real code** of 2.7 with *fake* values. Code: `backend/src/cashflow/auth/oidc.py`, `sso.py`, `sso_flow.py`, `service.py` (`sso_login`), `api/sso.py`, migration `0010_sso.py`. Tests: `tests/unit/test_sso.py`, `tests/integration/test_sso_flow.py`, `tests/fake_idp.py`.

---

## 1. The cast

| Name | Example value (fake) | What it is | Where it lives |
|---|---|---|---|
| Priya | `priya@rimalcrest.example`, analyst | Invited by an admin; no password | `users` (password_hash NULL) |
| Rimalcrest's directory | `tid 6f1c…a11e` | Rimalcrest's Microsoft 365 | `tenant_sso_config.issuer = https://login.microsoftonline.com/6f1c…a11e/v2.0` |
| Allowed domains | `{rimalcrest.example}` | Whose emails may be invited | `tenant_sso_config.allowed_email_domains` |
| `state`, `nonce`, verifier | `st-9`, `nn-4`, `cv-7Q…` (43 chars) | 32 random bytes each | sealed in the login cookie |
| Login cookie | `__Secure-sso-flow=<AES-GCM sealed>` | Remembers the three values for 10 min | Priya's browser, `Path=/api/v1/auth/sso`, `SameSite=Lax` |
| Code | `code-a1b2` | One-time ticket from Microsoft | the callback URL |
| ID token | RS256 JWT: `iss …/6f1c…/v2.0, aud <our client id>, tid 6f1c…, oid AAAx9, nonce nn-4` | Microsoft's signed "this is Priya" | used once, never stored |
| Signing keys (JWKS) | `kid k-1` | Microsoft's public keys | cached 24 h in `OidcClient` |
| Identity link | `(issuer …/6f1c…/v2.0, subject AAAx9)` | Priya's Microsoft account | `sso_identities` |

---

## 2. The story

### Part 1: start (`api/sso.py` `sso_start`)
1. Priya types company code `rimalcrest`, clicks **Sign in with Microsoft** → browser `GET /api/v1/auth/sso/entra/start?tenant=rimalcrest`.
2. `INPUT: rimalcrest, entra → OPERATION: auth_find_sso_config() (SECURITY DEFINER, no tenant yet) → OUTPUT: Rimalcrest's issuer + domains`.
3. `INPUT: issuer → OPERATION: OidcClient.metadata() → OUTPUT: authorize/token/keys URLs (cached 24 h)`. Always **Rimalcrest's own directory**, never `/common`.
4. `INPUT: — → OPERATION: random_value() ×3, pkce_challenge(cv-7Q…) → OUTPUT: st-9, nn-4, cv-7Q…, challenge = SHA256(cv-7Q…)`.
5. `INPUT: {entra, rimalcrest, st-9, nn-4, cv-7Q…} → OPERATION: sso_flow.seal() (AES-256-GCM, SSO_FLOW_KEY) → OUTPUT: the login cookie`.
6. `302` to Microsoft with `state=st-9, nonce=nn-4, code_challenge=…, method=S256` (never the verifier).

### Part 2: at Microsoft
7. Priya signs in **at Microsoft** (password + MFA). Microsoft sends her browser to `…/callback?code=code-a1b2&state=st-9`. The login cookie comes along (`Lax` allows a top-level GET).

### Part 3: callback (`sso_callback` → `_finish`)
8. `unseal(cookie)` → `{st-9, nn-4, cv-7Q…}`; expired or tampered → `?sso_error=expired`.
9. `state` from the URL = `st-9` from the cookie? Else `failed` (login CSRF).
10. `INPUT: code-a1b2 + cv-7Q… + client secret → OPERATION: exchange_code() server to server → OUTPUT: the ID token`. Microsoft checks `SHA256(cv-7Q…)` against the challenge from step 6.
11. `INPUT: ID token → OPERATION: verify_id_token()` → RS256 only (our choice), key `k-1` from the cache, `iss`, `aud`, `azp`, `exp`, `iat` (30 s leeway), `nonce = nn-4` → claims.
12. `INPUT: claims → OPERATION: identity_from()` → `tid` must be Rimalcrest's directory → `Identity(issuer, subject = oid AAAx9, email priya@…)`.
13. `INPUT: (issuer, AAAx9) → OPERATION: auth_find_sso_identity() → OUTPUT: none (first time)`.
14. First login: email domain allowed? → Priya invited in Rimalcrest? active? not locked? no other Microsoft account linked? → insert `sso_identities`, audit `user.sso_linked`.
15. `_open_session()` (the **same** code as a password login): `last_login_at`, a new refresh-token family, audit `user.login {method: sso, provider: entra}`.
16. `303` to the web app `/` with **our** refresh cookie; the login cookie deleted. The app calls `POST /auth/refresh` → our 15-min access token. No token ever in a URL.

### Part 4: the next day
17. Step 13 finds `(issuer, AAAx9)` → straight to step 15. The email isn't looked at again (it could have been renamed).

---

## 3. What's stored

**`tenant_sso_config`:** `tenant_id <Rimalcrest> · provider entra · issuer https://login.microsoftonline.com/6f1c…a11e/v2.0 · allowed_email_domains {rimalcrest.example}`

**`sso_identities`:** `tenant_id <Rimalcrest> · user_id <Priya> · provider entra · issuer …/6f1c…a11e/v2.0 · subject AAAx9 · last_login_at 2026-11-23 09:12`

**Not stored:** Microsoft's ID token, Priya's password, the verifier (gone with the cookie).

---

## 4. What if

| Something happens | Answer | Why (code) |
|---|---|---|
| A user from **another** Microsoft directory signs in | `not_allowed`, audit `entra_other_directory` | `identity_from`: `tid` must match |
| `stranger@rimalcrest.example` (not invited) | `not_allowed`, `not_invited` | no self-sign-up |
| Priya's identity, used to enter **another** of our tenants | `not_allowed`, `identity_of_another_tenant` | the link belongs to one tenant |
| A personal Gmail via "Sign in with Google" | `not_allowed`, `google_not_workspace_domain` | no `hd` claim |
| An attacker sends Priya a link to `callback?code=theirs&state=x` | `failed` | `state` ≠ the cookie's (login CSRF) |
| The code is stolen and replayed | `failed` | Microsoft: one use; and without `cv-7Q…` it's useless (PKCE) |
| A forged token: `alg: none`, or signed with another key | refused | RS256 and the key come from **our** side |
| Microsoft rolls its signing key tonight | works | an unknown `kid` refetches the keys (at most every 5 min) |
| Priya takes 15 minutes at Microsoft | `expired` | the login cookie lives 10 min |

---

## 5. Why this design
- **Our own JWT after login:** RLS, roles and approval limits work the same for every way in (password, Microsoft, Google).
- **No OIDC library:** ~200 lines on top of PyJWT + `httpx2`, every check tested; Authlib had 10 security advisories in 6 weeks (ADR-017 amendment).
- **Identify by `tid`+`oid` / `sub`, never email:** the "nOAuth" account-takeover class.
- **Stateless login cookie:** any API replica can finish a login another started.

## 6. Mind map
```
start: slug → config (directory) → state+nonce+verifier sealed in a cookie → Microsoft
callback: cookie ✓ state ✓ → code+verifier → ID token ✓(RS256, iss, aud, nonce) → tid ✓ → (iss, oid) → invited? → OUR tokens
```

**Status (23 Nov 2026):** proven with a fake provider (unit + end to end). The **live** Microsoft login is ⏳ pending: a personal Microsoft account has no Entra directory of its own; it waits for the user's next Azure account.
