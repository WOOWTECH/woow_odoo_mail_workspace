"""Durable download reservations, independent of a failed mail transaction.

No user ACL: only guarded account synchronization calls this private API.
Integer account references intentionally avoid a foreign-key lock against the
account row held by synchronization. Reservations contain no mail content.
"""
from odoo import api, fields, models


LIMIT_BYTES = 1024 * 1024 * 1024
OVERHEAD_BYTES = 8192
LOCK_NAMESPACE = 0x574D5042


class DownloadBudget(models.Model):
    _name = 'woow.personal.download.budget'
    _description = 'Private rolling download reservations'

    account_ref = fields.Integer(required=True, index=True)
    reserved_at = fields.Datetime(required=True, index=True)
    reserved_bytes = fields.Integer(required=True)
    baseline = fields.Boolean()

    @api.model
    def _reserve(self, account_id, size):
        amount = max(0, int(size)) + OVERHEAD_BYTES
        if amount > LIMIT_BYTES:
            return False
        # Commit before the network FETCH: failures and process termination must
        # not refund traffic already consumed. Never commit the caller's cursor.
        with self.env.registry.cursor() as cr:
            cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [LOCK_NAMESPACE, account_id])
            cr.execute('SELECT 1 FROM woow_personal_download_budget WHERE account_ref=%s AND baseline', [account_id])
            if not cr.fetchone():
                # Existing installations may have downloaded mail before this
                # ledger existed. Conservatively retain that traffic for a full
                # further 24h; a one-time baseline avoids undercounting upgrades.
                cr.execute('''INSERT INTO woow_personal_download_budget
                    (account_ref, reserved_at, reserved_bytes, baseline)
                    SELECT %s, timezone('UTC', now()), LEAST(COALESCE(SUM(size::bigint + %s), 0), %s), true
                    FROM woow_personal_message WHERE account_id=%s AND downloaded
                    AND create_date >= timezone('UTC', now()) - interval '24 hours' ''',
                    [account_id, OVERHEAD_BYTES, LIMIT_BYTES, account_id])
            cr.execute('''SELECT COALESCE(SUM(reserved_bytes), 0)
                FROM woow_personal_download_budget WHERE account_ref=%s
                AND reserved_at >= timezone('UTC', now()) - interval '24 hours' ''', [account_id])
            allowed = cr.fetchone()[0] + amount <= LIMIT_BYTES
            if allowed:
                cr.execute('''INSERT INTO woow_personal_download_budget
                    (account_ref, reserved_at, reserved_bytes, baseline)
                    VALUES (%s, timezone('UTC', now()), %s, false)''', [account_id, amount])
            cr.commit()
        return allowed

    @api.model
    def _used(self, account_id):
        with self.env.registry.cursor() as cr:
            cr.execute('''SELECT COALESCE(SUM(reserved_bytes), 0)
                FROM woow_personal_download_budget WHERE account_ref=%s
                AND reserved_at >= timezone('UTC', now()) - interval '24 hours' ''', [account_id])
            return cr.fetchone()[0]
