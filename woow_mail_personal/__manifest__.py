{
    'name': 'WooW Personal Mail',
    'summary': 'Private IMAP/SMTP mailboxes inside the WooW mail application',
    'description': 'Adds each user\'s own external mailbox to the Mail app: IMAP synchronization, search, folders, '
                   'attachments, drafts and sending through SMTP. Mailboxes are private to their owner and '
                   'passwords are stored encrypted with a key supplied by the operator.',
    'version': '18.0.1.0.2', 'license': 'LGPL-3', 'author': 'WooW Tech',
    'depends': ['woow_mail_workspace'],
    'external_dependencies': {'python': ['cryptography']},
    'data': ['security/security.xml', 'security/ir.model.access.csv', 'views/personal_views.xml', 'data/cron.xml'],
    'assets': {'web.assets_backend': ['woow_mail_personal/static/src/personal.js', 'woow_mail_personal/static/src/personal.xml']},
    'application': False, 'installable': True,
}
