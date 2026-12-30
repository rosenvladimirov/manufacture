# Copyright 2025-2026 Rosen Vladimirov
#
# This file is available under a DUAL LICENSE:
#   1. GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later)
#      https://www.gnu.org/licenses/agpl-3.0.html
#   2. A commercial license from Rosen Vladimirov, for use without the obligations
#      of the AGPL. See LICENSE-COMMERCIAL.md. Contact: vladimirov.rosen@gmail.com
#
# Unless you hold a valid commercial license, your use of this file is governed
# by the AGPL-3.0-or-later.

from odoo import api, fields, models

# Любо 08.12: „хубаво да заложим някъде стандартен лот и винаги да предлага да попълва
# него, така ще спестим и двете правила“ — прътът се поръчва винаги в една дължина
# (армировката „6000“, профилите „6500“): лотът се слага сам в покупката, без подправило.
# Лотът е на ВАРИАНТА (stock.lot.product_id) — профилите имат вариант по цвят и всеки
# свой лот „6500“; в шаблона полето е огледало при един вариант (като default_code).
HELP = (
    "The lot a purchase line of this product gets when nobody chose one: a line "
    "added by hand, or a replenishment that carries no lot. For bars: the bar "
    "length they are bought in."
)


class ProductProduct(models.Model):
    _inherit = "product.product"

    standard_forced_lot_id = fields.Many2one(
        comodel_name="stock.lot",
        string="Standard Lot",
        domain="[('product_id', '=', id)]",
        help=HELP,
    )

    def action_fill_standard_forced_lots(self):
        """„Попълни стандартните лотове“ — пуска се изрично, не при ъпгрейд (Клаудчо, #11105).

        Модулът е общ: при ъпгрейд не пипа данни никъде. Попълва само където изборът е
        ясен и полето е празно: 1) правилото за попълване има ЕДНО подправило по лот →
        неговият лот; 2) иначе точно един лот с дължина на прът (`bar_length_mm`).
        Без избрани продукти — всички.
        """
        env = self.env(context=dict(self.env.context, active_test=False))
        products = self.with_env(env) or env["product.product"].search([("tracking", "=", "lot")])
        chosen = {}
        children = env["stock.warehouse.orderpoint"].search([
            ("parent_id", "!=", False), ("lot_id", "!=", False),
            ("product_id", "in", products.ids)])
        for parent in children.parent_id:
            if len(parent.child_ids) == 1:
                chosen.setdefault(parent.product_id, set()).add(parent.child_ids.lot_id.id)
        Lot = env["stock.lot"]
        if "bar_length_mm" in Lot._fields:
            by_product = {}
            for lot in Lot.search([("bar_length_mm", ">", 0), ("product_id", "in", products.ids)]):
                by_product.setdefault(lot.product_id, set()).add(lot.id)
            for product, lots in by_product.items():
                chosen.setdefault(product, lots)
        filled = 0
        for product, lots in chosen.items():
            if product.tracking == "lot" and not product.standard_forced_lot_id and len(lots) == 1:
                product.standard_forced_lot_id = Lot.browse(lots)
                filled += 1
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "message": self.env._("Standard lot filled on %s product(s).", filled),
                "type": "success",
                "sticky": False,
            },
        }


class ProductTemplate(models.Model):
    _inherit = "product.template"

    standard_forced_lot_id = fields.Many2one(
        comodel_name="stock.lot",
        string="Standard Lot",
        compute="_compute_standard_forced_lot_id",
        inverse="_inverse_standard_forced_lot_id",
        domain="[('product_id.product_tmpl_id', '=', id)]",
        help=HELP,
    )

    @api.depends("product_variant_ids.standard_forced_lot_id")
    def _compute_standard_forced_lot_id(self):
        for template in self:
            variants = template.product_variant_ids
            template.standard_forced_lot_id = (
                variants.standard_forced_lot_id if len(variants) == 1 else False)

    def _inverse_standard_forced_lot_id(self):
        for template in self:
            if len(template.product_variant_ids) == 1:
                template.product_variant_ids.standard_forced_lot_id = template.standard_forced_lot_id
