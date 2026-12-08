# Copyright 2026 Rosen Vladimirov
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPoSplitProcurement(TransactionCase):
    """Количеството на реда в покупката за po_split стъкло (Теолино dev19, 08.12,
    S26-003564-2 → P00160).

    Стъклото: 10 бройки по 0,861 m² = 8,61 m². ``final_quantity`` (COUNT
    DISTINCT от LogiKal) е 2 — по-малко от бройките, както при лот 928. Pick
    ходът няма logikal позиция, затова делението пада на
    product_uom_qty × final_quantity = 1,72 и до 19.0.1.3.3 остатъкът 6,89
    излизаше като ред БЕЗ лот, а редът с лот се заменяше с общата площ на лота.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uom_m2 = cls.env.ref("uom.product_uom_square_meter")
        cls.warehouse = cls.env["stock.warehouse"].create({
            "name": "PO Split WH", "code": "POSW",
        })
        cls.stock = cls.warehouse.lot_stock_id
        cls.preprod = cls.env["stock.location"].create({
            "name": "POSW Pre-Production",
            "usage": "internal",
            "location_id": cls.warehouse.view_location_id.id,
        })
        cls.vendor = cls.env["res.partner"].create({"name": "POSW Glass Vendor"})
        cls.glass = cls.env["product.product"].create({
            "name": "POSW 3x-AR-TPS 44mm",
            "is_storable": True,
            "tracking": "lot",
            "uom_id": cls.uom_m2.id,
            "route_ids": [Command.set(
                cls.env.ref("purchase_stock.route_warehouse0_buy").ids)],
            "seller_ids": [Command.create({"partner_id": cls.vendor.id, "price": 50.0})],
        })

    def _glass_lot(self, name, pieces_counted):
        Lot = self.env["stock.lot"]
        if "final_quantity" not in Lot._fields:
            self.skipTest("final_quantity (mrp_bom_for_lot) не е инсталирано")
        return Lot.create({
            "name": name,
            "product_id": self.glass.id,
            "po_split": True,
            "width": 1230.0,
            "height": 700.0,
            "product_uom_qty": 0.861,
            "final_quantity": pieces_counted,
        })

    def _lines(self):
        return self.env["purchase.order.line"].search([("product_id", "=", self.glass.id)])

    def _procurement(self, qty, lot):
        return self.env["stock.rule"].Procurement(
            self.glass, qty, self.uom_m2, self.stock, "POSW", "POSW-TEST",
            self.env.company,
            {"forced_lot_ids": lot, "warehouse_id": self.warehouse,
             "company_id": self.env.company},
        )

    def test_pick_without_position_buys_one_line_with_the_lot(self):
        """MTO ход 8,61 m² с лот → един ред 8,61 с лота, ред без лот няма."""
        lot = self._glass_lot("POSW-928", 2.0)
        move = self.env["stock.move"].create({
            "product_id": self.glass.id,
            "product_uom_qty": 8.61,
            "product_uom": self.uom_m2.id,
            "location_id": self.stock.id,
            "location_dest_id": self.preprod.id,
            "procure_method": "make_to_order",
            "picking_type_id": self.warehouse.int_type_id.id,
            "warehouse_id": self.warehouse.id,
            "forced_lot_ids": [Command.set(lot.ids)],
        })
        move._action_confirm()
        lines = self._lines()
        self.assertFalse(lines.filtered(lambda l: not l.forced_lot_ids), "ред без лот")
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines.forced_lot_ids, lot)
        self.assertAlmostEqual(lines.product_qty, 8.61)
        self.assertAlmostEqual(lines.lot_pcs_qty, 10.0)

    def test_new_line_takes_the_procured_shortfall(self):
        """Нов ред = набавеното (недостигът), не общата площ на лота."""
        lot = self._glass_lot("POSW-929", 10.0)
        self.env["stock.rule"].run([self._procurement(3.0, lot)])
        self.assertAlmostEqual(self._lines().product_qty, 3.0)

    def _usage(self, lot, pieces):
        """usage запис (project_management_logikal) — авторитетната нужда."""
        if "logikal.lot.position.usage" not in self.env:
            self.skipTest("project_management_logikal не е инсталиран")
        project = self.env["logikal.project"].create({
            "name": f"POSW project {lot.name}",
            "client_id": self.vendor.id,
        })
        position = self.env["logikal.position"].create({
            "name": f"POSW position {lot.name}",
            "position_number": "1",
            "project_id": project.id,
        })
        return self.env["logikal.lot.position.usage"].create({
            "lot_id": lot.id, "position_id": position.id, "pieces": pieces,
        })

    def test_merge_is_capped_by_the_lot_total_from_usage(self):
        """Второ набавяне за същия лот се натрупва, но не над площта на лота,
        когато площта идва от usage записите (10 бр. × 0,861 = 8,61)."""
        lot = self._glass_lot("POSW-930", 10.0)
        self._usage(lot, 10)
        Rule = self.env["stock.rule"]
        Rule.run([self._procurement(6.0, lot)])
        self.assertAlmostEqual(self._lines().product_qty, 6.0)
        Rule.run([self._procurement(6.0, lot)])
        lines = self._lines()
        self.assertEqual(len(lines), 1)
        self.assertAlmostEqual(lines.product_qty, 8.61)

    def test_merge_without_usage_is_not_capped_by_final_quantity(self):
        """Ревю 08.12, т. 4: без usage площта пада на final_quantity (лот 928:
        2 срещу 10 бройки = 1,72 m²). Като таван тя изрязваше законна втора
        нужда — сега натрупването е като в ядрото."""
        lot = self._glass_lot("POSW-931", 2.0)
        if "logikal.lot.position.usage" in self.env:
            self.assertFalse(self.env["logikal.lot.position.usage"].search(
                [("lot_id", "=", lot.id)]))
        Rule = self.env["stock.rule"]
        Rule.run([self._procurement(4.0, lot)])
        Rule.run([self._procurement(3.0, lot)])
        lines = self._lines()
        self.assertEqual(len(lines), 1)
        self.assertAlmostEqual(lines.product_qty, 7.0)
