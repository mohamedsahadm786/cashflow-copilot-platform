"""The platform side (6.6c, ADR-043): our staff, their console, and company onboarding.

- `audit`    the platform audit log (append-only, outside every tenant);
- `service`  the first admin's bootstrap, staff login / refresh / logout;
- `tenants`  creating a company (tenant row, defaults, first admin invited, schedules).

Platform staff never read tenant business data: they hold no tenant token, the tenant
endpoints refuse their audience, and the companies list comes from a SECURITY DEFINER
function that returns names and statuses only (BLUEPRINT 12.4).
"""
