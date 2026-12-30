# -*- coding: utf-8 -*-
"""Любо 07.12 (dev19): диаграмата (Gantt) на МО-тата гърмеше с KeyError:
'preparation' в mrp_workorder._compute_state_color. Подготовката е оранжева
(2), останалите състояния — по стандарта на mrp_workorder. Без mrp_workorder
полето state_color го няма и тестът се прескача."""
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.mrp_production_staged_preparation.models.mrp_production_state_color import (
    PREPARATION_STATE_COLOR,
)


@tagged("post_install", "-at_install")
class TestPreparationStateColor(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        komponent = cls.env["product.product"].create({"name": "TSC component", "is_storable": True})
        cls.gotov = cls.env["product.product"].create({"name": "TSC finished", "is_storable": True})
        wc = cls.env["mrp.workcenter"].create({
            "name": "TSC center",
            "resource_calendar_id": cls.env.ref("resource.resource_calendar_std").id})
        cls.bom = cls.env["mrp.bom"].create({
            "product_tmpl_id": cls.gotov.product_tmpl_id.id, "product_qty": 1.0,
            "bom_line_ids": [(0, 0, {"product_id": komponent.id, "product_qty": 1.0})],
            "operation_ids": [(0, 0, {"name": "TSC op", "workcenter_id": wc.id,
                                      "time_cycle_manual": 30.0})]})

    def setUp(self):
        super().setUp()
        if "state_color" not in self.env["mrp.production"]._fields:
            self.skipTest("mrp_workorder is not installed: no state_color field")

    def _mo(self):
        mo = self.env["mrp.production"].create(
            {"product_id": self.gotov.id, "product_qty": 1.0, "bom_id": self.bom.id})
        mo.picking_type_id.staged_preparation_enabled = True
        mo.action_confirm()
        return mo

    def test_preparation_is_orange_in_the_gantt(self):
        mo = self._mo()
        mo.button_plan()
        self.assertEqual(mo.state, "preparation")
        self.assertEqual(mo.state_color, PREPARATION_STATE_COLOR)
        # пътят на диаграмата: web_read на полето за цвят
        self.assertEqual(mo.web_read({"state_color": {}})[0]["state_color"],
                         PREPARATION_STATE_COLOR)

    def test_mixed_batch_keeps_standard_colors(self):
        """В един пакет МО в подготовка и потвърдена — потвърдената остава
        по речника на mrp_workorder (confirmed → 4), подготовката е 2."""
        in_prep = self._mo()
        in_prep.button_plan()
        confirmed = self._mo()
        self.assertEqual(confirmed.state, "confirmed")
        both = in_prep | confirmed
        both.invalidate_recordset(["state_color"])
        colors = {r["id"]: r["state_color"] for r in both.read(["state_color"])}
        self.assertEqual(colors[in_prep.id], PREPARATION_STATE_COLOR)
        self.assertEqual(colors[confirmed.id], 4)
