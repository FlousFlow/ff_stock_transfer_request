from odoo import api, models, _
from odoo.exceptions import UserError


WORKFLOW_KINDS = ('ship', 'receive', 'discrepancy', 'staffing', 'overdue', 'reorder')


class MailActivity(models.Model):
    _inherit = 'mail.activity'

    @api.model
    def _transfer_workflow_type_ids(self):
        return [activity_type.id for kind in WORKFLOW_KINDS
                if (activity_type := self.env.ref(
                    'ff_stock_transfer_request.activity_transfer_' + kind, raise_if_not_found=False))]

    def _check_transfer_workflow_control(self):
        if not self.env.su:
            types = self._transfer_workflow_type_ids()
            if self.sudo().filtered(lambda activity: activity.res_model == 'ff.stock.transfer.request'
                                   and activity.automated and activity.activity_type_id.id in types):
                raise UserError(_('Open the transfer request and complete the required operation. Workflow tasks are managed automatically.'))

    def _action_done(self, feedback=False, attachment_ids=None):
        self._check_transfer_workflow_control()
        return super()._action_done(feedback=feedback, attachment_ids=attachment_ids)

    def unlink(self):
        self._check_transfer_workflow_control()
        return super().unlink()

    def write(self, vals):
        if {'active', 'date_deadline', 'user_id', 'role_id', 'res_model_id', 'res_id',
                'activity_type_id', 'automated', 'summary', 'note', 'date_done'}.intersection(vals):
            self._check_transfer_workflow_control()
        return super().write(vals)
