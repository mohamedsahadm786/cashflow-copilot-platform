# Run INSIDE `odoo shell` (the global `env` is Odoo's): the demo company and the admin's
# password. The single source for both paths: scripts/odoo_bootstrap.py (laptop, `make
# odoo-init`) pipes this file into `docker compose run odoo odoo shell`; the in-cluster Odoo's
# setup init container (deploy/helm/odoo, files/setup.sh) into `odoo shell`. Inputs come from
# the environment, never from the command line or a log:
#   TENANT_NAME, TENANT_TRN     the company (corpus/master_data.json's tenant)
#   ODOO_ADMIN_PASSWORD         the admin's password (never the default admin/admin)
#   ODOO_BASE_URL (optional)    the public https URL (cluster: its CloudFront name), frozen so
#                               links Odoo writes (mail, reports) name it, not the internal ALB
# Safe to run again: it writes the same values.
import os

company = env.company  # noqa: F821 - `env` is odoo shell's
aed = env.ref("base.AED")  # noqa: F821
aed.active = True
company.write(
    {
        "name": os.environ["TENANT_NAME"],
        "country_id": env.ref("base.ae").id,  # noqa: F821 - before `account`: the UAE chart
        "currency_id": aed.id,
        "vat": os.environ["TENANT_TRN"],
    }
)
env.ref("base.user_admin").password = os.environ["ODOO_ADMIN_PASSWORD"]  # noqa: F821
if os.environ.get("ODOO_BASE_URL"):
    params = env["ir.config_parameter"].sudo()  # noqa: F821
    params.set_param("web.base.url", os.environ["ODOO_BASE_URL"].rstrip("/"))
    params.set_param("web.base.url.freeze", "True")
env.cr.commit()  # noqa: F821
print("CASHFLOW_BOOTSTRAP:company=" + company.name)
