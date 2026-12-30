"""Любо 08.12: стандартният лот на продукта се слага сам в реда на покупката."""
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestStandardLot(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({"name": "Bar Vendor"})
        cls.bar = cls.env["product.product"].create({
            "name": "Bar SL", "is_storable": True, "tracking": "lot"})
        cls.lot = cls.env["stock.lot"].create({"product_id": cls.bar.id, "name": "6000"})
        cls.other = cls.env["stock.lot"].create({"product_id": cls.bar.id, "name": "6500"})
        cls.bar.standard_forced_lot_id = cls.lot

    def _po_line(self, **extra):
        po = self.env["purchase.order"].create({"partner_id": self.partner.id})
        return self.env["purchase.order.line"].create(dict(
            {"order_id": po.id, "product_id": self.bar.id, "product_qty": 1.0, "price_unit": 1.0}, **extra))

    def test_line_without_lot_gets_the_standard_lot(self):
        self.assertEqual(self._po_line().forced_lot_ids, self.lot)

    def test_chosen_lot_is_kept(self):
        line = self._po_line(forced_lot_ids=[(6, 0, self.other.ids)])
        self.assertEqual(line.forced_lot_ids, self.other)

    def test_line_added_by_hand_in_the_form(self):
        with Form(self.env["purchase.order"]) as form:
            form.partner_id = self.partner
            with form.order_line.new() as line:
                line.product_id = self.bar
        self.assertEqual(form.record.order_line.forced_lot_ids, self.lot)

    def test_product_without_standard_lot_stays_empty(self):
        self.bar.standard_forced_lot_id = False
        self.assertFalse(self._po_line().forced_lot_ids)

    def test_template_mirrors_its_single_variant(self):
        template = self.bar.product_tmpl_id
        self.assertEqual(template.standard_forced_lot_id, self.lot)
        template.standard_forced_lot_id = self.other
        self.assertEqual(self.bar.standard_forced_lot_id, self.other)

    def test_fill_action_takes_the_only_child_rule_lot(self):
        self.bar.standard_forced_lot_id = False
        parent = self.env["stock.warehouse.orderpoint"].create({"product_id": self.bar.id})
        self.env["stock.warehouse.orderpoint"].create({
            "product_id": self.bar.id, "parent_id": parent.id, "lot_id": self.other.id})
        self.bar.action_fill_standard_forced_lots()
        self.assertEqual(self.bar.standard_forced_lot_id, self.other)

    def test_fill_action_keeps_a_chosen_lot(self):
        self.bar.action_fill_standard_forced_lots()
        self.assertEqual(self.bar.standard_forced_lot_id, self.lot)

    # --- Любо 18.12 (P00561): смяна на продукта не оставя чужд лот ---

    def _second_bar(self, standard=True):
        bar2 = self.env["product.product"].create({
            "name": "Bar SL 2", "is_storable": True, "tracking": "lot"})
        lot2 = self.env["stock.lot"].create({"product_id": bar2.id, "name": "5000"})
        if standard:
            bar2.standard_forced_lot_id = lot2
        return bar2, lot2

    def test_product_change_in_the_form_replaces_a_foreign_lot(self):
        bar2, lot2 = self._second_bar()
        with Form(self.env["purchase.order"]) as form:
            form.partner_id = self.partner
            with form.order_line.new() as line:
                line.product_id = self.bar
            with form.order_line.edit(0) as line:
                line.product_id = bar2
        self.assertEqual(form.record.order_line.forced_lot_ids, lot2)

    def test_product_change_by_write_replaces_a_foreign_lot(self):
        bar2, lot2 = self._second_bar()
        line = self._po_line()
        self.assertEqual(line.forced_lot_ids, self.lot)
        line.product_id = bar2
        self.assertEqual(line.forced_lot_ids, lot2)

    def test_product_change_without_standard_lot_drops_the_foreign_lot(self):
        bar2, _lot2 = self._second_bar(standard=False)
        line = self._po_line()
        line.product_id = bar2
        self.assertFalse(line.forced_lot_ids)

    def test_own_lot_survives_a_write_of_the_same_product(self):
        line = self._po_line(forced_lot_ids=[(6, 0, self.other.ids)])
        line.write({"product_id": self.bar.id, "product_qty": 2.0})
        self.assertEqual(line.forced_lot_ids, self.other)

    def test_write_with_explicit_lots_is_respected(self):
        bar2, lot2 = self._second_bar()
        line = self._po_line()
        line.write({"product_id": bar2.id, "forced_lot_ids": [(6, 0, self.lot.ids)]})
        self.assertEqual(line.forced_lot_ids, self.lot, "изричният избор не се пипа")
