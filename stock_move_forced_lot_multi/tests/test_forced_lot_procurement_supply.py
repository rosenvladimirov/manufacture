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

from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged

from odoo.addons.stock_move_forced_lot_multi.models.stock_rule import StockRule


@tagged("post_install", "-at_install")
class TestForcedLotProcurementSupply(TransactionCase):
    """Набавяне на форсиран лот — Теолино dev19, 08.12 (S26-003564-2 → P00160).

    Бъг (2): до редовете с лот покупката раждаше и ред БЕЗ лот за същото
    стъкло (остатъкът от делението по лот) — двойно количество и приемане,
    което не се валидира.
    Бъг (3): лот, който е на склад свободен или на отворена покупка, се
    купуваше наново — MTO ходът набавя цялото си количество.

    Всичко се строи тук: собствен склад, продукт по лот, доставчик, маршрут
    „Купи“ и MTO ход от склада към вътрешно място (като pick-а към
    Pre-Production). Данни от базата не се ползват.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.warehouse = cls.env["stock.warehouse"].create({
            "name": "Forced Lot Supply WH",
            "code": "FLSW",
            "company_id": cls.company.id,
        })
        cls.stock = cls.warehouse.lot_stock_id
        # вътрешно място ИЗВЪН склада (както Pre-Production спрямо рафта)
        cls.preprod = cls.env["stock.location"].create({
            "name": "FLSW Pre-Production",
            "usage": "internal",
            "location_id": cls.warehouse.view_location_id.id,
        })
        cls.vendor = cls.env["res.partner"].create({"name": "FLSW Glass Vendor"})
        cls.buy_route = cls.env.ref("purchase_stock.route_warehouse0_buy")
        cls.product = cls.env["product.product"].create({
            "name": "FLSW Insulated Glass",
            "is_storable": True,
            "tracking": "lot",
            "route_ids": [Command.set(cls.buy_route.ids)],
            "seller_ids": [Command.create({
                "partner_id": cls.vendor.id,
                "price": 10.0,
            })],
        })
        cls.lot_a = cls.env["stock.lot"].create({
            "name": "FLSW-A", "product_id": cls.product.id, "po_split": True,
        })
        cls.lot_b = cls.env["stock.lot"].create({
            "name": "FLSW-B", "product_id": cls.product.id, "po_split": True,
        })

    # ------------------------------------------------------------ помощници

    def _move(self, qty, lot, procure_method="make_to_order", picking_type=True,
              location=None):
        vals = {
            "product_id": self.product.id,
            "product_uom_qty": qty,
            "product_uom": self.product.uom_id.id,
            "location_id": (location or self.stock).id,
            "location_dest_id": self.preprod.id,
            "procure_method": procure_method,
            "forced_lot_ids": [Command.set(lot.ids)],
            "warehouse_id": self.warehouse.id,
        }
        if picking_type:
            vals["picking_type_id"] = self.warehouse.int_type_id.id
        return self.env["stock.move"].create(vals)

    def _po_lines(self):
        return self.env["purchase.order.line"].search(
            [("product_id", "=", self.product.id)]
        )

    def _put_in_stock(self, lot, qty, days_ago=0):
        in_date = fields.Datetime.now() - timedelta(days=days_ago)
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.stock, qty, lot_id=lot, in_date=in_date
        )

    def _procurement(self, qty, lots):
        return self.env["stock.rule"].Procurement(
            self.product, qty, self.product.uom_id, self.stock,
            "FLSW", "FLSW-TEST", self.company,
            {
                "forced_lot_ids": lots,
                "company_id": self.company,
                "warehouse_id": self.warehouse,
            },
        )

    @staticmethod
    def _undercount(fraction):
        """Делението по лот връща по-малко от търсенето — както pick ходът
        без logikal позиция (product_uom_qty × final_quantity < бройките)."""
        def _fake(self, lot, procurement, po_split_count):
            return procurement.product_qty * fraction
        return patch.object(StockRule, "_get_split_qty_for_lot", _fake)

    # ------------------------------------------------------------ бъг (2)

    def test_single_lot_procurement_keeps_whole_demand(self):
        """Един po_split лот: цялото търсене остава на лота, няма родител без лот."""
        with self._undercount(0.2):
            procs = self.env["stock.rule"]._split_forced_lot_procurements(
                [self._procurement(10.0, self.lot_a)]
            )
        self.assertEqual(len(procs), 1)
        self.assertEqual(procs[0].values["forced_lot_ids"], self.lot_a)
        self.assertAlmostEqual(procs[0].product_qty, 10.0)

    def test_multi_lot_remainder_is_spread_over_the_lots(self):
        """Няколко po_split лота без остатъчни лотове: сборът е търсенето,
        пропорционално на изведеното, и нищо не отива в родител без лот."""
        values = iter([1.0, 3.0])

        def _fake(self, lot, procurement, po_split_count):
            return next(values)

        with patch.object(StockRule, "_get_split_qty_for_lot", _fake):
            procs = self.env["stock.rule"]._split_forced_lot_procurements(
                [self._procurement(8.0, self.lot_a | self.lot_b)]
            )
        self.assertEqual(len(procs), 2)
        self.assertTrue(all(p.values["forced_lot_ids"] for p in procs))
        by_lot = {p.values["forced_lot_ids"]: p.product_qty for p in procs}
        self.assertAlmostEqual(by_lot[self.lot_a], 2.0)
        self.assertAlmostEqual(by_lot[self.lot_b], 6.0)

    def test_mto_move_buys_no_line_without_lot(self):
        """MTO ход с един лот → един ред в покупката, с лота и цялото
        количество; ред без лот няма (P00160: ред 800, 27,01 m² без лот)."""
        move = self._move(10.0, self.lot_a)
        with self._undercount(0.2):
            move._action_confirm()
        lines = self._po_lines()
        self.assertFalse(
            lines.filtered(lambda line: not line.forced_lot_ids),
            "ред без лот в покупката",
        )
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines.forced_lot_ids, self.lot_a)
        self.assertAlmostEqual(lines.product_qty, 10.0)
        self.assertIn(move, lines.move_dest_ids)

    def test_multi_lot_sum_over_demand_is_not_scaled_down(self):
        """Ревю 08.12, т. 3: изведеното без позиция е ОБЩОТО за лота. Сбор над
        търсенето не се намалява пропорционално — лот, нужен само тук (1), не
        остава с 0,27 от площта си; поведението е старото (родителят отпада)."""
        values = iter([1.0, 10.0])

        def _fake(self, lot, procurement, po_split_count):
            return next(values)

        with patch.object(StockRule, "_get_split_qty_for_lot", _fake):
            procs = self.env["stock.rule"]._split_forced_lot_procurements(
                [self._procurement(3.0, self.lot_a | self.lot_b)]
            )
        by_lot = {p.values["forced_lot_ids"]: p.product_qty for p in procs}
        self.assertEqual(len(procs), 2)
        self.assertAlmostEqual(by_lot[self.lot_a], 1.0)
        self.assertAlmostEqual(by_lot[self.lot_b], 10.0)

    # ------------------------------------------------------------ бъг (3)

    def test_free_stock_of_the_lot_is_not_bought(self):
        """Лотът е на склад свободен → не се купува; ходът резервира ТОЧНО
        него, дори когато друг лот на продукта е по-стар (FIFO)."""
        self._put_in_stock(self.lot_b, 10.0, days_ago=10)
        self._put_in_stock(self.lot_a, 10.0)
        move = self._move(4.0, self.lot_a)
        move._action_confirm()
        self.assertFalse(self._po_lines(), "свободният лот е купен наново")
        self.assertEqual(move.procure_method, "make_to_stock")
        self.assertTrue(move.forced_lot_reserve_only)
        self.assertEqual(move.state, "assigned")
        self.assertEqual(move.move_line_ids.lot_id, self.lot_a)

    def test_lot_reserved_by_another_move_is_bought(self):
        """Лотът е на склад, но резервиран от друг ход (друго МО) → купува се."""
        self._put_in_stock(self.lot_a, 10.0)
        other = self._move(10.0, self.lot_a, procure_method="make_to_stock")
        other._action_confirm()
        self.assertEqual(other.state, "assigned")
        move = self._move(4.0, self.lot_a)
        move._action_confirm()
        lines = self._po_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines.forced_lot_ids, self.lot_a)
        self.assertAlmostEqual(lines.product_qty, 4.0)
        self.assertEqual(move.procure_method, "make_to_order")

    def test_unreserved_demand_of_another_move_counts_partial_shortfall(self):
        """Друг ход за същия лот още не е резервирал (8 от 10) → свободни са 2;
        от търсене 4 се взимат 2 от склада, купуват се само 2."""
        self._put_in_stock(self.lot_a, 10.0)
        other = self._move(8.0, self.lot_a, procure_method="make_to_stock",
                           picking_type=False)
        other._action_confirm()
        self.assertEqual(other.state, "confirmed")
        move = self._move(4.0, self.lot_a)
        move._action_confirm()
        lines = self._po_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines.forced_lot_ids, self.lot_a)
        self.assertAlmostEqual(lines.product_qty, 2.0)
        self.assertEqual(move.procure_method, "make_to_order")
        self.assertAlmostEqual(move.product_uom_qty, 2.0)
        taken = self.env["stock.move"].search([
            ("product_id", "=", self.product.id),
            ("forced_lot_reserve_only", "=", True),
        ])
        self.assertEqual(len(taken), 1)
        self.assertAlmostEqual(taken.product_uom_qty, 2.0)
        self.assertEqual(taken.state, "assigned")
        self.assertEqual(taken.move_line_ids.lot_id, self.lot_a)

    def test_same_batch_shares_the_free_stock(self):
        """Два хода в едно потвърждаване делят свободното: 5 на склад, 4 + 4
        търсене → купуват се 3."""
        self._put_in_stock(self.lot_a, 5.0)
        moves = self._move(4.0, self.lot_a) | self._move(4.0, self.lot_a)
        moves._action_confirm()
        lines = self._po_lines()
        self.assertEqual(len(lines), 1)
        self.assertAlmostEqual(lines.product_qty, 3.0)

    def test_open_purchase_of_the_lot_is_not_bought_again(self):
        """Лотът е на отворена покупка, още неполучен и незает → не се купува
        втори път; след приемането ходът резервира лота."""
        po = self.env["purchase.order"].create({
            "partner_id": self.vendor.id,
            "picking_type_id": self.warehouse.in_type_id.id,
            "order_line": [Command.create({
                "product_id": self.product.id,
                "product_qty": 10.0,
                "forced_lot_ids": [Command.set(self.lot_a.ids)],
            })],
        })
        po.button_confirm()
        move = self._move(4.0, self.lot_a)
        move._action_confirm()
        lines = self._po_lines()
        self.assertEqual(lines, po.order_line, "отвореният лот е купен наново")
        self.assertAlmostEqual(lines.product_qty, 10.0)
        self.assertEqual(move.procure_method, "make_to_stock")
        self.assertIn(move, po.order_line.move_dest_ids, "покритото не е вързано към реда")
        receipt = po.picking_ids
        receipt.move_ids.quantity = 10.0
        receipt.move_ids.picked = True
        receipt.button_validate()
        self.assertEqual(receipt.state, "done")
        move._action_assign()
        self.assertEqual(move.state, "assigned")
        self.assertEqual(move.move_line_ids.lot_id, self.lot_a)

    # ------------------------------------------------------------ ревю 08.12

    def _rfq(self, qty, lot, location_final=None, confirm=False):
        line_vals = {
            "product_id": self.product.id,
            "product_qty": qty,
            "forced_lot_ids": [Command.set(lot.ids)],
        }
        if location_final:
            line_vals["location_final_id"] = location_final.id
        po = self.env["purchase.order"].create({
            "partner_id": self.vendor.id,
            "picking_type_id": self.warehouse.in_type_id.id,
            "order_line": [Command.create(line_vals)],
        })
        if confirm:
            po.button_confirm()
        return po

    def _shelf(self):
        return self.env["stock.location"].create({
            "name": "FLSW Shelf", "usage": "internal", "location_id": self.stock.id,
        })

    def test_purchase_not_reaching_the_move_location_is_bought(self):
        """Т. 1: покупката приема в склада, а ходът е от рафт под него и нищо
        не носи стъклото дотам → излишъкът ѝ не се брои, купува се."""
        shelf = self._shelf()
        self._rfq(10.0, self.lot_a)
        move = self._move(4.0, self.lot_a, location=shelf)
        move._action_confirm()
        self.assertEqual(move.procure_method, "make_to_order")
        self.assertFalse(move.forced_lot_reserve_only)
        self.assertAlmostEqual(sum(self._po_lines().mapped("product_qty")), 14.0)

    def test_purchase_with_final_location_under_the_move_counts(self):
        """Т. 1: крайното място на реда (от набавянето, push верига) е рафтът
        на хода → излишъкът се брои, не се купува наново."""
        shelf = self._shelf()
        po = self._rfq(10.0, self.lot_a, location_final=shelf)
        move = self._move(4.0, self.lot_a, location=shelf)
        move._action_confirm()
        self.assertEqual(move.procure_method, "make_to_stock")
        self.assertEqual(self._po_lines(), po.order_line)
        self.assertAlmostEqual(po.order_line.product_qty, 10.0)
        self.assertIn(move, po.order_line.move_dest_ids)

    def test_draft_rfq_cover_is_linked_and_chained_on_confirm(self):
        """Т. 2: покритото от чернова покупка се закача към реда; при
        потвърждаване ядрото го свързва с приемането, а след приемането ходът
        резервира точно лота си."""
        po = self._rfq(10.0, self.lot_a)
        move = self._move(4.0, self.lot_a)
        move._action_confirm()
        self.assertEqual(move.procure_method, "make_to_stock")
        self.assertIn(move, po.order_line.move_dest_ids)
        po.button_confirm()
        receipt = po.picking_ids
        self.assertIn(move, receipt.move_ids.move_dest_ids)
        receipt.move_ids.quantity = 10.0
        receipt.move_ids.picked = True
        receipt.button_validate()
        move._action_assign()
        self.assertEqual(move.state, "assigned")
        self.assertEqual(move.move_line_ids.lot_id, self.lot_a)

    def test_cover_from_stock_and_purchase_are_separate_moves(self):
        """Т. 2: 3 свободни + 5 излишък по покупка за търсене 10 → три хода:
        3 от склада (без връзка), 5 вързани към реда, 2 се купуват."""
        self._put_in_stock(self.lot_a, 3.0)
        po = self._rfq(5.0, self.lot_a)
        move = self._move(10.0, self.lot_a)
        move._action_confirm()
        moves = self.env["stock.move"].search([
            ("product_id", "=", self.product.id),
            ("location_dest_id", "=", self.preprod.id),
        ])
        covered = moves.filtered("forced_lot_reserve_only")
        self.assertEqual(len(covered), 2)
        linked = covered.filtered(lambda m: po.order_line in m.created_purchase_line_ids)
        self.assertEqual(len(linked), 1)
        self.assertAlmostEqual(linked.product_uom_qty, 5.0)
        self.assertAlmostEqual((covered - linked).product_uom_qty, 3.0)
        self.assertEqual(move.procure_method, "make_to_order")
        self.assertAlmostEqual(move.product_uom_qty, 2.0)
        # недостигът се слива в същия ред (черновата покупка)
        self.assertAlmostEqual(sum(self._po_lines().mapped("product_qty")), 7.0)

    def test_cancelled_purchase_treats_the_cover_like_core(self):
        """Т. 2: отказ на покупката — ядрото връща вързаните ходове в
        make_to_stock и ги пуска от реда; нашият ход не остава скрит."""
        po = self._rfq(10.0, self.lot_a)
        move = self._move(4.0, self.lot_a)
        move._action_confirm()
        self.assertIn(move, po.order_line.move_dest_ids)
        po.button_cancel()
        self.assertEqual(move.procure_method, "make_to_stock")
        self.assertNotEqual(move.state, "cancel")

    def test_other_lot_reserved_by_competitor_is_not_its_cover(self):
        """Т. 6: друг ход за лот A е резервирал лот B (ядрото взима по FIFO) —
        нуждата му от A остава и A не е свободен за новото МО."""
        self._put_in_stock(self.lot_b, 10.0, days_ago=10)
        self._put_in_stock(self.lot_a, 10.0)
        other = self._move(10.0, self.lot_a, procure_method="make_to_stock")
        other._action_confirm()
        other._action_assign()
        if self.lot_b not in other.move_line_ids.lot_id:
            self.skipTest("резервацията вече взима само форсирания лот")
        move = self._move(4.0, self.lot_a)
        move._action_confirm()
        self.assertEqual(move.procure_method, "make_to_order")
        self.assertAlmostEqual(sum(self._po_lines().mapped("product_qty")), 4.0)

    def test_quantity_increase_keeps_the_cover_and_procures_the_rest(self):
        """Т. 5: увеличение на покрит ход (mrp _run_procurement при промяна на
        суровина в потвърдено МО). Ядрото го връщаше в MTO → без предшественик
        не резервира никога, а разликата се купуваше без проверка по лот.
        Сега: покритият ход остава make_to_stock и резервиран, разликата минава
        през проверката — 1 свободно се взима, 2 се купуват."""
        self.env["stock.rule"].create({
            "name": "FLSW Stock → Pre-Production (MTO)",
            "action": "pull",
            "procure_method": "make_to_order",
            "location_src_id": self.stock.id,
            "location_dest_id": self.preprod.id,
            "picking_type_id": self.warehouse.int_type_id.id,
            "route_id": self.buy_route.id,
            "warehouse_id": self.warehouse.id,
        })
        self._put_in_stock(self.lot_a, 5.0)
        move = self._move(4.0, self.lot_a)
        move._action_confirm()
        self.assertEqual(move.procure_method, "make_to_stock")
        self.assertEqual(move.state, "assigned")
        move.product_uom_qty = 7.0
        move._run_procurement({move.id: 4.0})
        self.assertEqual(move.procure_method, "make_to_stock")
        self.assertAlmostEqual(move.product_uom_qty, 4.0)
        self.assertEqual(move.state, "assigned")
        moves = self.env["stock.move"].search([
            ("product_id", "=", self.product.id),
            ("location_dest_id", "=", self.preprod.id),
        ])
        self.assertAlmostEqual(sum(moves.mapped("product_uom_qty")), 7.0)
        self.assertAlmostEqual(sum(self._po_lines().mapped("product_qty")), 2.0)

    def test_received_purchase_demand_still_competes_for_the_stock(self):
        """Истинският случай, сценарий Б: лотът е купен и получен за друго МО,
        чийто ход е разрезервиран, но още чака лота. Редът му е получен
        (неполученото е 0), затова нуждата на хода е срещу склада — лотът не
        е свободен и се купува, а не се взима чуждото."""
        other = self._move(10.0, self.lot_a)
        other._action_confirm()
        po = self._po_lines().order_id
        self.assertEqual(len(po), 1)
        po.button_confirm()
        receipt = po.picking_ids
        receipt.move_ids.quantity = 10.0
        receipt.move_ids.picked = True
        receipt.button_validate()
        other._action_assign()
        self.assertEqual(other.state, "assigned")
        other._do_unreserve()
        self.assertIn(other.state, ("confirmed", "waiting"))
        move = self._move(4.0, self.lot_a)
        move._action_confirm()
        self.assertEqual(move.procure_method, "make_to_order")
        self.assertFalse(move.forced_lot_reserve_only)
        self.assertAlmostEqual(
            sum(self._po_lines().filtered(lambda l: l.order_id != po).mapped("product_qty")),
            4.0,
        )

    # ------------------------------------------------------------ няколко лота
    # Любо, #11228, т. 3: стъклото на позиция идва с до 6 лота на ред (ход
    # 256513, M001863). Проверката искаше точно един лот — лот на склад или
    # на отворена покупка се купуваше наново.

    @staticmethod
    def _by_lot(qtys):
        """Делът на лота при разделянето на набавянето — по име на лота."""
        def _fake(self, lot, procurement, po_split_count):
            return qtys.get(lot.name, 0.0)
        return patch.object(StockRule, "_get_split_qty_for_lot", _fake)

    def _flsw_moves(self):
        return self.env["stock.move"].search([
            ("product_id", "=", self.product.id),
            ("location_dest_id", "=", self.preprod.id),
        ])

    def _po_qty_by_lot(self):
        res = {}
        for line in self._po_lines():
            self.assertEqual(len(line.forced_lot_ids), 1, "ред без лот или с няколко")
            res[line.forced_lot_ids.name] = res.get(line.forced_lot_ids.name, 0.0) + line.product_qty
        return res

    def test_multi_lot_free_lot_is_not_bought(self):
        """Лот A (4 от 10) е свободен на склад → отделен ход make_to_stock,
        резервиран точно A; купува се само B (6). Сборът остава 10."""
        self._put_in_stock(self.lot_a, 10.0)
        move = self._move(10.0, self.lot_a | self.lot_b)
        with self._by_lot({"FLSW-A": 4.0, "FLSW-B": 6.0}):
            move._action_confirm()
        moves = self._flsw_moves()
        self.assertAlmostEqual(sum(moves.mapped("product_uom_qty")), 10.0)
        covered = moves.filtered("forced_lot_reserve_only")
        self.assertEqual(covered.forced_lot_ids, self.lot_a)
        self.assertAlmostEqual(covered.product_uom_qty, 4.0)
        self.assertEqual(covered.procure_method, "make_to_stock")
        self.assertEqual(covered.state, "assigned")
        self.assertEqual(covered.move_line_ids.lot_id, self.lot_a)
        self.assertEqual(move.forced_lot_ids, self.lot_b)
        self.assertEqual(move.procure_method, "make_to_order")
        self.assertAlmostEqual(move.product_uom_qty, 6.0)
        self.assertEqual(self._po_qty_by_lot(), {"FLSW-B": 6.0})

    def test_multi_lot_partial_cover_buys_only_the_shortfall_of_the_lot(self):
        """A: 1 от 4 на склад → 1 от склада, 3 се купуват за A (отделен MTO ход
        с лот A), B непипнат остава на оригинала (6). Делението на набавянето
        не купува целия дял на A наново."""
        self._put_in_stock(self.lot_a, 1.0)
        move = self._move(10.0, self.lot_a | self.lot_b)
        with self._by_lot({"FLSW-A": 4.0, "FLSW-B": 6.0}):
            move._action_confirm()
        moves = self._flsw_moves()
        self.assertEqual(len(moves), 3)
        self.assertAlmostEqual(sum(moves.mapped("product_uom_qty")), 10.0)
        self.assertEqual(move.forced_lot_ids, self.lot_b)
        self.assertAlmostEqual(move.product_uom_qty, 6.0)
        a_mto = moves.filtered(
            lambda m: m.forced_lot_ids == self.lot_a and m.procure_method == "make_to_order")
        self.assertAlmostEqual(a_mto.product_uom_qty, 3.0)
        self.assertEqual(self._po_qty_by_lot(), {"FLSW-A": 3.0, "FLSW-B": 6.0})

    def test_multi_lot_all_covered_buys_nothing(self):
        """И двата лота са на склад → нищо не се купува, два хода по лот,
        оригиналът поема последния."""
        self._put_in_stock(self.lot_a, 4.0)
        self._put_in_stock(self.lot_b, 6.0)
        move = self._move(10.0, self.lot_a | self.lot_b)
        with self._by_lot({"FLSW-A": 4.0, "FLSW-B": 6.0}):
            move._action_confirm()
        moves = self._flsw_moves()
        self.assertFalse(self._po_lines())
        self.assertEqual(len(moves), 2)
        self.assertTrue(all(len(m.forced_lot_ids) == 1 for m in moves))
        self.assertTrue(all(m.procure_method == "make_to_stock" for m in moves))
        self.assertAlmostEqual(sum(moves.mapped("product_uom_qty")), 10.0)
        self.assertEqual(set(moves.mapped("state")), {"assigned"})

    def test_multi_lot_open_purchase_of_a_lot_is_not_bought_again(self):
        """Лот B е на отворена покупка (излишък 6) → частта на B се закача към
        реда ѝ, нов ред за B няма; купува се само A."""
        po = self._rfq(6.0, self.lot_b)
        move = self._move(10.0, self.lot_a | self.lot_b)
        with self._by_lot({"FLSW-A": 4.0, "FLSW-B": 6.0}):
            move._action_confirm()
        b_move = self._flsw_moves().filtered(lambda m: m.forced_lot_ids == self.lot_b)
        self.assertEqual(b_move.procure_method, "make_to_stock")
        self.assertIn(b_move, po.order_line.move_dest_ids)
        self.assertEqual(move.forced_lot_ids, self.lot_a)
        self.assertEqual(self._po_qty_by_lot(), {"FLSW-A": 4.0, "FLSW-B": 6.0})
        b_lines = self._po_lines().filtered(lambda l: l.forced_lot_ids == self.lot_b)
        self.assertEqual(len(b_lines), 1)
        self.assertAlmostEqual(b_lines.product_qty, 6.0)

    def test_multi_lot_shares_that_do_not_match_the_demand_change_nothing(self):
        """Дяловете (4 + 2) не стигат търсенето (10) → не се знае чия е нуждата:
        ходът не се пипа, набавя се както досега."""
        self._put_in_stock(self.lot_a, 10.0)
        move = self._move(10.0, self.lot_a | self.lot_b)
        with self._by_lot({"FLSW-A": 4.0, "FLSW-B": 2.0}):
            move._action_confirm()
        self.assertEqual(len(self._flsw_moves()), 1)
        self.assertEqual(move.forced_lot_ids, self.lot_a | self.lot_b)
        self.assertEqual(move.procure_method, "make_to_order")
        self.assertAlmostEqual(sum(self._po_lines().mapped("product_qty")), 10.0)

    def test_multi_lot_with_a_lot_that_does_not_split_changes_nothing(self):
        """Лот без po_split / force_split се набавя с родителя — ходът не се пипа."""
        lot_c = self.env["stock.lot"].create({
            "name": "FLSW-C", "product_id": self.product.id})
        self._put_in_stock(self.lot_a, 10.0)
        move = self._move(10.0, self.lot_a | lot_c)
        with self._by_lot({"FLSW-A": 4.0, "FLSW-C": 6.0}):
            move._action_confirm()
        self.assertEqual(len(self._flsw_moves()), 1)
        self.assertEqual(move.procure_method, "make_to_order")
