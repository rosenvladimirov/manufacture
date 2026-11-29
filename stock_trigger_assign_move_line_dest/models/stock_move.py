# Copyright 2026 Rosen Vladimirov
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models
from odoo.fields import Domain


class StockMove(models.Model):
    _inherit = "stock.move"

    def _trigger_assign(self):
        """Автоматична резервация след done — и там, където редът е КАЦНАЛ.

        Ядрото на 19 (stock/models/stock_move.py:2631, _trigger_assign) търси
        чакащите движения с `location_id parent_of move.location_dest_id` —
        местоназначението на ДВИЖЕНИЕТО и родителите му (в 18 беше точно
        равенство). Putaway обаче слага реда на лист под него
        (WH/Stock → WH/Stock/Рафт, миграцията от 11.09) и чакащите движения,
        които теглят от листа, пак не се виждат: остават confirmed до ръчно
        action_assign или шедулера (задача 90, STOR/00254 → MO/01899–01905).

        Тук домейнът за всяко движение е `parent_of` върху местоназначението
        му ПЛЮС местоназначенията на редовете му — надмножество на ядрото.
        НЕ child_of: той би резервирал и движения от буфери под склада
        (Pre-Production, Remnant/Offcut), до които заприхождаването изобщо не
        е стигнало.

        Методът е копие на ядрото на 19 с тази една разлика — редът на
        резервиране (приоритет, дата, собствените референции първо) е запазен,
        затова не се вика super() с втори проход. В 19 групата
        (procurement.group / group_id) е заменена от reference_ids.
        """
        if not self or self.env["ir.config_parameter"].sudo().get_param(
            "stock.picking_no_auto_reserve"
        ):
            return

        product_domains = Domain.OR(
            Domain("product_id", "=", move.product_id.id)
            & Domain(
                "location_id",
                "parent_of",
                (move.location_dest_id | move.move_line_ids.location_dest_id).ids,
            )
            for move in self
        )
        static_domain = Domain(
            [
                ("state", "in", ["confirmed", "partially_available"]),
                ("procure_method", "=", "make_to_stock"),
                "|",
                ("reservation_date", "<=", fields.Date.today()),
                ("picking_type_id.reservation_method", "=", "at_confirm"),
            ]
        )
        moves_to_reserve = self.env["stock.move"].search(
            static_domain & product_domains,
            order="priority desc, date asc, id asc",
        )
        own_reference_ids = set(self.reference_ids.ids)
        moves_to_reserve = moves_to_reserve.sorted(
            key=lambda m: any(r in own_reference_ids for r in m.reference_ids.ids),
            reverse=True,
        )
        moves_to_reserve._action_assign()
