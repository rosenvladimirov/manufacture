# Copyright 2025 Your Company
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class StockLot(models.Model):
    _inherit = "stock.lot"

    width = fields.Float(string="Width")
    height = fields.Float(string="Height")
    thickness = fields.Float(string="Thickness")
    product_uom_qty = fields.Float(string="Product UoM Qty")

    def _pcs_length_mm(self):
        """Дължината на едно парче за бройките в метри: ширината на лота, а при прът
        без нея — дължината на пръта (``bar_length_mm`` от разкроя, ако модулът е тук).

        Любо 08.12: лот „6000“ на армировката (P00288) — „Бройки (изч.)“ стоеше 0, защото
        прътите нямат ширина, а само дължина на пръта."""
        self.ensure_one()
        if self.width:
            return self.width
        return self["bar_length_mm"] if "bar_length_mm" in self._fields else 0.0
