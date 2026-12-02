/** @odoo-module **/
import { Component } from '@odoo/owl';
import { registry } from '@web/core/registry';
import { standardFieldProps } from '@web/views/fields/standard_field_props';
import { patch } from '@web/core/utils/patch';
import { MailWorkspace } from '@woow_mail_workspace/workspace';
export class PersonalBody extends Component {
    static template = 'woow_mail_personal.Body';
    static props = { ...standardFieldProps };
    get document() {
        const body = this.props.record.data[this.props.name] || '';
        return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"><style>body{font:14px/1.7 system-ui;overflow-wrap:anywhere}img{max-width:100%}</style></head><body>${body}</body></html>`;
    }
}
registry.category('fields').add('woow_personal_body', { component: PersonalBody, supportedTypes: ['html'] });
patch(MailWorkspace.prototype, {
    openPersonalMail() { return this.action.doAction('woow_mail_personal.message_action'); },
    openPersonalAccounts() { return this.action.doAction('woow_mail_personal.account_action'); },
    openPersonalOutbox() { return this.action.doAction('woow_mail_personal.outbox_action'); },
});
