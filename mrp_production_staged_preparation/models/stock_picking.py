# Copyright 2026 Rosen Vladimirov, Terraros Commerce Ltd.
# License OPL-1 (Odoo Proprietary License v1.0)
# https://www.odoo.com/documentation/user/legal/licenses/licenses.html

from odoo import models


class StockPicking(models.Model):
    _inherit = "stock.picking"

    def _compute_production_ids(self):
        """ПфП трансферът изрежда всички поръчки, които пълни.

        Ядрото на 19 ги чете по `production_group_id` на редовете; след
        сливането на ПфП (#724) един ред носи групата на една поръчка.
        Останалите се намират по следата `staged_consumption_ids` (и по стария
        остатък — `staged_offcut_production_id`). Без поетапна подготовка
        следа няма ⇒ поведението е на ядрото.
        """
        super()._compute_production_ids()
        for picking in self:
            moves = picking.move_ids
            extra = (moves.staged_consumption_ids.raw_material_production_id
                     | moves.staged_offcut_production_id)
            extra -= picking.production_ids
            if extra:
                picking.production_ids |= extra
