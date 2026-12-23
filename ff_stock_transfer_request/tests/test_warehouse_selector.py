from unittest import SkipTest

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestTransferWarehouseSelector(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not cls.env['ir.module.module'].search([("name", "=", "flous_menu_visibility"), ("state", "=", "installed")]):
            raise SkipTest("Warehouse visibility integration is not installed.")
        cls.company = cls.env.company
        warehouse = cls.env['stock.warehouse'].sudo()
        cls.source = warehouse.create({'name': 'Selector Source', 'code': 'TSS'})
        cls.destination = warehouse.create({'name': 'Selector Destination', 'code': 'TSD'})
        groups = [
            cls.env.ref('base.group_user').id,
            cls.env.ref('ff_stock_transfer_request.group_transfer_request_user').id,
            cls.env.ref('flous_menu_visibility.group_warehouse_visibility').id,
        ]
        cls.user = cls.env['res.users'].sudo().create({
            'name': 'Selector User',
            'login': 'selector_test_user',
            'company_id': cls.company.id,
            'company_ids': [Command.set([cls.company.id])],
            'group_ids': [Command.set(groups)],
            'property_warehouse_id': cls.destination.id,
            'visible_warehouse_ids': [Command.set([cls.destination.id])],
        })
        cls.env['ff.transfer.supply.route'].create({
            'company_id': cls.company.id, 'destination_id': cls.destination.id,
            'source_ids': [Command.set([cls.source.id])], 'default_source_id': cls.source.id,
        })
        cls.source.write({'visibility_mode': 'hide', 'restricted_user_ids': [Command.link(cls.user.id)]})
        cls.request = cls.env['ff.stock.transfer.request'].with_user(cls.user)

    def test_select_hidden_source_without_warehouse_access(self):
        choice = self.env['ff.transfer.warehouse.choice'].with_user(self.user).search([
            ('id', '=', self.source.id), ('company_id', '=', self.company.id),
        ])
        self.assertTrue(choice)
        with self.assertRaises(AccessError):
            self.source.with_user(self.user).read(['name'])
        request = self.request.create({
            'source_choice_id': choice.id,
            'destination_warehouse_id': self.destination.id,
        })
        self.assertEqual(request.source_warehouse_id, self.source)
        self.assertEqual(request.source_choice_id.id, self.source.id)
        data = request.web_read({'source_choice_id': {'fields': {'display_name': {}}}})
        self.assertEqual(data[0]['source_choice_id']['display_name'], self.source.name)

    def test_reject_same_warehouse(self):
        with self.assertRaises(ValidationError):
            self.request.create({
                'source_choice_id': self.destination.id,
                'destination_warehouse_id': self.destination.id,
            })

    def test_submitted_request_form_fields_with_hidden_source(self):
        request = self.request.create({
            'source_choice_id': self.source.id,
            'destination_warehouse_id': self.destination.id,
        })
        request.sudo().write({'state': 'submitted'})
        request.invalidate_recordset(['staffing_warning'])
        data = request.web_read({
            'source_choice_id': {'fields': {'display_name': {}}},
            'staffing_warning': {},
            'can_ship': {},
            'can_edit': {},
        })
        self.assertEqual(data[0]['source_choice_id']['id'], self.source.id)
        self.assertIsInstance(data[0]['staffing_warning'], bool)
        with self.assertRaises(AccessError):
            self.source.with_user(self.user).read(['name'])
