import base64
import shutil
from datetime import timezone
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from html import escape
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import html_sanitize, html2plaintext
from odoo.tools import config
from . import protocol


class RemoteFolder(models.Model):
    _name = 'woow.personal.remote.folder'
    _description = 'Personal IMAP folder'
    _order = 'name, id'
    account_id = fields.Many2one('woow.personal.account', required=True, ondelete='restrict', index=True)
    user_id = fields.Many2one(related='account_id.user_id', store=True, index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    name = fields.Char(required=True)
    wire_name = fields.Char(required=True)
    role = fields.Char()
    present = fields.Boolean(default=True)
    uidvalidity = fields.Char()
    last_uid = fields.Char(default='0')
    flags_cursor = fields.Integer(default=0)
    _sql_constraints = [('account_folder_unique', 'unique(account_id, wire_name)', 'Folder already indexed.')]

    def _sync(self, client):
        self.ensure_one()
        Message = self.env['woow.personal.message'].sudo()
        validity = protocol.select(client, self.wire_name)
        if validity != self.uidvalidity:
            Message.search([('folder_id', '=', self.id)]).write({'present': False})
            self.write({'uidvalidity': validity, 'last_uid': '0', 'flags_cursor': 0})
        existing = protocol.uids(client)
        local = Message.search([('folder_id', '=', self.id), ('uidvalidity', '=', validity)])
        # Missing remote messages remain as local evidence, never deleted.
        local.filtered(lambda m: int(m.uid) not in existing and m.present).write({'present': False})
        # last_uid is the contiguous historical checkpoint, not the newest
        # downloaded UID. Reserve half the batch for recent mail so a large
        # initial import cannot hide today's messages for hours or days.
        indexed = {int(row.uid) for row in local}
        checkpoint = int(self.last_uid or 0)
        pending = sorted(uid for uid in existing - indexed if uid > checkpoint)
        new = pending if len(pending) <= 50 else list(reversed(pending[-25:])) + pending[:25]
        # Poll flags only for indexed messages. Remote-only historical UIDs
        # have no local state to refresh and must not delay current messages.
        # Newly fetched messages already receive flags through `new` below.
        ordered = sorted({int(row.uid) for row in local} & existing)
        start = self.flags_cursor % max(1, len(ordered))
        flag_ids = (ordered[start:] + ordered[:start])[:200]
        meta = protocol.metadata(client, set(new) | set(flag_ids))
        paused = None
        owner_env = self.account_id._owner_env()
        for uid in new:
            if uid not in meta:
                break
            size, flags = meta[uid]
            row = local.filtered(lambda m: m.uid == str(uid))[:1]
            values = {'account_id': self.account_id.id, 'folder_id': self.id, 'uid': str(uid),
                      'uidvalidity': validity, 'is_read': b'\\seen' in flags, 'present': True,
                      'size': size}
            if size > protocol.LIMIT:
                values.update(subject=owner_env._('Message exceeds 20 MiB; open in your mail provider'), body='', body_text='', downloaded=False)
                raw = None
            else:
                # Preserve a reserve on the actual attachment filesystem.
                if shutil.disk_usage(config['data_dir']).free < 1024 ** 3 + 3 * size:
                    paused = 'storage'
                    break
                if not self.env['woow.personal.download.budget']._reserve(self.account_id.id, size):
                    paused = 'budget'
                    break
                raw = protocol.raw_message(client, uid, expected_size=size)
                if raw is None:
                    break
                values.update(Message.with_context(lang=owner_env.lang)._decode(raw))
            if not row:
                row = Message.create(values)
                if raw:
                    row._attachments(raw)
            else:
                row.write(values)
            indexed.add(uid)
        # Never jump over an undownloaded historical UID after fetching recent
        # mail first. A failed/disappeared FETCH therefore remains retryable.
        for uid in sorted(uid for uid in existing if uid > checkpoint):
            if uid not in indexed:
                break
            checkpoint = uid
        self.write({'last_uid': str(checkpoint)})
        for row in local:
            if int(row.uid) in meta:
                row.write({'is_read': b'\\seen' in meta[int(row.uid)][1], 'present': True})
        self.write({'flags_cursor': start + len(flag_ids)})
        return paused


class PersonalMessage(models.Model):
    _name = 'woow.personal.message'
    _description = 'Private mailbox message'
    _order = 'date desc, id desc'
    _rec_name = 'subject'
    account_id = fields.Many2one('woow.personal.account', required=True, ondelete='restrict', index=True)
    user_id = fields.Many2one(related='account_id.user_id', store=True, index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    folder_id = fields.Many2one('woow.personal.remote.folder', required=True, ondelete='restrict', index=True)
    uidvalidity = fields.Char(required=True)
    uid = fields.Char(required=True)
    subject = fields.Char()
    sender = fields.Char()
    recipients = fields.Char()
    reply_to = fields.Char()
    message_identifier = fields.Char()
    date = fields.Datetime()
    body = fields.Html(sanitize_style=True)
    body_text = fields.Text()
    is_read = fields.Boolean()
    present = fields.Boolean(default=True)
    downloaded = fields.Boolean(default=True)
    size = fields.Integer()
    attachment_ids = fields.Many2many('ir.attachment')
    _sql_constraints = [('remote_uid_unique', 'unique(folder_id, uidvalidity, uid)', 'This message is already indexed.')]

    @api.model
    def _decode(self, raw):
        mail = BytesParser(policy=policy.default).parsebytes(raw)
        body = mail.get_body(preferencelist=('html', 'plain'))
        try:
            content = body.get_content() if body else ''
        except (LookupError, UnicodeError):
            content = (body.get_payload(decode=True) or b'').decode('utf-8', errors='replace')
        if not isinstance(content, str):
            content = ''
        if body and body.get_content_type() == 'text/plain':
            content = '<pre>' + escape(content) + '</pre>'
        date = fields.Datetime.now()
        try:
            parsed = parsedate_to_datetime(str(mail.get('Date', '')))
            if parsed.tzinfo:
                parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
            date = parsed
        except (TypeError, ValueError, OverflowError):
            pass
        content = str(html_sanitize(content, sanitize_style=True))
        return {'subject': str(mail.get('Subject', self.env._('(No subject)')))[:1000],
                'sender': str(mail.get('From', ''))[:2000], 'recipients': str(mail.get('To', ''))[:4000],
                'reply_to': str(mail.get('Reply-To', mail.get('From', '')))[:2000],
                'message_identifier': str(mail.get('Message-ID', ''))[:1000], 'date': date,
                'body': content, 'body_text': html2plaintext(content), 'downloaded': True}

    def _attachments(self, raw):
        mail = BytesParser(policy=policy.default).parsebytes(raw)
        for part in mail.walk():
            if part.is_multipart() or not part.get_filename():
                continue
            data = part.get_payload(decode=True)
            if data is None:
                continue
            attachment = self.env['ir.attachment'].sudo().create({
                'name': str(part.get_filename())[:255], 'raw': data, 'mimetype': part.get_content_type(),
                'res_model': self._name, 'res_id': self.id, 'public': False})
            self.attachment_ids = [(4, attachment.id)]

    def _owner(self):
        self.ensure_one()
        self.check_access('read')
        self.account_id._guard()
        if not self.present:
            raise ValidationError(_('This copy is no longer present in the remote folder. Synchronize again.'))

    def _seen(self, seen):
        self._owner()
        self.account_id._lock()
        try:
            with self.account_id._imap() as client:
                protocol.check_identity(client, self.folder_id.wire_name, self.uidvalidity, int(self.uid))
                protocol.store_seen(client, int(self.uid), seen)
        except Exception:
            raise ValidationError(_('Read state could not be confirmed. Synchronize before retrying.')) from None
        self.sudo().write({'is_read': seen})
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_read(self):
        return self._seen(True)

    def action_unread(self):
        return self._seen(False)

    def action_move(self):
        self._owner()
        return {'type': 'ir.actions.act_window', 'res_model': 'woow.personal.move', 'views': [(False, 'form')],
                'target': 'new', 'context': {'default_message_id': self.id, 'default_account_id': self.account_id.id}}

    def _compose(self, forward=False):
        self._owner()
        vals = {'account_id': self.account_id.id, 'subject': ('Fwd: ' if forward else 'Re: ') + (self.subject or ''),
                'body': '<p><br></p><blockquote>' + escape(self.body_text or '').replace('\n', '<br/>') + '</blockquote>',
                'recipient_text': '' if forward else self.reply_to,
                'reply_identifier': '' if forward else self.message_identifier}
        draft = self.env['woow.personal.outbox'].create(vals)
        if forward:
            for attachment in self.attachment_ids:
                copied = attachment.copy({'res_model': draft._name, 'res_id': draft.id, 'public': False, 'access_token': False})
                draft.attachment_ids = [(4, copied.id)]
        return {'type': 'ir.actions.act_window', 'res_model': draft._name, 'res_id': draft.id,
                'views': [(False, 'form')], 'target': 'current'}

    def action_reply(self):
        return self._compose()

    def action_forward(self):
        return self._compose(True)


class MoveWizard(models.TransientModel):
    _name = 'woow.personal.move'
    _description = 'Move personal email'
    message_id = fields.Many2one('woow.personal.message', required=True, readonly=True)
    account_id = fields.Many2one('woow.personal.account', required=True, readonly=True)
    folder_id = fields.Many2one('woow.personal.remote.folder', required=True, domain="[('account_id', '=', account_id), ('present', '=', True)]")

    def action_move(self):
        self.ensure_one()
        self.check_access('read')
        message = self.message_id
        message._owner()
        target = self.folder_id
        target.check_access('read')
        if target.account_id != message.account_id or target == message.folder_id or not target.present:
            raise ValidationError(_('Select another folder in the same mailbox.'))
        message.account_id._lock()
        try:
            with message.account_id._imap() as client:
                protocol.check_identity(client, message.folder_id.wire_name, message.uidvalidity, int(message.uid))
                protocol.move(client, int(message.uid), target.wire_name)
        except Exception:
            raise ValidationError(_('Move result is unconfirmed or UID MOVE is unsupported. Synchronize before retrying.')) from None
        message.sudo().write({'present': False})
        return {'type': 'ir.actions.act_window_close'}
