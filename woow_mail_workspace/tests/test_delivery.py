from odoo.tests import TransactionCase, tagged, new_test_user
from odoo.exceptions import AccessError


@tagged('post_install', '-at_install')
class TestDelivery(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ctx = cls.env(context={**cls.env.context, 'no_reset_password': True})
        cls.alice = new_test_user(ctx, login='delivery-alice', groups='base.group_user', email='a@example.invalid')
        cls.bob = new_test_user(ctx, login='delivery-bob', groups='base.group_user', email='b@example.invalid')
        cls.service = cls.env['woow.mail.workspace'].with_user(cls.alice)
        cls.message = cls.env['mail.message'].create({'subject': 'Delivery fixture', 'message_type': 'email',
            'author_id': cls.alice.partner_id.id, 'partner_ids': [(6, 0, cls.bob.partner_id.ids)]})

    def notification(self, status, partner=None):
        return self.env['mail.notification'].create({'mail_message_id': self.message.id,
            'res_partner_id': (partner or self.bob.partner_id).id, 'notification_type': 'email', 'notification_status': status})

    def test_old_message_is_unknown_not_sent(self):
        self.assertEqual(self.service.get_message(self.message.id)['delivery']['code'], 'unknown')

    def test_status_survives_no_mail_queue(self):
        self.notification('sent')
        self.assertFalse(self.env['mail.mail'].search([('mail_message_id', '=', self.message.id)]))
        self.assertEqual(self.service.get_message(self.message.id)['delivery']['code'], 'sent')
        self.env['res.lang']._activate_lang('zh_TW')
        for lang, label, hint in (
            ('en_US', 'Handed to the mail server', 'does not mean the message reached the inbox'),
            ('zh_TW', '已交給寄信伺服器', '不代表已進入收件匣'),
        ):
            delivery = self.service.with_context(lang=lang).get_message(self.message.id)['delivery']
            self.assertEqual(delivery['label'], label)
            self.assertIn(hint, delivery['hint'])

    def test_pending_failed_bounce_and_cancel(self):
        n = self.notification('ready')
        for state in ('ready', 'exception', 'bounce', 'canceled'):
            n.notification_status = state
            self.assertEqual(self.service.get_message(self.message.id)['delivery']['code'], state)

    def test_partial_failure_and_recipient_scope(self):
        self.notification('sent')
        other = self.env['res.partner'].create({'name': 'Other', 'email': 'other@example.invalid'})
        self.notification('exception', other)
        result = self.service.get_message(self.message.id)['delivery']
        self.assertEqual(result['code'], 'mixed')
        self.assertEqual(result['counts'], {'sent': 1, 'exception': 1})
        recipient = self.env['woow.mail.workspace'].with_user(self.bob).get_message(self.message.id)['delivery']
        self.assertEqual(recipient['code'], 'sent')
        self.assertEqual(recipient['scope'], 'self')
        self.assertNotIn('exception', recipient['counts'])

    def test_unrelated_user_cannot_query_delivery(self):
        stranger = new_test_user(self.env(context={'no_reset_password': True}), login='delivery-stranger', groups='base.group_user')
        with self.assertRaises(AccessError):
            self.env['woow.mail.workspace'].with_user(stranger).get_message(self.message.id)
