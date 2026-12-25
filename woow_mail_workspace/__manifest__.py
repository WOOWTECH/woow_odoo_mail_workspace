{
    "name": "WooW Mail Workspace",
    "summary": "A clean, personal workspace for existing Odoo business email",
    "description": "Brings the business email already stored in Odoo together in one mail workspace: inbox, sent mail, "
                   "drafts, personal folders and search, with Odoo's own access rights, composer and mail servers. "
                   "Administrators can also review incoming mail failures and open the mail server settings.",
    "version": "18.0.1.2.1",
    "category": "Productivity/Discuss",
    "author": "WooW Tech",
    "license": "LGPL-3",
    "depends": ["mail", "web", "mail_fetchmail_durable"],
    "data": ["security/security.xml", "security/ir.model.access.csv", "views/workspace_views.xml", "views/mail_management_views.xml", "views/mail_settings_views.xml"],
    "assets": {
        "web.assets_backend": [
            "woow_mail_workspace/static/src/workspace.js",
            "woow_mail_workspace/static/src/workspace.xml",
            "woow_mail_workspace/static/src/workspace.scss",
        ],
    },
    "application": True,
    "installable": True,
}
