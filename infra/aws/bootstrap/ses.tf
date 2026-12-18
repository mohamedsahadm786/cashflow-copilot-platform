# The SES sender identity for platform e-mails (6.6c; moved here in 6.6d, ADR-043 amendment).
# Off by default (ses_sender_email = ""). Kept between sessions, so it is verified ONCE (the
# owner clicks SES's verification e-mail once), instead of a new identity per `up`.
#
# Not used by the demo yet: SES needs a domain of our own. A From address @gmail.com sent by
# SES fails DMARC at the receiver (the From domain is aligned with neither SES's SPF nor its
# DKIM domain; Google's sender guidelines: "Don't impersonate Gmail From: headers"), so until a
# domain exists the app sends through the owner's Gmail (PLATFORM_MAILER=gmail). The switch
# path: buy a domain -> an SES DOMAIN identity here with Easy DKIM (its 3 CNAMEs in Route 53)
# -> ses_sender_email = noreply@<domain> here and in the demo env -> PLATFORM_MAILER=ses.
#
# The demo env only READS it (data "aws_sesv2_email_identity", envs/demo/ses.tf) for the app
# role's ses:SendEmail permission; it never creates or deletes it.
#
# Re-running the bootstrap: pass the same SES_SENDER_EMAIL each time
# (scripts/cloudshell_bootstrap.sh), or the plan removes the identity.

variable "ses_sender_email" {
  description = "Optional: the address platform e-mails would come from through SES, as an SES e-mail identity kept between sessions. Empty = none. Personal data: give it only at bootstrap time (SES_SENDER_EMAIL), never commit it."
  type        = string
  default     = ""

  validation {
    condition     = var.ses_sender_email == "" || can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.ses_sender_email))
    error_message = "ses_sender_email must be an e-mail address (or empty for no SES)."
  }
}

resource "aws_sesv2_email_identity" "sender" {
  count = var.ses_sender_email == "" ? 0 : 1

  email_identity = var.ses_sender_email
}

output "ses_sender_identity_arn" {
  description = "The SES sender identity (empty when ses_sender_email is empty): SES e-mails its address a verification link once."
  value       = var.ses_sender_email == "" ? "" : aws_sesv2_email_identity.sender[0].arn
}
