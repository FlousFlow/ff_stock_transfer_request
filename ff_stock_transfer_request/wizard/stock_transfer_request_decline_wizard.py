from odoo import fields, models, _
from odoo.exceptions import ValidationError


class StockTransferRequestDeclineWizard(models.TransientModel):
    _name = 'ff.stock.transfer.decline.wizard'
    _description = 'Decline Stock Transfer Request'

    request_id = fields.Many2one('ff.stock.transfer.request', required=True, readonly=True)
    reason = fields.Text(required=True)

    def action_confirm(self):
        self.ensure_one()
        reason = (self.reason or '').strip()
        if not reason:
            raise ValidationError(_('A reason is required to decline a transfer request.'))
        self.request_id.action_decline(reason)
        return {'type': 'ir.actions.act_window_close'}
