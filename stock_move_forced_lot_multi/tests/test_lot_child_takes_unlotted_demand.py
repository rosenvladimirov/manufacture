# Copyright 2026 Rosen Vladimirov
#
# This file is available under a DUAL LICENSE:
#   1. GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later)
#      https://www.gnu.org/licenses/agpl-3.0.html
#   2. A commercial license from Rosen Vladimirov, for use without the obligations
#      of the AGPL. See LICENSE-COMMERCIAL.md. Contact: vladimirov.rosen@gmail.com
#
# Unless you hold a valid commercial license, your use of this file is governed
# by the AGPL-3.0-or-later.

"""Търсене без партида се поръчва от подправилото по подразбиране (№302, 02.12.2026).

Клаудио 180445: PLI PLPWZ.70.111 — недостиг −1 230,97 м от МО без партида,
а нито основното правило, нито подправилото „6500“ поръчват. В 19 ядрото
филтрира по `lot_id` и движенията; в 18 — само наличността.

Тук се пази:
  ① единственото подправило поема търсенето без партида; основното — 0;
  ② наличност на ДРУГА партида не покрива подправилото (както в 18);
  ③ две подправила — никое не гадае (поведението на 19 остава).
"""
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestLotChildTakesUnlottedDemand(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.wh = cls.env['stock.warehouse'].search([('company_id', '=', cls.env.company.id)], limit=1)
        cls.stock = cls.wh.lot_stock_id
        cls.customers = cls.env.ref('stock.stock_location_customers')
        cls.bar = cls.env['product.product'].create({
            'name': 'T302 frame bar', 'is_storable': True, 'tracking': 'lot'})
        Lot = cls.env['stock.lot']
        cls.lot6500 = Lot.create({'name': '6500', 'product_id': cls.bar.id, 'company_id': cls.env.company.id})
        cls.lot6000 = Lot.create({'name': '6000', 'product_id': cls.bar.id, 'company_id': cls.env.company.id})
        OP = cls.env['stock.warehouse.orderpoint']
        cls.parent = OP.create({
            'name': 'T302', 'product_id': cls.bar.id, 'warehouse_id': cls.wh.id,
            'location_id': cls.stock.id, 'product_min_qty': 0, 'product_max_qty': 0,
            'trigger': 'manual'})
        cls.child = OP.create({
            'name': 'T302 / 6500', 'parent_id': cls.parent.id, 'lot_id': cls.lot6500.id,
            'product_id': cls.bar.id, 'warehouse_id': cls.wh.id, 'location_id': cls.stock.id,
            'product_min_qty': 0, 'product_max_qty': 0, 'trigger': 'manual'})
        move = cls.env['stock.move'].create({
            'product_id': cls.bar.id, 'product_uom_qty': 100.0, 'product_uom': cls.bar.uom_id.id,
            'location_id': cls.stock.id, 'location_dest_id': cls.customers.id})
        move._action_confirm()

    def _fresh(self, op):
        self.env.invalidate_all()
        return op._get_qty_to_order()

    def test_the_only_child_orders_the_demand_without_a_lot(self):
        self.assertEqual(self._fresh(self.child), 100.0, 'търсенето без партида остана непоръчано')
        self.assertEqual(self._fresh(self.parent), 0.0, 'основното правило поръча — двойна поръчка')

    def test_stock_of_another_lot_does_not_cover_the_child(self):
        self.env['stock.quant']._update_available_quantity(self.bar, self.stock, 40.0, lot_id=self.lot6000)
        self.assertEqual(self._fresh(self.child), 100.0, 'наличното на партида 6000 покри подправилото 6500')
        self.env['stock.quant']._update_available_quantity(self.bar, self.stock, 30.0, lot_id=self.lot6500)
        self.assertEqual(self._fresh(self.child), 70.0, 'наличното на собствената партида не се брои')

    def test_two_children_do_not_guess(self):
        lot = self.env['stock.lot'].create({'name': '6300', 'product_id': self.bar.id,
                                            'company_id': self.env.company.id})
        self.env['stock.warehouse.orderpoint'].create({
            'name': 'T302 / 6300', 'parent_id': self.parent.id, 'lot_id': lot.id,
            'product_id': self.bar.id, 'warehouse_id': self.wh.id, 'location_id': self.stock.id,
            'product_min_qty': 0, 'product_max_qty': 0, 'trigger': 'manual'})
        self.parent.invalidate_recordset()
        self.assertEqual(self._fresh(self.child), 0.0, 'при две подправила едното си присвои търсенето')


@tagged('post_install', '-at_install')
class TestLotChildRoundsByTheParentPackage(TransactionCase):
    """Любо, 180506: подправилото поръчва на кашоните на основното, ако основното ги има."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.wh = cls.env['stock.warehouse'].search([('company_id', '=', cls.env.company.id)], limit=1)
        cls.stock = cls.wh.lot_stock_id
        metre = cls.env.ref('uom.product_uom_meter')
        cls.box = cls.env['uom.uom'].create({'name': 'T305 каса 546 м', 'relative_factor': 546.0,
                                             'relative_uom_id': metre.id})
        cls.bar_uom = cls.env['uom.uom'].create({'name': 'T305 прът 6,5 м', 'relative_factor': 6.5,
                                                 'relative_uom_id': metre.id})
        cls.bar = cls.env['product.product'].create({
            'name': 'T305 frame', 'is_storable': True, 'tracking': 'lot', 'uom_id': metre.id})
        cls.lot = cls.env['stock.lot'].create({'name': '6500', 'product_id': cls.bar.id,
                                               'company_id': cls.env.company.id})
        OP = cls.env['stock.warehouse.orderpoint']
        cls.parent = OP.create({'name': 'T305', 'product_id': cls.bar.id, 'warehouse_id': cls.wh.id,
                                'location_id': cls.stock.id, 'trigger': 'manual'})
        cls.child = OP.create({'name': 'T305 / 6500', 'parent_id': cls.parent.id, 'lot_id': cls.lot.id,
                               'product_id': cls.bar.id, 'warehouse_id': cls.wh.id,
                               'location_id': cls.stock.id, 'trigger': 'manual'})
        cls.child.replenishment_uom_id = cls.bar_uom

    def test_the_child_rounds_by_the_parent_box(self):
        self.parent.replenishment_uom_id = self.box
        self.assertAlmostEqual(self.child._get_multiple_rounded_qty(1230.97), 1638.0, places=2,
                               msg="подправилото не закръгли по кашоните на основното")

    def test_without_a_parent_box_the_bar_stays(self):
        self.parent.replenishment_uom_id = False
        self.assertAlmostEqual(self.child._get_multiple_rounded_qty(1230.97), 1235.0, places=2)
