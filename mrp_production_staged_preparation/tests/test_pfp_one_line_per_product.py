# -*- coding: utf-8 -*-
"""ПфП: един ред на материал (#724 в 19; Любо през Клаудио, dev19, 09.12).

Мерено на 2.35.2:
  • WH/PC/00131 (4 МО): 142 реда за 67 продукта; логът — „153 → 153“.
    Единствената разлика между повторените: `production_group_id` (19 го
    добави към distinct полетата, всяко МО има своя група).
  • WH/PC/00134 (3 МО): 42 реда за 15 продукта, без ред „Staged batch“:
    ядрото ги сложи в ЕДИН трансфер ⇒ сливането (само при > 1) не тръгна;
    различаваха се и `fen_root_lot_id` и `date_deadline`.

Тук се пази:
  ① три МО → един ПфП, ЕДИН ред на обков, сумата непроменена;
  ② лот-материал с различни форсирани лотове остава на отделни редове;
  ③ следата `staged_pick_move_id` на всяка консумация сочи жив ред от ПфП;
  ④ всяко МО вижда ПфП (`picking_ids`), ПфП изрежда всички МО;
  ⑤ ЕДИН трансфер от самото начало (едно МО, повторен материал) също се слива;
  ⑥ обхватът: без ключа `staged_pfp_merge` стандартното сливане пак дели
    по `production_group_id` и `date_deadline`.
"""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPfpOneLinePerProduct(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, lang="en_US"))
        company = cls.env.company
        cls.unit = cls.env.ref("uom.product_uom_unit")
        cls.wh = cls.env["stock.warehouse"].create({
            "name": "WH T724", "code": "T724", "manufacture_steps": "pbm"})
        cls.stock = cls.wh.lot_stock_id
        cls.pbm = cls.wh.pbm_loc_id
        cls.wh.manu_type_id.staged_preparation_enabled = True
        Product = cls.env["product.product"]
        cls.hinge = Product.create({"name": "T724 hinge", "is_storable": True})
        cls.handle = Product.create({"name": "T724 handle", "is_storable": True})
        # Лот-материал с различен лот на всяка позиция (като стъклата).
        cls.pane = Product.create({
            "name": "T724 pane", "is_storable": True, "tracking": "lot"})
        cls.lots = cls.env["stock.lot"].create([
            {"name": "T724-L%d" % i, "product_id": cls.pane.id,
             "company_id": company.id} for i in range(1, 4)])
        cls.window = Product.create({"name": "T724 window", "is_storable": True})
        cls.bom = cls.env["mrp.bom"].create({
            "product_tmpl_id": cls.window.product_tmpl_id.id,
            "product_qty": 1.0, "consumption": "flexible",
            "bom_line_ids": [
                (0, 0, {"product_id": cls.hinge.id, "product_qty": 2.0}),
                (0, 0, {"product_id": cls.handle.id, "product_qty": 1.0}),
                (0, 0, {"product_id": cls.pane.id, "product_qty": 1.0}),
            ]})
        # Повторен материал в ЕДНА рецепта — един трансфер от самото начало.
        cls.bom_twice = cls.env["mrp.bom"].create({
            "product_tmpl_id": cls.window.product_tmpl_id.id,
            "product_qty": 1.0, "consumption": "flexible",
            "bom_line_ids": [
                (0, 0, {"product_id": cls.hinge.id, "product_qty": 2.0}),
                (0, 0, {"product_id": cls.hinge.id, "product_qty": 3.0}),
            ]})
        Quant = cls.env["stock.quant"]
        Quant._update_available_quantity(cls.hinge, cls.stock, 100.0)
        Quant._update_available_quantity(cls.handle, cls.stock, 100.0)
        for lot in cls.lots:
            Quant._update_available_quantity(
                cls.pane, cls.stock, 5.0, lot_id=lot)

    # ── помощници ──────────────────────────────────────────────────────
    def _mo(self, bom, days):
        mo = self.env["mrp.production"].create({
            "product_id": self.window.id, "product_qty": 1.0,
            "bom_id": bom.id, "picking_type_id": self.wh.manu_type_id.id,
            "date_deadline": fields.Datetime.now() + timedelta(days=days)})
        mo.action_confirm()
        return mo

    def _prepare(self, mos):
        mos.state = "preparation"
        with patch.object(type(mos), "_staged_trolleys_and_export",
                          return_value=True):
            mos._staged_do_prepare()

    def _pfp(self, mos):
        moves = mos.move_raw_ids.filtered(
            lambda m: m.location_id == self.pbm).staged_pick_move_id
        return moves.picking_id

    def _live(self, picking, product):
        return picking.move_ids.filtered(
            lambda m: m.product_id == product
            and m.state not in ("done", "cancel"))

    # ── ①–④ три МО, партиден ПфП ──────────────────────────────────────
    def test_three_orders_one_line_per_hardware(self):
        mos = self._mo(self.bom, 3) | self._mo(self.bom, 5) \
            | self._mo(self.bom, 7)
        for mo, lot in zip(mos, self.lots):
            mo.move_raw_ids.filtered(
                lambda m: m.product_id == self.pane).forced_lot_ids = lot
        self.assertEqual(len(mos.production_group_id), 3,
                         "постановката: всяко МО със своя група")
        self._prepare(mos)

        pfp = self._pfp(mos)
        self.assertEqual(len(pfp), 1, "трите МО → един ПфП")
        # ① един ред на обков, сумата непроменена
        hinge = self._live(pfp, self.hinge)
        handle = self._live(pfp, self.handle)
        self.assertEqual(len(hinge), 1, "пантата е на %d реда" % len(hinge))
        self.assertEqual(len(handle), 1, "дръжката е на %d реда" % len(handle))
        self.assertAlmostEqual(hinge.product_uom_qty, 6.0)
        self.assertAlmostEqual(handle.product_uom_qty, 3.0)
        # ② различни лотове — отделни редове
        panes = self._live(pfp, self.pane)
        self.assertEqual(len(panes), 3, "лотовете се сляха")
        self.assertEqual(panes.forced_lot_ids, self.lots)
        self.assertAlmostEqual(sum(panes.mapped("product_uom_qty")), 3.0)
        # срокът на слетия ред е най-ранният — не по-късен от нито една поръчка
        # (редът на ПфП носи срока на подготовката, не непременно на МО-то)
        if hinge.date_deadline:
            self.assertLessEqual(hinge.date_deadline,
                                 min(mos.mapped("date_deadline")))
        # ③ следата сочи жив ред от ПфП, за същия продукт (и лот)
        consumptions = mos.move_raw_ids.filtered(
            lambda m: m.location_id == self.pbm)
        self.assertEqual(len(consumptions), 9)
        for cons in consumptions:
            pick = cons.staged_pick_move_id
            self.assertTrue(pick.exists(), "следата падна: %s" % cons.product_id.name)
            self.assertEqual(pick.picking_id, pfp)
            self.assertEqual(pick.product_id, cons.product_id)
            if cons.forced_lot_ids:
                self.assertEqual(pick.forced_lot_ids, cons.forced_lot_ids)
        # ④ всяко МО вижда ПфП, ПфП изрежда всички МО
        for mo in mos:
            mo.invalidate_recordset(["picking_ids", "delivery_count"])
            self.assertIn(pfp, mo.picking_ids, "%s не вижда ПфП" % mo.name)
        pfp.invalidate_recordset(["production_ids"])
        self.assertEqual(pfp.production_ids, mos)
        # референциите на всички МО са на слетия ред
        self.assertEqual(hinge.reference_ids & mos.reference_ids,
                         mos.reference_ids)
        # резервацията тръгва наново върху слетия ред
        self.assertAlmostEqual(hinge.quantity, 6.0)

    # ── ⑤ един трансфер от самото начало ──────────────────────────────
    def test_single_transfer_is_merged_too(self):
        mo = self._mo(self.bom_twice, 3)
        self._prepare(mo)
        pfp = self._pfp(mo)
        self.assertEqual(len(pfp), 1)
        hinge = self._live(pfp, self.hinge)
        self.assertEqual(len(hinge), 1,
                         "един трансфер ⇒ сливането не тръгна (%d реда)"
                         % len(hinge))
        self.assertAlmostEqual(hinge.product_uom_qty, 5.0)
        for cons in mo.move_raw_ids.filtered(
                lambda m: m.location_id == self.pbm):
            self.assertEqual(cons.staged_pick_move_id, hinge)

    # ── ⑥ обхватът ────────────────────────────────────────────────────
    def test_standard_merge_still_splits(self):
        mos = self._mo(self.bom, 3) | self._mo(self.bom, 9)
        ptype = self.wh.int_type_id
        picking = self.env["stock.picking"].create({
            "picking_type_id": ptype.id, "location_id": self.stock.id,
            "location_dest_id": self.pbm.id})
        moves = self.env["stock.move"].create([{
            "product_id": self.handle.id, "product_uom": self.unit.id,
            "product_uom_qty": 1.0, "location_id": self.stock.id,
            "location_dest_id": self.pbm.id, "picking_id": picking.id,
            "production_group_id": mo.production_group_id.id,
            "date_deadline": mo.date_deadline,
        } for mo in mos])
        moves.write({"state": "confirmed"})
        moves._merge_moves()
        self.assertEqual(len(picking.move_ids), 2,
                         "стандартното сливане вече не дели по група/срок")
        picking.move_ids.with_context(staged_pfp_merge=True)._merge_moves()
        self.assertEqual(len(picking.move_ids), 1)
        self.assertAlmostEqual(picking.move_ids.product_uom_qty, 2.0)
