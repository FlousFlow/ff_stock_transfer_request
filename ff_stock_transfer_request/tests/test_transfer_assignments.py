from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestTransferAssignments(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.source = cls.env['stock.warehouse'].create({'name': 'Route source', 'code': 'RTS'})
        cls.branch = cls.env['stock.warehouse'].create({'name': 'Route branch', 'code': 'RTB'})
        cls.other = cls.env['stock.warehouse'].create({'name': 'Other route', 'code': 'RTO'})
        group = cls.env.ref('ff_stock_transfer_request.group_transfer_request_user')
        cls.users = cls.env['res.users'].with_context(no_reset_password=True).create([
            {'name': name, 'login': login, 'company_id': cls.company.id,
             'company_ids': [Command.set([cls.company.id])],
             'group_ids': [Command.set([cls.env.ref('base.group_user').id, group.id])],
             'ff_transfer_warehouse_id': warehouse.id}
            for name, login, warehouse in [
                ('Branch one', 'route_branch1', cls.branch),
                ('Branch two', 'route_branch2', cls.branch),
                ('Source user', 'route_source', cls.source),
                ('Other user', 'route_other', cls.other),
            ]
        ])
        cls.route = cls.env['ff.transfer.supply.route'].create({
            'company_id': cls.company.id, 'destination_id': cls.branch.id,
            'source_ids': [Command.set([cls.source.id])], 'default_source_id': cls.source.id,
        })

    def test_warehouse_access_and_allowed_source(self):
        requester, colleague, shipper, outsider = self.users
        request = self.env['ff.stock.transfer.request'].with_user(requester).create({
            'destination_warehouse_id': self.branch.id,
        })
        self.assertEqual(request.sudo().source_warehouse_id, self.source)
        request.sudo().write({'state': 'submitted'})
        request.with_user(shipper)._check_warehouse_access('source')
        request.with_user(colleague)._check_warehouse_access('receiver')
        with self.assertRaises(AccessError):
            request.with_user(outsider)._check_warehouse_access('receiver')
        with self.assertRaises(AccessError):
            requester.with_user(requester).write({'ff_transfer_warehouse_id': self.other.id})
        with self.assertRaises(ValidationError):
            self.env['ff.stock.transfer.request'].with_user(requester).create({
                'destination_warehouse_id': self.branch.id, 'source_warehouse_id': self.other.id,
            })

    def test_route_validation_and_legacy_fallback(self):
        with self.assertRaises(ValidationError):
            self.route.write({'source_ids': [Command.link(self.branch.id)]})
        user = self.users[0]
        user.sudo().with_company(self.company).write({'ff_transfer_warehouse_id': False})
        self.assertEqual(user.with_company(self.company)._ff_request_warehouse(),
                         user.with_company(self.company).property_warehouse_id)

    def test_user_can_request_from_any_assigned_destination_warehouse(self):
        user = self.users[0]
        user.sudo().write({'ff_transfer_warehouse_ids': [Command.set([self.branch.id, self.other.id])]})
        self.assertEqual(set(user._ff_request_warehouses().ids), {self.branch.id, self.other.id})
        self.assertEqual(user._ff_request_warehouse(), self.branch)
        self.env['ff.transfer.supply.route'].create({
            'company_id': self.company.id, 'destination_id': self.other.id,
            'source_ids': [Command.set([self.source.id])], 'default_source_id': self.source.id,
        })

        Request = self.env['ff.stock.transfer.request'].with_user(user)
        defaults = Request.default_get(['destination_warehouse_id'])
        self.assertEqual(defaults['destination_warehouse_id'], self.branch.id)
        request = Request.create({'destination_warehouse_id': self.other.id})
        self.assertEqual(request.destination_warehouse_id, self.other)
        self.assertTrue(request.with_user(user).has_access('read'))
        self.assertIn(self.other.id, Request.action_open_requests()['context']['ff_assigned_warehouse_ids'])
        with self.assertRaises(AccessError):
            Request.create({'destination_warehouse_id': self.source.id})

        invalid = self.env['stock.warehouse'].create({
            'name': 'Inactive Assignment Warehouse', 'code': 'IAW', 'active': False,
        })
        with self.assertRaises(ValidationError):
            user.sudo().write({'ff_transfer_warehouse_ids': [Command.link(invalid.id)]})
