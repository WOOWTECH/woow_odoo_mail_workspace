"""Read-only delivery evidence, after workspace message authorization.

SMTP 'sent' is a handoff, not inbox placement or a read receipt. Native email
notifications survive mail.mail auto_delete. Missing evidence stays unknown.
Never return raw SMTP errors, recipient addresses, or credentials here.
"""
from collections import Counter

from odoo import api, models
from odoo.tools.translate import LazyTranslate

_lt = LazyTranslate(__name__)

UNKNOWN_LABEL = _lt("Status unknown")
STATUS_LABELS = {
    "ready": _lt("Waiting to be sent"),
    "process": _lt("Sending"),
    "pending": _lt("Waiting to be sent"),
    "sent": _lt("Handed to the mail server"),
    "exception": _lt("Delivery failed"),
    "bounce": _lt("Bounced"),
    "canceled": _lt("Canceled"),
}


class WorkspaceDelivery(models.AbstractModel):
    _inherit = "woow.mail.workspace"

    @api.model
    def _delivery(self, message):
        # Caller has authorized this message. Only author/admin see the overall
        # delivery verdict; a recipient sees evidence for their own address.
        owner = message.author_id == self.env.user.partner_id
        admin = self.env.user.has_group("base.group_system")
        domain = [("mail_message_id", "=", message.id), ("notification_type", "=", "email")]
        if not (owner or admin):
            domain += [("res_partner_id", "=", self.env.user.partner_id.id)]
        notifications = self.env["mail.notification"].sudo().search(domain)
        states = list(notifications.mapped("notification_status"))
        # Direct email_outgoing messages need not have notification rows.
        if not states and (owner or admin):
            mapping = {"outgoing": "ready", "sent": "sent", "exception": "exception", "cancel": "canceled"}
            states = [mapping.get(m.state, "unknown") for m in
                      self.env["mail.mail"].sudo().search([("mail_message_id", "=", message.id)])]
        counts = Counter(states)
        if not states:
            code, label = "unknown", UNKNOWN_LABEL
        elif len(counts) > 1:
            code, label = "mixed", _lt("Mixed statuses")
            if counts["exception"] or counts["bounce"]:
                label = _lt("Some deliveries failed")
        else:
            code = states[0]
            label = STATUS_LABELS.get(code, UNKNOWN_LABEL)
        return {"code": code, "label": self.env._(label), "counts": dict(counts),
                "scope": "all" if owner or admin else "self",
                "hint": self.env._("Based on Odoo's sending records; this does not mean the message reached the inbox or was read.")}

    @api.model
    def _summary(self, message, state=None):
        result = super()._summary(message, state)
        result["delivery"] = self._delivery(message)
        return result
