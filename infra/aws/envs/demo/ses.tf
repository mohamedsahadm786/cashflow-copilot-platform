# Invitation e-mails through Amazon SES (6.6c, ADR-043). Off by default (ses_sender_email = ""):
# the app then shows each invitation link for the admin to hand over, so onboarding never
# waits for e-mail.
#
# With a sender address set:
#   1. Terraform creates the SES v2 e-mail identity; SES sends a verification e-mail to that
#      address, and the owner clicks its link (runbook docs/runbooks/aws.md, "SES").
#   2. The app role may call ses:SendEmail for THAT identity only, and only From that address
#      (addons_iam.tf, condition ses:FromAddress).
#   3. The app's ConfigMap gets PLATFORM_MAILER=ses + SES_SENDER_EMAIL (gitops_values.sesSender).
#
# SES sandbox (every new account, per Region): mail goes only TO verified addresses, at most
# 200 a day and 1 a second, until AWS grants production access (SES console -> Account
# dashboard -> Request production access). The runbook covers both.
#
# Plan/apply roles: the plan role's ReadOnlyAccess covers ses:GetEmailIdentity; the apply role
# needs the SES statement added to infra/aws/bootstrap/iam_github.tf in 6.6c (a bootstrap
# re-run in CloudShell, BEFORE the first apply that sets ses_sender_email).

resource "aws_sesv2_email_identity" "sender" {
  count = var.ses_sender_email == "" ? 0 : 1

  email_identity = var.ses_sender_email
}

locals {
  ses_identity_arn = (
    var.ses_sender_email == ""
    ? ""
    : "arn:${local.partition}:ses:${var.region}:${local.account_id}:identity/${var.ses_sender_email}"
  )
}
