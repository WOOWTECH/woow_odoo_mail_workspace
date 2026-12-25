import base64
import os
import tempfile
import smtplib
from contextlib import contextmanager
from unittest.mock import patch
from cryptography.fernet import Fernet
from odoo import Command
from odoo.tests import TransactionCase, tagged, new_test_user
from odoo.exceptions import AccessError, ValidationError
from ..models import protocol
from ..models import download_budget

RAW = b'Subject: Private hello\r\nFrom: sender@example.invalid\r\nTo: alice@example.invalid\r\nMessage-ID: <fixture@example.invalid>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nPrivate body'


class IMAP:
    capabilities = (b'IMAP4REV1', b'MOVE')
    def __init__(self):
        self.validity = b'11'
        self.mail = {1: RAW, 2: RAW.replace(b'hello', b'world')}
        self.read = set()
        self.calls = []
        self.selected = ''
        self.append_fail = False
    def list(self):
        return 'OK', [b'(\\HasNoChildren) "/" "INBOX"', b'(\\Sent) "/" "Sent"']
    def select(self, name, readonly=True):
        self.selected = name
        self.calls.append(('select', name, readonly))
        return 'OK', [b'2']
    def response(self, name):
        return name, [self.validity]
    def uid(self, command, *args):
        self.calls.append((command, *args))
        if command == 'SEARCH':
            if args[1] == 'UID':
                return 'OK', [str(args[2]).encode() if int(args[2]) in self.mail else b'']
            return 'OK', [b' '.join(str(i).encode() for i in self.mail)]
        if command == 'FETCH':
            ids = [int(x) for x in args[0].split(',')]
            if 'BODY.PEEK' in args[1]:
                return 'OK', [(f'1 (UID {ids[0]} BODY[] {{{len(self.mail[ids[0]])}}}'.encode(), self.mail[ids[0]]), b')'] if ids[0] in self.mail else []
            return 'OK', [(f'{i} (UID {i} FLAGS ('.encode() + (b'\\Seen' if i in self.read else b'') + f') RFC822.SIZE {len(self.mail[i])})'.encode()) for i in ids if i in self.mail]
        if command == 'STORE':
            if args[1].startswith('+'):
                self.read.add(int(args[0]))
            else:
                self.read.discard(int(args[0]))
            return 'OK', [b'']
        if command == 'MOVE':
            self.mail.pop(int(args[0]), None)
            return 'OK', [b'']
        raise AssertionError(command)
    def append(self, *args):
        self.calls.append(('APPEND', *args[:3]))
        if self.append_fail:
            raise OSError('sensitive server response')
        return 'OK', [b'']
    def capability(self):
        return 'OK', [b' '.join(self.capabilities)]
    def noop(self):
        return 'OK', [b'']


class SMTP:
    def __init__(self, outcome=None):
        self.outcome = outcome
        self.sent = 0
        self.context = None
    def ehlo(self): pass
    def starttls(self, context): self.context = context
    def login(self, user, password): pass
    def quit(self): pass
    def sendmail(self, *args):
        self.sent += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome or {}


@tagged('post_install', '-at_install')
class TestPersonal(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Assertions read the English source; English may be inactive on a zh_TW database.
        cls.env['res.lang']._activate_lang('en_US')
        ctx = cls.env(context={**cls.env.context, 'no_reset_password': True})
        cls.alice = new_test_user(ctx, login='personal-alice', groups='base.group_user', lang='en_US', email='alice@example.invalid')
        cls.bob = new_test_user(ctx, login='personal-bob', groups='base.group_user', email='bob@example.invalid')
        cls.admin = new_test_user(ctx, login='personal-admin', groups='base.group_system')
        cls.provider = cls.env['woow.personal.provider'].create({'name': 'Synthetic', 'imap_host': 'imap.example.invalid', 'smtp_host': 'smtp.example.invalid'})
        cls.account = cls.env['woow.personal.account'].with_user(cls.alice).create({'name': 'Alice', 'login': 'alice@example.invalid', 'provider_id': cls.provider.id})

    def setUp(self):
        super().setUp()
        self.imap = IMAP()
        self.temp = tempfile.NamedTemporaryFile()
        self.temp.write(Fernet.generate_key()); self.temp.flush()
        self.key_patch = patch.dict(os.environ, {'WOOW_MAIL_KEY_FILE': self.temp.name})
        self.key_patch.start()
        self.addCleanup(self.temp.close)
        self.addCleanup(self.key_patch.stop)
        wizard = self.env['woow.personal.credentials'].with_user(self.alice).create({'account_id': self.account.id, 'imap_password': 'synthetic-secret', 'smtp_password': 'synthetic-secret'})
        wizard.action_save()
        self.account.write({'enabled': True})
        self.budget_patch = patch.object(type(self.env['woow.personal.download.budget']), '_reserve', return_value=True)
        self.budget_patch.start()
        self.addCleanup(self.budget_patch.stop)

    @contextmanager
    def connection(self):
        @contextmanager
        def fake(account):
            yield self.imap
        with patch.object(type(self.account), '_imap', fake):
            yield

    def sync(self):
        with self.connection():
            self.account.action_sync()
        self.assertIn('Synchronized batch', self.account.sync_status)
        return self.env['woow.personal.message'].with_user(self.alice).search([('account_id', '=', self.account.id)])

    def draft(self, **vals):
        return self.env['woow.personal.outbox'].with_user(self.alice).create({'account_id': self.account.id, 'subject': 'Synthetic send', 'recipient_text': 'recipient@example.invalid', 'body': '<p>No real delivery</p>', **vals})

    def send(self, outcome=None):
        draft = self.draft()
        draft.action_queue()
        draft._set({'state': 'sending'})
        smtp = SMTP(outcome)
        with patch('smtplib.SMTP', return_value=smtp):
            draft._deliver()
        return draft, smtp

    def test_move_queries_authenticated_capabilities(self):
        # imaplib caches the pre-login greeting. Real Dovecot advertises MOVE
        # only after LOGIN, so reading client.capabilities alone rejects it.
        self.imap.capabilities = (b'IMAP4REV1',)
        with patch.object(self.imap, 'capability', return_value=('OK', [b'IMAP4rev1 UIDPLUS MOVE'])) as query:
            protocol.move(self.imap, 1, 'Sent')
        query.assert_called_once()
        self.assertNotIn(1, self.imap.mail)

    def test_inbox_each_batch_with_other_folders_fair(self):
        # Real Dovecot LIST order measured during mailcow acceptance: INBOX last.
        names = ['Trash', 'Archive', 'Sent', 'Drafts', 'Junk', 'INBOX']
        listing = [b'(\\HasNoChildren) "/" "' + name.encode() + b'"' for name in names]
        visited = set()
        with patch.object(self.imap, 'list', return_value=('OK', listing)):
            for unused in range(4):
                self.imap.calls.clear()
                self.sync()
                selected = [call[1] for call in self.imap.calls if call[0] == 'select']
                self.assertEqual(selected.count('"INBOX"'), 1,
                                 'Inbox must be checked every scheduled batch')
                self.assertLessEqual(len(selected), 4)
                visited.update(selected)
        self.assertEqual(visited, {'"' + name + '"' for name in names},
                         'Prioritizing INBOX must not starve other folders')

    def test_owner_only_even_odoo_admin(self):
        messages = self.sync()
        for user in (self.bob, self.admin):
            self.assertFalse(self.env['woow.personal.message'].with_user(user).search([('id', 'in', messages.ids)]))
            with self.assertRaises(AccessError):
                self.account.with_user(user).action_sync()
            with self.assertRaises(AccessError):
                messages[:1].with_user(user).action_read()

    def test_platform_ingest_and_fetchmail_are_rejected(self):
        for login in ('ingest@example.invalid', 'submit@example.invalid', 'bridge+tag@example.invalid'):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.env['woow.personal.account'].with_user(self.alice).create({'name': 'Forbidden', 'login': login, 'provider_id': self.provider.id})
        self.env['fetchmail.server'].create({'name': 'Business', 'user': 'business@example.invalid', 'server_type': 'imap', 'server': 'imap.example.invalid', 'active': False})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env['woow.personal.account'].with_user(self.alice).create({'name': 'Forbidden', 'login': 'business@example.invalid', 'provider_id': self.provider.id})

    def test_credentials_encrypted_and_no_acl(self):
        secret = self.env['woow.personal.secret'].search([('account_id', '=', self.account.id)])
        self.assertNotIn('synthetic-secret', secret.ciphertext)
        with self.assertRaises(AccessError):
            secret.with_user(self.alice).read(['ciphertext'])
        with self.assertRaises(AccessError):
            secret.with_user(self.admin).read(['ciphertext'])
        self.assertFalse(self.env['woow.personal.credentials'].search([('account_id', '=', self.account.id)]))

    def test_key_required_and_permissions_checked(self):
        with patch.dict(os.environ, {'WOOW_MAIL_KEY_FILE': ''}):
            with self.assertRaises(ValidationError): self.account._credentials()
        os.chmod(self.temp.name, 0o644)
        with self.assertRaises(ValidationError): self.account._credentials()

    def test_provider_cannot_redirect_existing_credentials(self):
        with self.assertRaises(ValidationError): self.provider.write({'imap_host': 'other.example.invalid'})
        with self.assertRaises(AccessError): self.provider.with_user(self.alice).write({'name': 'Changed'})
        with self.assertRaises(AccessError): self.account.write({'login': 'bob@example.invalid'})

    def test_sync_idempotent_and_does_not_mark_read(self):
        first = self.sync()
        self.assertEqual(len(first), 4)
        self.assertEqual(first.ids, self.sync().ids)
        self.assertFalse(self.imap.read)
        self.assertFalse(any(c[0] == 'STORE' for c in self.imap.calls))
        self.assertTrue(all(c[2] for c in self.imap.calls if c[0] == 'select'))

    def test_stored_status_uses_owner_language_without_user_context(self):
        self.env['res.lang']._activate_lang('zh_TW')
        self.alice.lang = 'zh_TW'
        self.assertNotIn('lang', self.account.env.context)
        with self.connection():
            self.account.action_sync()
        self.assertEqual(self.account.sync_status, '已同步一批郵件；其餘郵件會在後續執行時繼續同步。')
        sent = self.draft()
        sent.action_queue()
        self.assertEqual(sent.status_note, '等待個人郵件排程寄送。')
        job = self.send()[0]
        self.assertEqual(job.status_note, 'SMTP 已接受全部或部分收件者。這不代表郵件已進入收件匣或已閱讀。')
        # Without an owner or company language, a single non-English language wins.
        self.alice.lang = False
        self.account.sudo().company_id.partner_id.lang = False
        self.env['res.lang'].search([('code', 'not in', ('en_US', 'zh_TW'))]).active = False
        self.assertEqual(self.account._owner_env().lang, 'zh_TW')
        self.alice.lang = 'en_US'
        self.assertEqual(self.account._owner_env().lang, 'en_US')

    def test_recent_mail_does_not_wait_for_history_and_history_completes(self):
        self.imap.mail = {uid: RAW for uid in range(1, 122)}
        rows = self.sync()
        inbox = self.account.folder_ids.filtered(lambda f: f.role == 'inbox')
        ids = {int(m.uid) for m in rows if m.folder_id == inbox}
        self.assertEqual(ids, set(range(1, 26)) | set(range(97, 122)))
        self.assertEqual(inbox.last_uid, '25')
        self.imap.mail[122] = RAW
        rows = self.sync()
        self.assertTrue(rows.filtered(lambda m: m.folder_id == inbox and m.uid == '122'))
        self.assertLess(int(inbox.last_uid), 122)
        for unused in range(3):
            rows = self.sync()
        self.assertEqual({int(m.uid) for m in rows if m.folder_id == inbox}, set(range(1, 123)))
        self.assertEqual(inbox.last_uid, '122')
        self.assertFalse(self.imap.read)

    def test_recent_fetch_gap_does_not_skip_history_or_duplicate_messages(self):
        self.imap.mail = {uid: RAW for uid in range(1, 102)}
        original = protocol.raw_message
        def missing(client, uid, **kwargs):
            return None if uid == 100 else original(client, uid, **kwargs)
        with patch.object(protocol, 'raw_message', missing):
            rows = self.sync()
        inbox = self.account.folder_ids.filtered(lambda f: f.role == 'inbox')
        recent = rows.filtered(lambda m: m.folder_id == inbox and m.uid == '101')
        self.assertEqual(len(recent), 1)
        self.assertEqual(inbox.last_uid, '0')
        for unused in range(4):
            rows = self.sync()
        self.assertEqual(inbox.last_uid, '101')
        self.assertEqual(len(rows.filtered(lambda m: m.folder_id == inbox)), 101)
        self.assertEqual(rows.filtered(lambda m: m.folder_id == inbox and m.uid == '101').id, recent.id)

    def test_existing_import_floor_is_preserved_with_recent_priority(self):
        self.sync()
        inbox = self.account.folder_ids.filtered(lambda f: f.role == 'inbox')
        inbox.sudo().write({'last_uid': '1000'})
        self.imap.mail = {uid: RAW for uid in range(1, 1102)}
        rows = self.sync().filtered(lambda m: m.folder_id == inbox)
        self.assertTrue(rows.filtered(lambda m: m.uid == '1101'))
        self.assertFalse(rows.filtered(lambda m: 2 < int(m.uid) <= 1000))
        self.assertEqual(inbox.last_uid, '1025')

    def test_budget_pause_retains_progress_and_still_refreshes_flags(self):
        rows = self.sync()
        self.imap.mail[3] = RAW
        self.imap.read.add(1)
        self.imap.calls.clear()
        with patch.object(type(self.env['woow.personal.download.budget']), '_reserve', return_value=False):
            with self.connection():
                self.account.action_sync()
        self.assertIn('24-hour budget', self.account.sync_status)
        self.assertTrue(all(rows.filtered(lambda m: m.uid == '1').mapped('is_read')))
        self.assertFalse(any('BODY.PEEK' in str(c) for c in self.imap.calls))
        self.assertEqual(len(self.sync()), 6)

    def test_storage_pause_prevents_fetch_without_spending_budget(self):
        from collections import namedtuple
        usage = namedtuple('usage', 'total used free')(1024 ** 3, 1024 ** 3, 0)
        with patch('shutil.disk_usage', return_value=usage), self.connection():
            self.account.action_sync()
        self.assertIn('storage reserve', self.account.sync_status)
        self.assertFalse(any('BODY.PEEK' in str(c) for c in self.imap.calls))
        self.assertEqual(len(self.sync()), 4)

    def test_budget_ledger_survives_caller_rollback_and_expires(self):
        # Separate committed test ledger, no real account/network. Clean only
        # these synthetic rows; committed reservations intentionally outlive an
        # Odoo savepoint rollback in normal operation.
        self.budget_patch.stop()
        budget = self.env['woow.personal.download.budget']
        account_ref = -self.account.id
        try:
            class Abort(Exception):
                pass
            with self.assertRaises(Abort), self.cr.savepoint():
                self.assertTrue(budget._reserve(account_ref, download_budget.LIMIT_BYTES - download_budget.OVERHEAD_BYTES))
                raise Abort()
            self.assertEqual(budget._used(account_ref), download_budget.LIMIT_BYTES)
            self.assertFalse(budget._reserve(account_ref, 1))
            for user in (self.alice, self.admin):
                with self.assertRaises(AccessError):
                    budget.with_user(user).search_count([])
            with self.env.registry.cursor() as cr:
                cr.execute("UPDATE woow_personal_download_budget SET reserved_at=timezone('UTC',now())-interval '25 hours' WHERE account_ref=%s", [account_ref])
                cr.commit()
            self.assertTrue(budget._reserve(account_ref, 1))
            self.assertEqual(budget._used(account_ref), 1 + download_budget.OVERHEAD_BYTES)
        finally:
            with self.env.registry.cursor() as cr:
                cr.execute('DELETE FROM woow_personal_download_budget WHERE account_ref=%s', [account_ref])
                cr.commit()

    def test_declared_message_size_is_enforced_before_decode(self):
        with self.assertRaises(ValueError):
            protocol.raw_message(self.imap, 1, expected_size=1)

    def test_external_read_and_local_unread_roundtrip(self):
        first = self.sync()
        self.imap.read.add(1)
        self.sync()
        row = first.filtered(lambda m: m.uid == '1')[:1]
        self.assertTrue(row.is_read)
        with self.connection(): row.action_unread()
        self.assertNotIn(1, self.imap.read)
        with self.connection(): row.action_read()
        self.assertIn(1, self.imap.read)

    def test_flags_poll_indexed_messages_without_historical_starvation(self):
        # A QA/import watermark can omit old bodies in a large real mailbox.
        # Flags for the few indexed messages must not wait behind remote-only UIDs.
        self.imap.mail = {1: RAW, 1001: RAW}
        rows = self.sync()
        self.imap.mail.update({i: RAW for i in range(2, 1001)})
        self.imap.read.add(1001)
        self.imap.calls.clear()
        self.sync()
        self.assertTrue(all(rows.filtered(lambda m: m.uid == '1001').mapped('is_read')))
        polled = set()
        for call in self.imap.calls:
            if call[0] == 'FETCH' and 'BODY.PEEK' not in call[2]:
                polled.update(int(uid) for uid in call[1].split(','))
        self.assertEqual(polled, {1, 1001})

    def test_uidvalidity_reset_preserves_old_copy(self):
        old = self.sync()
        self.imap.validity = b'12'
        new = self.sync()
        self.assertEqual(len(new), 8)
        self.assertFalse(any(old.mapped('present')))
        self.assertEqual(len(new.filtered('present')), 4)

    def test_uidvalidity_change_blocks_remote_mutation(self):
        row = self.sync()[:1]
        self.imap.validity = b'999'
        with self.connection(), self.assertRaises(ValidationError): row.action_read()
        self.assertFalse(any(c[0] == 'STORE' for c in self.imap.calls))

    def test_remote_deleted_preserved_and_not_actionable(self):
        rows = self.sync()
        self.imap.mail.pop(1)
        self.sync()
        missing = rows.filtered(lambda m: m.uid == '1')
        self.assertTrue(missing.exists())
        self.assertFalse(any(missing.mapped('present')))
        with self.assertRaises(ValidationError): missing[:1].action_read()

    def test_move_requires_capability_and_never_expunge(self):
        row = self.sync()[:1]
        target = self.env['woow.personal.remote.folder'].with_user(self.alice).search([('account_id', '=', self.account.id), ('id', '!=', row.folder_id.id)], limit=1)
        wizard = self.env['woow.personal.move'].with_user(self.alice).create({'message_id': row.id, 'account_id': self.account.id, 'folder_id': target.id})
        self.imap.capabilities = (b'IMAP4REV1',)
        with self.connection(), self.assertRaises(ValidationError): wizard.action_move()
        self.assertFalse(any(c[0] in ('MOVE','STORE','EXPUNGE') for c in self.imap.calls))
        self.imap.capabilities = (b'MOVE',)
        with self.connection(): wizard.action_move()
        self.assertFalse(row.present)
        self.assertFalse(any(c[0] == 'EXPUNGE' for c in self.imap.calls))

    def test_mailbox_names_and_header_injection(self):
        name = '測試 & 私人信件'
        self.assertEqual(protocol.display_name(protocol.wire_name(name)), name)
        with self.assertRaises(ValueError): protocol.quoted('INBOX\r\nDELETE')
        draft = self.draft(recipient_text='victim@example.invalid\r\nBcc: bad@example.invalid')
        with self.assertRaises(ValidationError): draft.action_queue()

    def test_queue_once_and_no_metadata_forgery(self):
        draft = self.draft()
        draft.action_queue()
        with self.assertRaises(ValidationError): draft.action_queue()
        with self.assertRaises(AccessError): draft.write({'state': 'accepted'})
        with self.assertRaises(AccessError): draft.write({'subject': 'changed'})
        with self.assertRaises(ValidationError): draft.unlink()

    def test_smtp_acceptance_not_delivery_and_strict_tls(self):
        draft, smtp = self.send()
        self.assertEqual(draft.state, 'accepted')
        self.assertEqual(draft.accepted_count, 1)
        self.assertTrue(smtp.context.check_hostname)
        self.assertEqual(smtp.context.verify_mode, 2)
        self.assertIn('does not prove', draft.status_note)

    def test_smtp_partial_and_explicit_refusal(self):
        draft = self.draft(recipient_text='one@example.invalid,two@example.invalid')
        draft.action_queue(); draft._set({'state': 'sending'})
        with patch('smtplib.SMTP', return_value=SMTP({'two@example.invalid': (550, b'no')})): draft._deliver()
        self.assertEqual((draft.state, draft.accepted_count, draft.refused_count), ('partial', 1, 1))
        failed, unused = self.send(smtplib.SMTPDataError(550, b'sensitive diagnostic'))
        self.assertEqual(failed.state, 'failed')
        self.assertNotIn('sensitive', failed.status_note)

    def test_data_disconnect_is_uncertain(self):
        draft, smtp = self.send(smtplib.SMTPServerDisconnected('secret diagnostic'))
        self.assertEqual(draft.state, 'uncertain')
        self.assertEqual(smtp.sent, 1)
        self.assertNotIn('secret', draft.status_note)

    def test_sent_append_failure_cannot_resend(self):
        self.sync()
        draft, smtp = self.send()
        self.imap.append_fail = True
        with self.connection(): draft._archive()
        self.assertEqual(draft.state, 'accepted')
        self.assertEqual(draft.archive_status, 'unconfirmed')
        with self.assertRaises(ValidationError): draft.action_queue()
        self.assertEqual(smtp.sent, 1)

    def test_search_is_owner_only_and_reply_is_private(self):
        row = self.sync()[:1]
        found = self.env['woow.personal.message'].with_user(self.alice).search([('body_text', 'ilike', 'Private body')])
        self.assertTrue(found)
        before = self.env['mail.message'].search_count([])
        action = row.action_reply()
        draft = self.env['woow.personal.outbox'].with_user(self.alice).browse(action['res_id'])
        self.assertEqual(draft.recipient_text, 'sender@example.invalid')
        self.assertEqual(before, self.env['mail.message'].search_count([]))

    def test_external_html_never_native_editor_on_read(self):
        view = self.env.ref('woow_mail_personal.message_form').arch_db
        self.assertIn('woow_personal_body', view)
        self.assertNotIn('widget="html"', view)

    def test_oversize_message_not_fetched(self):
        original = protocol.metadata
        def fake(client, ids):
            return {uid: (protocol.LIMIT+1, flags) for uid,(size,flags) in original(client, ids).items()}
        with patch.object(protocol, 'metadata', fake): rows = self.sync()
        self.assertFalse(any(rows.mapped('downloaded')))
        self.assertFalse(any('BODY.PEEK' in str(c) for c in self.imap.calls))

    def test_fetch_gap_does_not_skip_unimported_message(self):
        original = protocol.raw_message
        def interrupted(client, uid, **kwargs):
            return None if uid == 1 else original(client, uid, **kwargs)
        with patch.object(protocol, 'raw_message', interrupted):
            self.assertFalse(self.sync())
        rows = self.sync()
        self.assertEqual(len(rows), 4)

    def test_attachment_is_private_and_forward_copies(self):
        from email.message import EmailMessage
        mail = EmailMessage()
        mail['Subject'] = 'Attachment'
        mail['From'] = 'sender@example.invalid'
        mail.set_content('Attachment test')
        mail.add_attachment(b'PRIVATE ATTACHMENT', maintype='application', subtype='octet-stream', filename='sample.bin')
        self.imap.mail = {1: mail.as_bytes()}
        row = self.sync()[:1]
        attachment = row.attachment_ids
        self.assertEqual(attachment.raw, b'PRIVATE ATTACHMENT')
        for user in (self.bob, self.admin):
            with self.assertRaises(AccessError): attachment.with_user(user).read(['raw'])
        action = row.action_forward()
        draft = self.env['woow.personal.outbox'].with_user(self.alice).browse(action['res_id'])
        self.assertNotEqual(draft.attachment_ids.ids, attachment.ids)
        self.assertEqual(draft.attachment_ids.raw, attachment.raw)
        self.assertEqual(attachment.res_model, 'woow.personal.message')

    def test_forged_source_attachment_blocked(self):
        row = self.sync()[:1]
        foreign = self.env['ir.attachment'].create({'name': 'foreign', 'raw': b'Private', 'res_model': row._name, 'res_id': row.id})
        draft = self.draft()
        with self.assertRaises(AccessError): draft.write({'attachment_ids': [Command.link(foreign.id)]})

    def test_external_user_cannot_access(self):
        portal = new_test_user(self.env(context={'no_reset_password': True}), login='personal-portal', groups='base.group_portal')
        with self.assertRaises(AccessError): self.env['woow.personal.account'].with_user(portal).search([])

    def test_provider_archive_policy_and_successful_append(self):
        self.sync()
        draft, unused = self.send()
        with self.connection(): draft._archive()
        self.assertEqual(draft.archive_status, 'saved')
        self.provider.smtp_saves_sent = True
        draft._archive()
        self.assertEqual(draft.archive_status, 'provider')
        self.assertEqual(len([c for c in self.imap.calls if c[0] == 'APPEND']), 1)

    def test_unknown_charset_does_not_poison_sync(self):
        self.imap.mail = {1: RAW.replace(b'charset=utf-8', b'charset=nonexistent-encoding')}
        rows = self.sync()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all('Private body' in r.body_text for r in rows))

    def test_unsaved_credentials_wizard_is_private(self):
        wizard = self.env['woow.personal.credentials'].with_user(self.alice).create({'account_id': self.account.id, 'imap_password': 'transient-test', 'smtp_password': 'transient-test'})
        for user in (self.bob, self.admin):
            with self.assertRaises(AccessError): wizard.with_user(user).read(['imap_password'])

    def test_uid_metadata_gap_does_not_advance_cursor(self):
        original = protocol.metadata
        def interrupted(client, ids):
            return {uid: info for uid, info in original(client, ids).items() if uid != 1}
        with patch.object(protocol, 'metadata', interrupted):
            self.assertFalse(self.sync())
        self.assertEqual(len(self.sync()), 4)

    def test_input_passwords_never_persist_in_transient_table(self):
        wizard = self.env['woow.personal.credentials'].with_user(self.alice).create({'account_id': self.account.id, 'imap_password': 'never-persist-plain', 'smtp_password': 'never-persist-plain'})
        self.env.flush_all()
        self.cr.execute('SELECT row_to_json(w)::text FROM woow_personal_credentials w WHERE id=%s', [wizard.id])
        self.assertNotIn('never-persist-plain', self.cr.fetchone()[0])
        self.assertFalse(wizard.imap_password)
        with self.assertRaises(AccessError): wizard.read(['sealed_input'])
        wizard.action_save()
        self.assertEqual(self.account._credentials()['imap'], 'never-persist-plain')

    def test_disabled_account_cannot_start_smtp(self):
        draft = self.draft(); draft.action_queue(); draft._set({'state': 'sending'})
        self.account.write({'enabled': False})
        with patch('smtplib.SMTP') as client:
            draft._deliver()
            client.assert_not_called()
        self.assertEqual(draft.state, 'failed')

    def test_credential_form_default_account_is_validated(self):
        wizard = self.env['woow.personal.credentials'].with_user(self.alice).with_context(default_account_id=self.account.id).create({'imap_password': 'input-only', 'smtp_password': 'input-only'})
        self.assertEqual(wizard.account_id, self.account)
        wizard.action_save()
        with self.assertRaises(ValidationError):
            self.env['woow.personal.credentials'].with_user(self.alice).create({'imap_password': 'input-only', 'smtp_password': 'input-only'})
