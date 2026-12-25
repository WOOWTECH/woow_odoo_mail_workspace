"""Private drafts and durable personal send jobs.

Queue -> committed 'sending' BEFORE SMTP. Never automatically retry a sending,
failed, partial or uncertain job. SMTP and SQL cannot be atomic: a crash after
DATA is uncertain, not a reason to send twice. Sent-folder APPEND is separate
from delivery; an archive failure never causes SMTP resend.
"""
import base64
import smtplib
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import getaddresses, make_msgid, formatdate
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from . import protocol


class Outbox(models.Model):
    _name = 'woow.personal.outbox'
    _description = 'Personal draft and delivery record'
    _rec_name = 'subject'
    _order = 'create_date desc, id desc'
    account_id = fields.Many2one('woow.personal.account', required=True, ondelete='restrict')
    user_id = fields.Many2one('res.users', required=True, readonly=True, default=lambda s: s.env.user, index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    subject = fields.Char(required=True)
    recipient_text = fields.Char(string='To')
    body = fields.Html(sanitize_style=True)
    reply_identifier = fields.Char()
    attachment_ids = fields.Many2many('ir.attachment')
    state = fields.Selection([('draft', 'Draft'), ('queued', 'Waiting to send'), ('sending', 'Sending'),
                              ('accepted', 'Accepted by SMTP'), ('partial', 'Partially refused'),
                              ('failed', 'Failed'), ('uncertain', 'Uncertain; do not resend')], default='draft', required=True, readonly=True)
    queued_at = fields.Datetime(readonly=True)
    attempted_at = fields.Datetime(readonly=True)
    finished_at = fields.Datetime(readonly=True)
    accepted_count = fields.Integer(readonly=True)
    refused_count = fields.Integer(readonly=True)
    status_note = fields.Char(readonly=True)
    archive_status = fields.Selection([('pending', 'Pending'), ('saved', 'Saved to Sent'),
                                      ('provider', 'Managed by provider'), ('unconfirmed', 'Unconfirmed; check Sent folder')], readonly=True)
    message_identifier = fields.Char(readonly=True)
    # No attachment tokens or globally reachable mail.message for private mail.
    wire_data = fields.Binary(attachment=False, readonly=True, groups='base.group_no_one')
    envelope_recipients = fields.Text(readonly=True, groups='base.group_no_one')

    @api.model_create_multi
    def create(self, vals_list):
        allowed = {'account_id', 'subject', 'recipient_text', 'body', 'reply_identifier', 'attachment_ids'}
        for vals in vals_list:
            if set(vals) - allowed:
                raise AccessError(_('Delivery metadata is protected.'))
            account = self.env['woow.personal.account'].browse(vals.get('account_id'))
            account._guard()
            vals['user_id'] = self.env.uid
        records = super().create(vals_list)
        records._attachments_allowed()
        return records

    def write(self, vals):
        self.check_access('write')
        if any(r.state != 'draft' for r in self) or set(vals) - {'subject', 'recipient_text', 'body', 'reply_identifier', 'attachment_ids'}:
            raise AccessError(_('Only an unsent draft can be edited.'))
        result = super().write(vals)
        self._attachments_allowed()
        return result

    def unlink(self):
        if any(r.state != 'draft' for r in self):
            raise ValidationError(_('Delivery evidence cannot be deleted.'))
        return super().unlink()

    def _attachments_allowed(self):
        for r in self:
            r.attachment_ids.check_access('read')
            if any(a.res_model != r._name or a.res_id != r.id or a.create_uid != self.env.user for a in r.attachment_ids):
                raise AccessError(_('Only files uploaded to this draft can be attached.'))

    def _set(self, vals):
        return super(Outbox, self.sudo()).write(vals)

    def action_queue(self):
        self.ensure_one()
        self.check_access('write')
        self.account_id._guard()
        self.env.cr.execute('SELECT id FROM woow_personal_outbox WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset()
        if self.state != 'draft':
            raise ValidationError(_('Already submitted; no duplicate send was created.'))
        if not self.account_id.enabled:
            raise ValidationError(_('Enable this mailbox before sending.'))
        self.account_id._credentials()
        self._attachments_allowed()
        text = self.recipient_text or ''
        if any(c in text for c in '\r\n\x00'):
            raise ValidationError(_('Invalid recipient header.'))
        addresses = list(dict.fromkeys(address for name, address in getaddresses([text])))
        if not 1 <= len(addresses) <= 50 or any('@' not in a or any(c.isspace() for c in a) for a in addresses):
            raise ValidationError(_('Enter between 1 and 50 valid email addresses.'))
        msg = EmailMessage(policy=SMTP)
        try:
            msg['From'] = self.account_id.login
            msg['To'] = text
            msg['Subject'] = self.subject
            msg['Date'] = formatdate(localtime=False)
            msg['Message-ID'] = make_msgid(domain=self.account_id.login.split('@')[1])
            if self.reply_identifier:
                msg['In-Reply-To'] = self.reply_identifier
                msg['References'] = self.reply_identifier
            from odoo.tools import html2plaintext
            msg.set_content(html2plaintext(self.body or ''))
            msg.add_alternative(str(self.body or ''), subtype='html')
            for attachment in self.attachment_ids:
                maintype, subtype = (attachment.mimetype or 'application/octet-stream').split('/', 1)
                msg.add_attachment(attachment.raw, maintype=maintype, subtype=subtype, filename=attachment.name)
            raw = msg.as_bytes()
        except Exception:
            raise ValidationError(_('Message headers or attachments are invalid.')) from None
        if len(raw) > protocol.LIMIT:
            raise ValidationError(_('The encoded message must not exceed 20 MiB.'))
        self._set({'wire_data': base64.b64encode(raw), 'envelope_recipients': '\n'.join(addresses),
                   'message_identifier': msg['Message-ID'], 'state': 'queued', 'queued_at': fields.Datetime.now(),
                   'status_note': self.account_id._owner_env()._('Waiting for the personal mail scheduler.'), 'archive_status': 'pending'})
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def _deliver(self):
        """Only called after a committed sending marker, never from public RPC."""
        self.ensure_one()
        assert self.state == 'sending'
        account = self.account_id
        env = account._owner_env()
        client = None
        phase = 'connect'
        try:
            account.with_user(account.user_id).with_context(allowed_company_ids=[account.company_id.id])._guard()
            if not account.enabled or not account.user_id.active:
                raise ValidationError(_('This mailbox is disabled.'))
            credentials = account._credentials()
            server = account.provider_id
            if server.smtp_tls == 'ssl':
                client = smtplib.SMTP_SSL(server.smtp_host, server.smtp_port, timeout=20, context=protocol.tls_context())
            else:
                client = smtplib.SMTP(server.smtp_host, server.smtp_port, timeout=20)
                client.ehlo()
                client.starttls(context=protocol.tls_context())
                client.ehlo()
            client.login(account.login, credentials['smtp'])
            phase = 'data'
            recipients = self.sudo().envelope_recipients.splitlines()
            refused = client.sendmail(account.login, recipients, base64.b64decode(self.sudo().wire_data))
            self._set({'state': 'partial' if refused else 'accepted', 'accepted_count': len(recipients) - len(refused),
                       'refused_count': len(refused), 'finished_at': fields.Datetime.now(),
                       'status_note': env._('SMTP accepted all or some recipients. This does not prove inbox placement or reading.')})
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
            self._set({'state': 'failed', 'finished_at': fields.Datetime.now(), 'status_note': env._('SMTP explicitly refused delivery. No automatic retry.')})
        except Exception:
            self._set({'state': 'uncertain' if phase == 'data' else 'failed', 'finished_at': fields.Datetime.now(),
                       'status_note': env._('Delivery could not be confirmed. Check the server before sending again.') if phase == 'data' else env._('Connection, TLS or login failed. No automatic retry.')})
        finally:
            if client:
                try:
                    client.quit()
                except Exception:
                    pass

    def _archive(self):
        self.ensure_one()
        if self.state not in ('accepted', 'partial'):
            return
        account = self.account_id
        if account.provider_id.smtp_saves_sent:
            self._set({'archive_status': 'provider'})
            return
        folder = account.sent_folder_id
        try:
            if not folder or not folder.present:
                raise ValueError('Select a Sent folder')
            with account._imap() as client:
                protocol.ok(client.append(protocol.quoted(folder.wire_name), '(\\Seen)', None, base64.b64decode(self.sudo().wire_data)))
            self._set({'archive_status': 'saved'})
        except Exception:
            self._set({'archive_status': 'unconfirmed'})

    @api.model
    def _cron_send(self):
        # Orphaned sends are never picked for resend, even after worker crashes.
        stale = self.sudo().search([('state', '=', 'sending'), ('attempted_at', '<', fields.Datetime.subtract(fields.Datetime.now(), minutes=10))])
        for job in stale:
            job._set({'state': 'uncertain', 'status_note': job.account_id._owner_env()._('Worker interrupted; inspect server evidence before any resend.')})
        self.env.cr.commit()
        for unused in range(10):
            with self.env.registry.cursor() as cr:
                env = api.Environment(cr, self.env.uid, {})
                cr.execute("""SELECT o.id FROM woow_personal_outbox o JOIN woow_personal_account a ON a.id=o.account_id
                    JOIN res_users u ON u.id=a.user_id WHERE o.state='queued' AND a.enabled AND u.active
                    ORDER BY o.id FOR UPDATE OF o SKIP LOCKED LIMIT 1""")
                row = cr.fetchone()
                if not row:
                    break
                job = env[self._name].browse(row[0])
                job._set({'state': 'sending', 'attempted_at': fields.Datetime.now(), 'status_note': job.account_id._owner_env()._('SMTP attempt started.')})
                cr.commit()  # Durable ambiguity marker before external side effect.
                job._deliver()
                cr.commit()  # Preserve delivery verdict even if APPEND crashes.
                job._archive()
                cr.commit()
