"""Owner-only accounts; admin-approved endpoints; encrypted, non-RPC secrets.

The encryption key lives outside the DB: WOOW_MAIL_KEY_FILE, mode 0600/0400.
Back it up separately. No environment/default/generated production key fallback.
"""
import json
import os
import stat
import re
from contextlib import contextmanager
from cryptography.fernet import Fernet
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from . import protocol


def vault():
    path = os.environ.get('WOOW_MAIL_KEY_FILE')
    if not path:
        raise ValidationError(_('Personal mail encryption key is not configured by the operator.'))
    try:
        with open(path, 'rb') as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise ValueError()
            return Fernet(f.read(128).strip())
    except Exception:
        raise ValidationError(_('Personal mail encryption key is unavailable or has unsafe permissions.')) from None


class Provider(models.Model):
    _name = 'woow.personal.provider'
    _description = 'Approved personal mail server'
    name = fields.Char(required=True)
    imap_host = fields.Char(required=True, string='IMAP host')
    imap_port = fields.Integer(string='IMAP port', default=993, required=True)
    smtp_host = fields.Char(required=True, string='SMTP host')
    smtp_port = fields.Integer(string='SMTP port', default=587, required=True)
    smtp_saves_sent = fields.Boolean(string='SMTP provider automatically saves sent mail', default=False)
    smtp_tls = fields.Selection([('starttls', 'STARTTLS'), ('ssl', 'TLS')], string='SMTP encryption', default='starttls', required=True)

    @api.constrains('imap_host', 'smtp_host', 'imap_port', 'smtp_port', 'smtp_tls')
    def _validate_endpoint(self):
        for r in self:
            for host in [r.imap_host, r.smtp_host]:
                if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}', host):
                    raise ValidationError(_('Enter a DNS host name, without a URL or path.'))
            if r.imap_port != 993 or (r.smtp_port, r.smtp_tls) not in [(587, 'starttls'), (465, 'ssl')]:
                raise ValidationError(_('Use IMAP TLS 993 and SMTP STARTTLS 587 or TLS 465.'))

    def write(self, vals):
        if set(vals) & {'imap_host', 'imap_port', 'smtp_host', 'smtp_port', 'smtp_tls'}:
            if self.env['woow.personal.account'].sudo().search_count([('provider_id', 'in', self.ids)]):
                raise ValidationError(_('This server has accounts. Create a new approved server instead of redirecting stored credentials.'))
        return super().write(vals)


class Secret(models.Model):
    _name = 'woow.personal.secret'
    _description = 'Encrypted personal mail credentials (no direct access)'
    account_id = fields.Many2one('woow.personal.account', required=True, ondelete='cascade', index=True)
    ciphertext = fields.Text(required=True)
    _sql_constraints = [('account_unique', 'unique(account_id)', 'One credential per account.')]


class Account(models.Model):
    _name = 'woow.personal.account'
    _description = 'My external mailbox'
    name = fields.Char(required=True)
    user_id = fields.Many2one('res.users', required=True, readonly=True, default=lambda s: s.env.user, ondelete='restrict')
    company_id = fields.Many2one('res.company', required=True, readonly=True, default=lambda s: s.env.company)
    provider_id = fields.Many2one('woow.personal.provider', required=True, ondelete='restrict')
    login = fields.Char(required=True, string='Mailbox email')
    enabled = fields.Boolean(default=False, string='Enable synchronization')
    last_sync = fields.Datetime(readonly=True)
    sync_status = fields.Char(readonly=True, default=lambda s: s.env._('Not synchronized'))
    folder_cursor = fields.Integer(readonly=True)
    folder_ids = fields.One2many('woow.personal.remote.folder', 'account_id', readonly=True)
    sent_folder_id = fields.Many2one('woow.personal.remote.folder', string='Sent folder', domain="[('account_id', '=', id), ('present', '=', True)]")
    _sql_constraints = [('server_login_unique', 'unique(provider_id, login)', 'This mailbox is already registered.')]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if set(vals) & {'last_sync', 'sync_status', 'folder_cursor', 'folder_ids', 'sent_folder_id'}:
                raise AccessError(_('Synchronization fields are protected.'))
            if vals.get('user_id', self.env.uid) != self.env.uid or vals.get('company_id', self.env.company.id) != self.env.company.id:
                raise AccessError(_('Create only your own mailbox.'))
            vals['user_id'] = self.env.uid
            vals['company_id'] = self.env.company.id
            vals['login'] = (vals.get('login') or '').strip().lower()
            if vals.get('enabled'):
                raise ValidationError(_('Save credentials and test the connection before enabling.'))
        result = super().create(vals_list)
        result._check_login()
        return result

    def write(self, vals):
        self._guard()
        if set(vals) - {'name', 'enabled', 'sent_folder_id'}:
            raise AccessError(_('Mailbox identity and synchronization fields cannot be changed.'))
        if vals.get('enabled'):
            for account in self:
                account._credentials()
        if vals.get('sent_folder_id'):
            folder = self.env['woow.personal.remote.folder'].browse(vals['sent_folder_id'])
            folder.check_access('read')
            if len(self) != 1 or folder.account_id != self or not folder.present:
                raise AccessError(_('Select a folder in this mailbox.'))
        return super().write(vals)

    def unlink(self):
        raise ValidationError(_('Disable the account to preserve messages and send evidence.'))

    def _guard(self):
        self.check_access('read')
        if any(r.user_id != self.env.user or r.company_id not in self.env.companies for r in self):
            raise AccessError(_('This is not your mailbox.'))

    def _owner_env(self):
        """Environment for texts stored for, or shown to, the mailbox owner.

        The single language rule of this module. Synchronization and sending run
        from cron without a logged-in user, so the language is the owner's, else
        the company's, else the only active language that is not English. English
        is the last resort, never a silent default on a Chinese-only site.
        """
        self.ensure_one()
        installed = [code for code, unused in self.env['res.lang'].get_installed()]
        owner = self.sudo()
        for code in (owner.user_id.lang, owner.company_id.partner_id.lang):
            if code in installed:
                return self.with_context(lang=code).env
        others = [code for code in installed if code != 'en_US']
        return self.with_context(lang=others[0] if len(others) == 1 else 'en_US').env

    def _check_login(self):
        for account in self:
            value = account.login
            if not re.fullmatch(r'[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+', value):
                raise ValidationError(_('Use a full mailbox email address.'))
            if value.split('@')[0].split('+')[0] in ('ingest', 'bridge', 'submit'):
                raise ValidationError(_('Platform ingest, bridge and submit accounts cannot be personal mailboxes.'))
            if self.env['fetchmail.server'].sudo().with_context(active_test=False).search_count([('user', '=ilike', value)]):
                raise ValidationError(_('This mailbox is already consumed by business fetchmail.'))

    def _credentials(self):
        self.ensure_one()
        self._check_login()
        row = self.env['woow.personal.secret'].sudo().search([('account_id', '=', self.id)], limit=1)
        if not row:
            raise ValidationError(_('Save the mailbox credentials first.'))
        try:
            return json.loads(vault().decrypt(row.ciphertext.encode()))
        except ValidationError:
            raise
        except Exception:
            raise ValidationError(_('Mailbox credentials cannot be decrypted. Contact the operator.')) from None

    @contextmanager
    def _imap(self):
        self.ensure_one()
        secrets = self._credentials()
        with protocol.connect(self.provider_id.imap_host, self.provider_id.imap_port, self.login, secrets['imap']) as client:
            yield client

    def _lock(self):
        self.ensure_one()
        self.env.cr.execute('SELECT id FROM woow_personal_account WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset()

    def action_credentials(self):
        self.ensure_one()
        self._guard()
        return {'type': 'ir.actions.act_window', 'res_model': 'woow.personal.credentials', 'views': [(False, 'form')],
                'target': 'new', 'context': {'default_account_id': self.id}}

    def action_test(self):
        self.ensure_one()
        self._guard()
        try:
            with self._imap() as client:
                protocol.ok(client.noop())
        except Exception:
            raise ValidationError(_('IMAP test failed. Check credentials, TLS trust and connectivity. No mail was fetched or sent.')) from None
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'title': _('IMAP connection verified'), 'type': 'success', 'sticky': False}}

    def action_sync(self):
        self.ensure_one()
        self._guard()
        self._lock()
        try:
            with self.env.cr.savepoint():
                with self._imap() as client:
                    self._sync(client)
        except Exception:
            # Deliberately do not log IMAP/SMTP exceptions: may contain credentials.
            super(Account, self).write({'last_sync': fields.Datetime.now(), 'sync_status': self._owner_env()._('Synchronization failed; check credentials, TLS, server limits and connectivity.')})
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def _sync(self, client):
        Folder = self.env['woow.personal.remote.folder'].sudo()
        seen = []
        for wire, name, role in protocol.folders(client):
            folder = Folder.search([('account_id', '=', self.id), ('wire_name', '=', wire)], limit=1)
            vals = {'name': name, 'role': role, 'present': True}
            if not folder:
                folder = Folder.create(dict(vals, account_id=self.id, wire_name=wire))
            else:
                folder.write(vals)
            seen.append(folder.id)
        absent = Folder.search([('account_id', '=', self.id), ('id', 'not in', seen)])
        absent.write({'present': False})
        self.env['woow.personal.message'].sudo().search([('folder_id', 'in', absent.ids)]).write({'present': False})
        all_folders = Folder.browse(seen).sorted('id')
        # Always check INBOX: Dovecot commonly lists it after five default
        # folders. Rotating all folders delayed incoming mail by another cycle.
        # Keep the same four-folder bound and rotate the remaining folders fairly.
        inbox = all_folders.filtered(lambda f: f.role == 'inbox')[:1]
        rotating = all_folders - inbox
        start = self.folder_cursor % max(1, len(rotating))
        others = (rotating[start:] + rotating[:start])[:4 - len(inbox)]
        selected = inbox + others
        pauses = {folder._sync(client) for folder in selected}
        sent = all_folders.filtered(lambda f: f.role == 'sent')[:1]
        env = self._owner_env()
        vals = {'last_sync': fields.Datetime.now(), 'sync_status': env._('Synchronized batch; remaining mail continues on subsequent runs.'),
                'folder_cursor': start + len(others)}
        if 'storage' in pauses:
            vals['sync_status'] = env._('Downloads paused: attachment storage reserve below 1 GiB. Existing mail flags still synchronize; free capacity to resume.')
        elif 'budget' in pauses:
            vals['sync_status'] = env._('Downloads paused: rolling 24-hour budget of 1 GiB reached. Existing mail flags still synchronize; downloads resume automatically as reservations expire.')
        if not self.sent_folder_id and sent:
            vals['sent_folder_id'] = sent.id
        super(Account, self).write(vals)

    def action_new_folder(self):
        self.ensure_one()
        self._guard()
        return {'type': 'ir.actions.act_window', 'res_model': 'woow.personal.folder.wizard', 'views': [(False, 'form')],
                'target': 'new', 'context': {'default_account_id': self.id}}

    @api.model
    def _cron_sync(self):
        # Each account owns its transaction. Fresh owner env enforces company and
        # record rules; no production account is enabled by installation.
        ids = self.sudo().search([('enabled', '=', True), ('user_id.active', '=', True)], order='last_sync asc, id', limit=20).ids
        for rid in ids:
            with self.env.registry.cursor() as cr:
                env = api.Environment(cr, self.env.uid, {})
                account = env[self._name].browse(rid)
                if account.exists() and account.enabled:
                    account.with_user(account.user_id).with_context(allowed_company_ids=[account.company_id.id]).action_sync()
                    cr.commit()


class Credentials(models.TransientModel):
    _name = 'woow.personal.credentials'
    _description = 'Set mailbox credentials'
    account_id = fields.Many2one('woow.personal.account', required=True, readonly=True)
    # Non-stored input fields: plaintext never enters the transient table/WAL.
    imap_password = fields.Char(string='IMAP password', compute='_empty_passwords', readonly=False, required=True)
    smtp_password = fields.Char(string='SMTP password', compute='_empty_passwords', readonly=False, required=True)
    sealed_input = fields.Text(groups='base.group_no_one')

    def _empty_passwords(self):
        for wizard in self:
            wizard.imap_password = False
            wizard.smtp_password = False

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for original in vals_list:
            vals = dict(original)
            if set(vals) - {'account_id', 'imap_password', 'smtp_password'}:
                raise AccessError(_('Credential input metadata is protected.'))
            vals['account_id'] = vals.get('account_id') or self.default_get(['account_id']).get('account_id')
            account = self.env['woow.personal.account'].browse(vals.get('account_id')).exists()
            if not account:
                raise ValidationError(_('Select your mailbox before setting credentials.'))
            account._guard()
            secrets = {'imap': vals.pop('imap_password', None), 'smtp': vals.pop('smtp_password', None)}
            if not all(secrets.values()):
                raise ValidationError(_('Both credentials are required.'))
            vals['sealed_input'] = vault().encrypt(json.dumps(secrets).encode()).decode()
            prepared.append(vals)
        self.check_access('create')
        return super(Credentials, self.sudo()).create(prepared).with_env(self.env)

    def write(self, vals):
        self.check_access('write')
        if set(vals) - {'imap_password', 'smtp_password'}:
            raise AccessError(_('Credential input metadata is protected.'))
        for wizard in self:
            wizard.account_id._guard()
            secrets = json.loads(vault().decrypt(wizard.sudo().sealed_input.encode()))
            for field, key in [('imap_password', 'imap'), ('smtp_password', 'smtp')]:
                if field in vals:
                    if not vals[field]:
                        raise ValidationError(_('Both credentials are required.'))
                    secrets[key] = vals[field]
            super(Credentials, wizard.sudo()).write({'sealed_input': vault().encrypt(json.dumps(secrets).encode()).decode()})
        return True

    def action_save(self):
        self.ensure_one()
        self.check_access('write')
        account = self.account_id
        account._guard()
        account._lock()
        value = self.sudo().sealed_input
        if not value:
            raise ValidationError(_('Both credentials are required.'))
        Secret = self.env['woow.personal.secret'].sudo()
        row = Secret.search([('account_id', '=', account.id)], limit=1)
        if row:
            row.write({'ciphertext': value})
        else:
            Secret.create({'account_id': account.id, 'ciphertext': value})
        self.unlink()  # Do not leave plaintext in the transient table after saving.
        return {'type': 'ir.actions.act_window_close'}


class FolderWizard(models.TransientModel):
    _name = 'woow.personal.folder.wizard'
    _description = 'Create remote folder'
    account_id = fields.Many2one('woow.personal.account', required=True, readonly=True)
    name = fields.Char(required=True, size=200)

    def action_create(self):
        self.ensure_one()
        self.check_access('read')
        account = self.account_id
        account._guard()
        account._lock()
        try:
            with account._imap() as client:
                protocol.ok(client.create(protocol.quoted(protocol.wire_name(self.name))))
                account._sync(client)
        except Exception:
            raise ValidationError(_('Folder creation result could not be confirmed. Synchronize before trying again.')) from None
        return {'type': 'ir.actions.act_window_close'}
