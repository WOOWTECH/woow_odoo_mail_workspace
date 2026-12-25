"""Read-only delivery evidence, after workspace message authorization.

SMTP 'sent' is a handoff, not inbox placement or a read receipt. Native email
notifications survive mail.mail auto_delete. Missing evidence stays unknown.
Never return raw SMTP errors, recipient addresses, or credentials here.
"""
from collections import Counter

from odoo import api, models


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
            code, label = "unknown", "狀態無法確認"
        elif len(counts) > 1:
            code, label = "mixed", "部分狀態不同"
            if counts["exception"] or counts["bounce"]:
                label = "部分寄送異常"
        else:
            code = states[0]
            label = {"ready": "等待寄送", "process": "寄送中", "pending": "等待寄送",
                     "sent": "已交給寄信伺服器", "exception": "寄送失敗",
                     "bounce": "已退信", "canceled": "已取消"}.get(code, "狀態無法確認")
        return {"code": code, "label": label, "counts": dict(counts),
                "scope": "all" if owner or admin else "self",
                "hint": "依 Odoo 寄件紀錄；不代表已進入收件匣或已閱讀。"}

    @api.model
    def _summary(self, message, state=None):
        result = super()._summary(message, state)
        result["delivery"] = self._delivery(message)
        return result
