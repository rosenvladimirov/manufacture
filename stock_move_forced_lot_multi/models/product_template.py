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

from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = "product.template"

    # Любо 08.12: „хубаво да заложим някъде стандартен лот и винаги да предлага да попълва
    # него, така ще спестим и двете правила“ — прътът се поръчва винаги в една дължина
    # (армировката „6000“): лотът се слага сам в покупката, без подправило по лот.
    standard_forced_lot_id = fields.Many2one(
        comodel_name="stock.lot",
        string="Standard Lot",
        domain="[('product_id.product_tmpl_id', '=', id)]",
        help="The lot a purchase line of this product gets when nobody chose one: "
        "a line added by hand, or a replenishment that carries no lot. "
        "For bars: the bar length they are bought in.",
    )
