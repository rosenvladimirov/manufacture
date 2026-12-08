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
