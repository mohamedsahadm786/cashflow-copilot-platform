"""Set up a tenant's SSO and invite users (phase 2.7b). An operator tool until the tenant
settings screen (3.7b) calls the same two functions.

    make sso-config TENANT=rimalcrest PROVIDER=entra DIRECTORY=<directory id> DOMAINS=x.com
    make sso-config TENANT=rimalcrest PROVIDER=google DOMAINS=rimalcrest.example
    make invite TENANT=rimalcrest EMAIL=priya@x.com ROLE=analyst NAME="Priya N"

An invited user has no password (SSO only) until they sign in for the first time; that first
login links their identity-provider account (`auth/sso.py`). Both changes are audited.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.audit import log as audit
from cashflow.config import load_settings
from cashflow.db.enums import ActorType, Role, SsoProvider
from cashflow.db.models.access import TenantSsoConfig, User
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants

ENTRA_AUTHORITY = "https://login.microsoftonline.com/{}/v2.0"
GOOGLE_ISSUER = "https://accounts.google.com"
_DIRECTORY = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DOMAIN = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


def issuer_for(provider: SsoProvider, directory: str | None) -> str:
    if provider is SsoProvider.GOOGLE:
        return GOOGLE_ISSUER
    if directory is None or not _DIRECTORY.match(directory.lower()):
        # Never /common or /organizations: one customer, one directory (section 12.2).
        raise ValueError("Entra needs the customer's directory (tenant) id, a GUID")
    return ENTRA_AUTHORITY.format(directory.lower())


def clean_domains(domains: list[str]) -> list[str]:
    cleaned = sorted({d.strip().lower() for d in domains if d.strip()})
    bad = [d for d in cleaned if not _DOMAIN.match(d)]
    if not cleaned or bad:
        raise ValueError(f"give at least one valid email domain (bad: {bad})")
    return cleaned


async def configure_sso(
    sm: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    provider: SsoProvider,
    directory: str | None,
    domains: list[str],
    actor_id: uuid.UUID | None = None,
) -> TenantSsoConfig:
    """`actor_id` (6.6c): the tenant admin who saved it in Settings -> Connections -> SSO;
    None = the operator tool."""
    issuer, cleaned = issuer_for(provider, directory), clean_domains(domains)
    async with tenant_transaction(sm, tenant_id) as s:
        config = (
            await s.execute(select(TenantSsoConfig).where(TenantSsoConfig.provider == provider))
        ).scalar_one_or_none()
        if config is None:
            config = TenantSsoConfig(tenant_id=tenant_id, provider=provider)
            s.add(config)
        config.issuer, config.allowed_email_domains = issuer, cleaned
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM if actor_id is None else ActorType.USER,
            actor_id=actor_id,
            action="sso.configured",
            subject_type="tenant",
            subject_id=tenant_id,
            details={"provider": provider.value, "issuer": issuer, "domains": cleaned},
        )
    return config


async def remove_sso(
    sm: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    provider: SsoProvider,
    actor_id: uuid.UUID,
) -> bool:
    """6.6c: the company stops signing in with this provider (linked identities stay, so
    turning it back on needs no re-linking). People with a password keep signing in with it;
    SSO-only people need an invitation (a password) or SSO back. Audited."""
    async with tenant_transaction(sm, tenant_id) as s:
        config = (
            await s.execute(select(TenantSsoConfig).where(TenantSsoConfig.provider == provider))
        ).scalar_one_or_none()
        if config is None:
            return False
        await s.delete(config)
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.USER,
            actor_id=actor_id,
            action="sso.removed",
            subject_type="tenant",
            subject_id=tenant_id,
            details={"provider": provider.value},
        )
    return True


async def invite_user(
    sm: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    email: str,
    role: Role,
    display_name: str | None = None,
) -> uuid.UUID:
    email = email.strip().lower()
    if "@" not in email:
        raise ValueError("not an email address")
    async with tenant_transaction(sm, tenant_id) as s:
        user = (await s.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if user is None:
            user = User(
                tenant_id=tenant_id,
                email=email,
                display_name=display_name or email,
                role=role,
                password_hash=None,  # SSO only
            )
            s.add(user)
            await s.flush()
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="user.invited",
            subject_type="user",
            subject_id=user.id,
            details={"role": user.role.value},
        )
        return user.id


async def _main(args: argparse.Namespace) -> int:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        tenants = {t.slug: t.tenant_id for t in await list_active_tenants(sm)}
        tenant_id = tenants.get(args.tenant.strip().lower())
        if tenant_id is None:
            print(f"no active tenant {args.tenant!r}")
            return 1
        if args.command == "config":
            config = await configure_sso(
                sm, tenant_id, SsoProvider(args.provider), args.directory, args.domains.split(",")
            )
            print(
                f"{args.tenant}: {config.provider.value} → {config.issuer}, "
                f"domains {', '.join(config.allowed_email_domains)}"
            )
        else:
            user_id = await invite_user(sm, tenant_id, args.email, Role(args.role), args.name)
            print(f"{args.tenant}: invited {args.email.lower()} as {args.role} (user {user_id})")
    except ValueError as exc:
        print(exc)
        return 1
    finally:
        await engine.dispose()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    config = sub.add_parser("config", help="register the tenant's directory for a provider")
    config.add_argument("--tenant", required=True)
    config.add_argument("--provider", required=True, choices=[p.value for p in SsoProvider])
    config.add_argument("--directory", help="Entra: the customer's directory (tenant) id")
    config.add_argument("--domains", required=True, help="comma-separated email domains")
    invite = sub.add_parser("invite", help="invite a user (SSO only, no password)")
    invite.add_argument("--tenant", required=True)
    invite.add_argument("--email", required=True)
    invite.add_argument("--role", required=True, choices=[r.value for r in Role])
    invite.add_argument("--name")
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
