# -*- coding: utf-8 -*-
"""ПфП — само материалите на ПЪРВАТА операция (Любо, #11228, 10.12, dev19).

Мерено на 2.35.3 (dev19): стъклото на монтажа (L Glazing на Installation)
влизаше в Pick Components още при потвърждаване (правило Stock →
Pre-Production MTO), а „Подготви“ слагаше при него и обкова на остъкляването
в цеха (L GlazingSF) — WH/PC/00158 при M001861–63.

Тук се пази:
  ① ПфП носи само материалите на първата операция и редовете без операция;
  ② стъклото на по-късна операция е суровина от склада (lot_stock_id), MTO
    по правилото на ПРОИЗВОДСТВОТО (не на ремонта), покупката е вързана
    направо към суровината — по лот, без ред без лот;
  ③ лот, който е на склад, не се купува (stock_move_forced_lot_multi
    19.0.4.9.0 — ход с няколко лота);
  ④ след приемането (Input → склад) суровината се резервира с лота си;
  ⑤ обковът на по-късна операция е от склада, make_to_stock, без пик;
  ⑥ стъклото на първата операция си остава в ПфП (както досега);
  ⑦ „Update BoM“ и смяна на мястото на МО-то не връщат по-късната
    операция в буфера;
  ⑧ прът от разкроя на по-късна операция пак минава през ПфП и се казва.
"""
from unittest.mock import patch

from odoo import Command
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestFirstOperationOnly(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, lang="en_US"))
        cls.wh = cls.env["stock.warehouse"].create({
            "name": "WH T11228", "code": "T1228",
            "manufacture_steps": "pbm", "reception_steps": "two_steps"})
        cls.stock = cls.wh.lot_stock_id
        cls.pbm = cls.wh.pbm_loc_id
        cls.prod_loc = cls.env["stock.location"].search(
            [("usage", "=", "production"),
             ("company_id", "=", cls.env.company.id)], limit=1)
        cls.wh.manu_type_id.staged_preparation_enabled = True
        cls.mto = cls.env.ref("stock.route_warehouse0_mto")
        cls.mto.active = True
        cls.buy = cls.env.ref("purchase_stock.route_warehouse0_buy")
        # Двете правила Stock → Production (MTO) от постановката на клиента:
        # на производството (от склада) и още едно със същия маршрут, но с
        # друг тип операция (там — на ремонта). На клиента поредността им е
        # еднаква и печели което даде базата; тук чуждото е ПРЕДИ, за да е
        # проверката детерминистична: суровината на МО пак взима своето.
        cls.mrp_rule = cls.wh.manufacture_mto_pull_id
        cls.mrp_rule.active = True
        cls.other_type = cls.wh.int_type_id
        cls.other_rule = cls.mrp_rule.copy({
            "name": "T1228 Stock → Production (other type)",
            "picking_type_id": cls.other_type.id,
            "sequence": cls.mrp_rule.sequence - 1,
        })
        cls.vendor = cls.env["res.partner"].create({"name": "T1228 Glass Vendor"})
        glass_categ = cls.env["product.category"].create({"name": "T1228 Glass"})
        Product = cls.env["product.product"]
        cls.frame = Product.create({"name": "T1228 frame", "is_storable": True})
        cls.no_op = Product.create({"name": "T1228 no-op part", "is_storable": True})
        cls.accessory = Product.create({
            "name": "T1228 glazing accessory", "is_storable": True})
        cls.extra = Product.create({
            "name": "T1228 later extra", "is_storable": True})

        def glass(name):
            return Product.create({
                "name": name, "is_storable": True, "tracking": "lot",
                "categ_id": glass_categ.id,
                "route_ids": [Command.set((cls.mto | cls.buy).ids)],
                "seller_ids": [Command.create({
                    "partner_id": cls.vendor.id, "price": 10.0})],
            })
        cls.glass = glass("T1228 montage glass")
        cls.glass_first = glass("T1228 shop glass")
        Lot = cls.env["stock.lot"]
        cls.lot_a = Lot.create({"name": "T1228-A", "product_id": cls.glass.id,
                                "po_split": True})
        cls.lot_b = Lot.create({"name": "T1228-B", "product_id": cls.glass.id,
                                "po_split": True})
        cls.lot_0 = Lot.create({"name": "T1228-0",
                                "product_id": cls.glass_first.id,
                                "po_split": True})
        cls.window = Product.create({"name": "T1228 window", "is_storable": True})
        wc = cls.env["mrp.workcenter"].create({"name": "T1228 WC"})
        cls.bom = cls.env["mrp.bom"].create({
            "product_tmpl_id": cls.window.product_tmpl_id.id,
            "product_qty": 1.0, "consumption": "flexible",
            "operation_ids": [
                Command.create({"name": "Production", "sequence": 12,
                                "workcenter_id": wc.id}),
                Command.create({"name": "L GlazingSF", "sequence": 16,
                                "workcenter_id": wc.id}),
                Command.create({"name": "L Glazing", "sequence": 17,
                                "workcenter_id": wc.id}),
            ]})
        cls.op_first, cls.op_sf, cls.op_glazing = cls.bom.operation_ids.sorted("sequence")
        cls.bom.bom_line_ids = [
            Command.create({"product_id": cls.frame.id, "product_qty": 2.0,
                            "operation_id": cls.op_first.id}),
            Command.create({"product_id": cls.no_op.id, "product_qty": 1.0}),
            Command.create({"product_id": cls.glass_first.id, "product_qty": 1.0,
                            "operation_id": cls.op_first.id}),
            Command.create({"product_id": cls.accessory.id, "product_qty": 3.0,
                            "operation_id": cls.op_sf.id}),
            Command.create({"product_id": cls.glass.id, "product_qty": 10.0,
                            "operation_id": cls.op_glazing.id}),
        ]
        Quant = cls.env["stock.quant"]
        for product in (cls.frame, cls.no_op, cls.accessory, cls.extra):
            Quant._update_available_quantity(product, cls.stock, 100.0)

    # ── помощници ──────────────────────────────────────────────────────
    @staticmethod
    def _by_lot():
        """Делът на лота при разделянето на набавянето (вместо парчетата на
        позицията от LogiKal): A — 4, B — 6, лотът на първата операция — 1."""
        from odoo.addons.stock_move_forced_lot_multi.models.stock_rule import (
            StockRule)
        qtys = {"T1228-A": 4.0, "T1228-B": 6.0, "T1228-0": 1.0}

        def _fake(self, lot, procurement, po_split_count):
            return qtys.get(lot.name, 0.0)
        return patch.object(StockRule, "_get_split_qty_for_lot", _fake)

    def _mo(self):
        mo = self.env["mrp.production"].create({
            "product_id": self.window.id, "product_qty": 1.0,
            "bom_id": self.bom.id, "picking_type_id": self.wh.manu_type_id.id})
        raws = mo.move_raw_ids
        raws.filtered(lambda m: m.product_id == self.glass).forced_lot_ids = (
            self.lot_a | self.lot_b)
        raws.filtered(lambda m: m.product_id == self.glass_first).forced_lot_ids = (
            self.lot_0)
        with self._by_lot():
            mo.action_confirm()
        return mo

    def _prepare(self, mo):
        mo.state = "preparation"
        with patch.object(type(mo), "_staged_trolleys_and_export",
                          return_value=True):
            mo._staged_do_prepare()

    def _raws(self, mo, product):
        return mo.move_raw_ids.filtered(
            lambda m: m.product_id == product and m.state != "cancel")

    def _pc_moves(self, mo):
        """Всичко, което тече към буфера за това МО (PC трансферите)."""
        moves = self.env["stock.move"].search([
            ("location_dest_id", "=", self.pbm.id),
            ("state", "not in", ("cancel",)),
        ])
        return moves.filtered(
            lambda m: m.reference_ids & mo.reference_ids
            or m.move_dest_ids.raw_material_production_id == mo
            or m.staged_consumption_ids.raw_material_production_id == mo)

    def _po_lines(self, product):
        return self.env["purchase.order.line"].search(
            [("product_id", "=", product.id)])

    # ── ① ⑤ ⑥ ПфП само за първата операция ──────────────────────────
    def test_pfp_carries_only_first_operation(self):
        mo = self._mo()
        self.assertEqual(mo._staged_first_operation(), self.op_first)
        self.assertTrue(mo._staged_is_first_operation(self._raws(mo, self.no_op)),
                        "ред без операция = първата")
        self._prepare(mo)
        pc_products = self._pc_moves(mo).product_id
        self.assertIn(self.frame, pc_products)
        self.assertIn(self.no_op, pc_products)
        # ⑥ стъклото на първата операция — в ПфП, както досега
        self.assertIn(self.glass_first, pc_products)
        self.assertEqual(self._raws(mo, self.glass_first).location_id, self.pbm)
        # ① ⑤ по-късните операции — НЕ
        self.assertNotIn(self.accessory, pc_products,
                         "обковът на остъкляването влезе в ПфП (PC/00158)")
        self.assertNotIn(self.glass, pc_products,
                         "стъклото на монтажа влезе в ПфП")
        acc = self._raws(mo, self.accessory)
        self.assertEqual(acc.location_id, self.stock)
        self.assertEqual(acc.procure_method, "make_to_stock")
        self.assertEqual(acc.location_dest_id, self.prod_loc)
        self.assertFalse(acc.staged_pick_move_id)
        self.assertTrue(any(
            "later operations" in (msg.body or "") for msg in mo.message_ids),
            "няма бележка за по-късните операции")

    # ── ② ③ стъклото на монтажа: от склада, MTO, по лот ─────────────
    def test_later_glass_from_stock_bought_per_lot_once(self):
        # лот A е на склад → не се купува
        self.env["stock.quant"]._update_available_quantity(
            self.glass, self.stock, 4.0, lot_id=self.lot_a)
        mo = self._mo()
        glass = self._raws(mo, self.glass)
        self.assertEqual(glass.location_id, self.stock)
        self.assertEqual(glass.location_dest_id, self.prod_loc)
        self.assertAlmostEqual(sum(glass.mapped("product_uom_qty")), 10.0)
        a_move = glass.filtered(lambda m: m.forced_lot_ids == self.lot_a)
        b_move = glass.filtered(lambda m: m.forced_lot_ids == self.lot_b)
        self.assertEqual(len(a_move), 1)
        self.assertEqual(len(b_move), 1)
        self.assertEqual(a_move.procure_method, "make_to_stock")
        self.assertAlmostEqual(a_move.product_uom_qty, 4.0)
        self.assertEqual(a_move.move_line_ids.lot_id, self.lot_a)
        self.assertEqual(b_move.procure_method, "make_to_order")
        self.assertAlmostEqual(b_move.product_uom_qty, 6.0)
        # правилото на производството, не другото със същия маршрут
        self.assertEqual(b_move.rule_id, self.mrp_rule)
        lines = self._po_lines(self.glass)
        self.assertEqual(len(lines), 1, "лот A се купи наново")
        self.assertEqual(lines.forced_lot_ids, self.lot_b)
        self.assertAlmostEqual(lines.product_qty, 6.0)
        self.assertIn(b_move, lines.move_dest_ids,
                      "покупката не е вързана към суровината")
        # ④ приемането → Input → склада → суровината е резервирана с лота си
        po = lines.order_id
        po.button_confirm()
        receipt = po.picking_ids
        self.assertEqual(len(receipt), 1)
        # в покупката е и стъклото на първата операция (свой лот)
        for move in receipt.move_ids:
            move.quantity = move.product_uom_qty
            move.move_line_ids.lot_id = move.purchase_line_id.forced_lot_ids[:1]
        receipt.move_ids.picked = True
        receipt.button_validate()
        internal = self.env["stock.move"].search([
            ("product_id", "=", self.glass.id),
            ("location_id", "=", self.wh.wh_input_stock_loc_id.id),
            ("location_dest_id", "child_of", self.stock.id),
            ("state", "not in", ("done", "cancel")),
        ]).picking_id
        self.assertTrue(internal, "няма трансфер Input → склад")
        internal.action_assign()
        for move in internal.move_ids:
            move.quantity = move.product_uom_qty
        internal.move_ids.picked = True
        internal.button_validate()
        if b_move.state != "assigned":
            b_move._action_assign()
        self.assertEqual(b_move.state, "assigned")
        self.assertEqual(b_move.move_line_ids.lot_id, self.lot_b)
        self.assertEqual(b_move.move_line_ids.location_id, self.stock)

    # ── ⑦ Update BoM и смяна на мястото ─────────────────────────────
    def test_update_bom_keeps_later_operations_on_stock(self):
        mo = self._mo()
        self.bom.bom_line_ids = [Command.create({
            "product_id": self.extra.id, "product_qty": 1.0,
            "operation_id": self.op_sf.id})]
        with self._by_lot():
            mo.action_update_bom()
        extra = self._raws(mo, self.extra)
        self.assertEqual(len(extra), 1)
        self.assertEqual(extra.location_id, self.stock)
        self.assertEqual(extra.procure_method, "make_to_stock")
        self.assertTrue(all(
            m.location_id == self.stock for m in self._raws(mo, self.glass)))
        self.assertEqual(self._raws(mo, self.accessory).location_id, self.stock)

    def test_draft_location_change_keeps_later_operations_on_stock(self):
        mo = self.env["mrp.production"].create({
            "product_id": self.window.id, "product_qty": 1.0,
            "bom_id": self.bom.id, "picking_type_id": self.wh.manu_type_id.id})
        mo.location_src_id = self.stock
        mo.location_src_id = self.pbm
        self.assertEqual(self._raws(mo, self.glass).location_id, self.stock)
        self.assertEqual(self._raws(mo, self.accessory).location_id, self.stock)
        # първата операция — по мястото на МО-то, както досега
        self.assertEqual(self._raws(mo, self.glass_first).location_id, self.pbm)
        # и самото изчисление на ядрото (без пресъздаване на ходовете)
        moves = mo.move_raw_ids
        moves._compute_location_id()
        self.assertEqual(self._raws(mo, self.glass).location_id, self.stock)

    # ── ⑧ прът от разкроя на по-късна операция ──────────────────────
    def test_cut_bar_on_later_operation_still_goes_through_pfp(self):
        mo = self._mo()
        Production = type(mo)
        with patch.object(Production, "_staged_whole_bar_plan",
                          lambda self: {self.env["product.product"].browse(
                              self._context.get("t1228_bar")): (3.0, [])}):
            self._prepare(mo.with_context(t1228_bar=self.accessory.id))
        self.assertIn(self.accessory, self._pc_moves(mo).product_id,
                      "прът от разкроя на по-късна операция остана без ПфП")
        self.assertTrue(any(
            "cutting plan" in (msg.body or "") for msg in mo.message_ids))

    def test_bom_without_operations_is_all_first(self):
        bom = self.env["mrp.bom"].create({
            "product_tmpl_id": self.window.product_tmpl_id.id,
            "product_qty": 1.0, "consumption": "flexible",
            "bom_line_ids": [Command.create({
                "product_id": self.accessory.id, "product_qty": 1.0})]})
        mo = self.env["mrp.production"].create({
            "product_id": self.window.id, "product_qty": 1.0,
            "bom_id": bom.id, "picking_type_id": self.wh.manu_type_id.id})
        self.assertFalse(mo._staged_first_operation())
        self.assertTrue(mo._staged_is_first_operation(mo.move_raw_ids))
        mo.action_confirm()
        self._prepare(mo)
        self.assertIn(self.accessory, self._pc_moves(mo).product_id)

    # ── ⑨ материалите от рафта — изредени, за сведение (Любо, 10.12) ─
    def _bom_with_moved_material(self):
        """Отделен артикул, преместен на по-късна операция — без наличност."""
        moved = self.env["product.product"].create({
            "name": "T1228 moved article", "is_storable": True})
        self.bom.bom_line_ids = [Command.create({
            "product_id": moved.id, "product_qty": 2.0,
            "operation_id": self.op_sf.id})]
        return moved

    def test_shelf_rows_list_later_materials_with_availability(self):
        moved = self._bom_with_moved_material()
        mo = self._mo()
        rows = dict((m.product_id, status) for m, status in mo._staged_shelf_rows())
        self.assertEqual(rows.get(self.accessory), "available")
        self.assertEqual(rows.get(moved), "short",
                         "преместеният материал без наличност не е казан")
        self.assertNotIn(self.frame, rows, "първата операция не е от рафта")
        self.assertNotIn(self.no_op, rows, "ред без операция = първата")
        self.assertNotIn(self.glass, rows, "стъклото не се изрежда")
        # прозорецът за одобрение — преди „Да“
        wiz = self.env["mrp.production.prepare.wizard"].create(
            {"production_ids": [Command.set(mo.ids)]})
        html = str(wiz.shelf_html or "")
        self.assertIn("T1228 moved article", html)
        self.assertIn("L GlazingSF", html)
        self.assertIn("Not available", html)
        self.assertIn(mo.name, html)
        self.assertNotIn("T1228 frame", html)
        self.assertNotIn("T1228 montage glass", html)

    def test_shelf_note_after_prepare_does_not_block(self):
        moved = self._bom_with_moved_material()
        mo = self._mo()
        self._prepare(mo)
        self.assertNotIn(moved, self._pc_moves(mo).product_id)
        self.assertEqual(self._raws(mo, moved).location_id, self.stock)
        note = [msg.body for msg in mo.message_ids
                if "later operations" in (msg.body or "")]
        self.assertTrue(note, "няма бележка за по-късните операции")
        self.assertIn("T1228 moved article", note[0])
        self.assertIn("Not available", note[0])
        self.assertIn("L GlazingSF", note[0])

    def test_shelf_empty_without_later_operations(self):
        bom = self.env["mrp.bom"].create({
            "product_tmpl_id": self.window.product_tmpl_id.id,
            "product_qty": 1.0, "consumption": "flexible",
            "bom_line_ids": [Command.create({
                "product_id": self.accessory.id, "product_qty": 1.0})]})
        mo = self.env["mrp.production"].create({
            "product_id": self.window.id, "product_qty": 1.0,
            "bom_id": bom.id, "picking_type_id": self.wh.manu_type_id.id})
        mo.action_confirm()
        self.assertEqual(mo._staged_shelf_rows(), [])
        wiz = self.env["mrp.production.prepare.wizard"].create(
            {"production_ids": [Command.set(mo.ids)]})
        self.assertFalse(wiz.shelf_html)

    def test_bar_of_the_shared_cutting_run_goes_through_pfp(self):
        """Прът на по-късна операция в МО, което НЕ е собственик на шаблона.

        Реален случай (26-003658-1, 10.12): разкроят е общ за трите МО-та, целите
        пръти отиват с МО-то собственик; в другото МО прътът остана на рафта.
        """
        mo = self._mo()
        Opt = self.env.get("mrp.cutting.optimization")
        if Opt is None or "pattern_ids" not in Opt._fields:
            self.skipTest("няма разкрой")
        opt = Opt.create({"name": "T1228 shared cut", "material_domain": "mrp_production"})
        self.env["mrp.cutting.pattern"].create({
            "optimization_id": opt.id, "name": "P1", "usage_count": 1,
            "bar_capacity_mm": 6000, "remnant_length": 0, "cuts_json": "{}",
            "bar_product_id": self.accessory.id})
        mo.staged_cutting_optimization_id = opt
        # МО-то не е собственик: в неговия план прътът го няма
        self.assertFalse(mo._staged_whole_bar_plan())
        self.assertNotIn(self.accessory, dict(
            (m.product_id, s) for m, s in mo._staged_shelf_rows()),
            "прът на разкроя е изреден като материал от рафта")
        self._prepare(mo)
        self.assertIn(self.accessory, self._pc_moves(mo).product_id,
                      "прът на общия разкрой остана на рафта")

    # ── ⑩ празната първа операция не се брои (Любо, 10.12, 2.36.2) ──
    def test_empty_first_operation_is_skipped(self):
        """Като рецепта 733 / M001998: „L Engineering“ (seq 10) без редове пред
        Production — материалите на Production остават в ПфП."""
        wc = self.op_first.workcenter_id
        self.bom.operation_ids = [Command.create({
            "name": "L Engineering", "sequence": 5, "workcenter_id": wc.id})]
        engineering = self.bom.operation_ids.filtered(lambda o: o.name == "L Engineering")
        moved = self._bom_with_moved_material()
        mo = self._mo()
        self.assertEqual(mo._staged_first_operation(), self.op_first,
                         "празната операция се брои за първа")
        self.assertNotEqual(mo._staged_first_operation(), engineering)
        rows = dict((m.product_id, s) for m, s in mo._staged_shelf_rows())
        self.assertNotIn(self.frame, rows)
        self.assertIn(moved, rows, "преместеният материал не е изреден")
        self._prepare(mo)
        pc_products = self._pc_moves(mo).product_id
        self.assertIn(self.frame, pc_products,
                      "материалът на Production излезе от ПфП (M001998)")
        self.assertIn(self.no_op, pc_products)
        self.assertNotIn(self.accessory, pc_products)
        self.assertNotIn(moved, pc_products)
        self.assertEqual(self._raws(mo, self.frame).location_id, self.pbm)

    def test_no_operation_with_materials_is_all_first(self):
        """Операции има, но по никоя няма материали ⇒ всичко е първо."""
        wc = self.op_first.workcenter_id
        bom = self.env["mrp.bom"].create({
            "product_tmpl_id": self.window.product_tmpl_id.id,
            "product_qty": 1.0, "consumption": "flexible",
            "operation_ids": [
                Command.create({"name": "L Engineering", "sequence": 5, "workcenter_id": wc.id}),
                Command.create({"name": "L Frame", "sequence": 16, "workcenter_id": wc.id}),
            ],
            "bom_line_ids": [Command.create({
                "product_id": self.accessory.id, "product_qty": 1.0})]})
        mo = self.env["mrp.production"].create({
            "product_id": self.window.id, "product_qty": 1.0,
            "bom_id": bom.id, "picking_type_id": self.wh.manu_type_id.id})
        self.assertFalse(mo._staged_first_operation())
        mo.action_confirm()
        self._prepare(mo)
        self.assertIn(self.accessory, self._pc_moves(mo).product_id)
