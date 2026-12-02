{
    'name': 'WooW Personal Mail',
    'summary': 'Private IMAP/SMTP mailboxes inside the WooW mail application',
    'version': '18.0.1.0.0', 'license': 'LGPL-3', 'author': 'WooW Tech',
    'depends': ['woow_mail_workspace'],
    'external_dependencies': {'python': ['cryptography']},
    'data': ['security/security.xml', 'security/ir.model.access.csv', 'views/personal_views.xml', 'data/cron.xml'],
    'assets': {'web.assets_backend': ['woow_mail_personal/static/src/personal.js', 'woow_mail_personal/static/src/personal.xml']},
    'application': False, 'installable': True,
}
