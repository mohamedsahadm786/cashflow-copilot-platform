# Platform e-mails through Amazon SES (6.6c; 6.6d: the identity lives in the bootstrap).
# Off by default (ses_sender_email = ""): the eks-demo sends platform e-mails through the
# owner's connected Gmail instead (PLATFORM_MAILER=gmail, ADR-043 amendment): SES needs a
# domain of our own to pass DMARC (infra/aws/bootstrap/ses.tf has the why and the switch path).
#
# With a sender address set (GitHub variable SES_SENDER_EMAIL):
#   1. The identity must already exist in the bootstrap (created and verified once there);
#      this env only READS it. Not there -> the plan stops at this data source ("couldn't
#      find SESv2 Email Identity"): run the bootstrap with SES_SENDER_EMAIL first.
#   2. The app role may call ses:SendEmail for THAT identity only, and only From that address
#      (addons_iam.tf, condition ses:FromAddress).
#   3. The app's ConfigMap gets PLATFORM_MAILER=ses + SES_SENDER_EMAIL (gitops_values.sesSender).
#
# SES sandbox (every new account, per Region): mail goes only TO verified addresses, at most
# 200 a day and 1 a second, until AWS grants production access.
#
# Plan/apply roles: reading the identity is ses:GetEmailIdentity (+ its tags): the plan role's
# ReadOnlyAccess and the apply role's EnvSesIdentity statement (bootstrap iam_github.tf).

data "aws_sesv2_email_identity" "sender" {
  count = var.ses_sender_email == "" ? 0 : 1

  email_identity = var.ses_sender_email
}

locals {
  ses_identity_arn = var.ses_sender_email == "" ? "" : data.aws_sesv2_email_identity.sender[0].arn
}
