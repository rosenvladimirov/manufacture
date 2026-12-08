# -*- coding: utf-8 -*-
"""Любо 08.12: „Подготви за производство“ върху приключени поръчки казваше само
„Никоя от избраните … не е в Подготовка“ — „направете го да казва по-ясно какъв
му е проблемът“. Съобщението вече изрежда всяка поръчка и причината ѝ."""
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestClearNotEligibleMessage(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, lang='en_US'))
        part = cls.env['product.product'].create({'name': 'TCM part', 'is_storable': True})
        cls.item = cls.env['product.product'].create({'name': 'TCM item', 'is_storable': True})
        cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.item.product_tmpl_id.id, 'product_qty': 1,
            'bom_line_ids': [(0, 0, {'product_id': part.id, 'product_qty': 1})]})

    def _mo(self):
        mo = self.env['mrp.production'].create({'product_id': self.item.id, 'product_qty': 1})
        mo.picking_type_id.staged_preparation_enabled = True
        return mo

    def _message(self, records, method):
        with self.assertRaises(UserError) as err:
            getattr(records, method)()
        return str(err.exception.args[0])

    def test_each_order_says_why(self):
        draft = self._mo()
        confirmed = self._mo()
        confirmed.action_confirm()
        cancelled = self._mo()
        cancelled.action_cancel()
        msg = self._message(draft | confirmed | cancelled, 'action_prepare_production_batch')
        self.assertIn('can be prepared for production:', msg)
        self.assertIn('%s - not confirmed yet' % draft.name, msg)
        self.assertIn('%s - not planned yet' % confirmed.name, msg)
        self.assertIn('%s - cancelled' % cancelled.name, msg)

    def test_not_enabled_names_the_operation_type(self):
        mo = self._mo()
        mo.action_confirm()
        mo.picking_type_id.staged_preparation_enabled = False
        msg = self._message(mo, 'action_prepare_production_batch')
        self.assertIn('staged preparation is not enabled', msg)
        self.assertIn(mo.picking_type_id.display_name, msg)

    def test_undo_on_unprepared_order(self):
        mo = self._mo()
        mo.action_confirm()
        msg = self._message(mo, 'action_unprepare_production_wizard')
        self.assertIn('%s - not prepared' % mo.name, msg)
