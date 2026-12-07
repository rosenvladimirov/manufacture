# Copyright 2026 Rosen Vladimirov, Terraros Commerce Ltd.
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, fields, models


class StockMove(models.Model):
    _inherit = "stock.move"

    # Бройките на хода по размера на лотовете (стъкла в м², профили в м) — в таба
    # „Операции“ на приемането, където иначе се вижда само м² (Теолино, TG 174900).
    lot_pcs_qty = fields.Float(
        string="Pieces (calc.)",
        digits=(16, 2),
        compute="_compute_lot_pcs_qty",
        help="Pieces by the size of the lots: square metres over the area of one piece, "
        "metres over the length of one bar. Rounded to a whole piece when the difference "
        "is within the rounding of the unit; a bigger fraction is shown as it is.",
    )

    @api.depends(
        "product_uom_qty",
        "product_uom",
        "move_line_ids.quantity",
        "move_line_ids.lot_id.width",
        "move_line_ids.lot_id.height",
        "forced_lot_ids.width",
        "forced_lot_ids.height",
    )
    def _compute_lot_pcs_qty(self):
        # 19: няма uom.category — семейството на мярката се познава по общата
        # референция; помощниците са на реда на покупката (същият модул)
        Line = self.env["purchase.order.line"]
        square = Line._get_square_meter_uom()
        meter = Line._get_meter_uom()
        for move in self:
            total = 0.0
            # редовете с лот: всеки по своя размер; без редове — лотовете на хода, ако са с един размер
            parts = [(line.quantity, line.product_uom_id, line.lot_id) for line in move.move_line_ids if line.lot_id]
            if not parts:
                lots = move.forced_lot_ids.filtered(lambda lot: lot.width)
                sizes = {(lot.width, lot.height) for lot in lots}
                if len(sizes) == 1:
                    # в 19 stock.move пази единицата в product_uom, а move.line — в product_uom_id
                    parts = [(move.product_uom_qty, move.product_uom, lots[:1])]
            for qty, uom, lot in parts:
                if not uom or not lot.width:
                    continue
                if Line._uom_is_related(uom, square) and lot.height:
                    base, size = square, lot.width * lot.height / 1e6
                elif Line._uom_is_related(uom, meter):
                    base, size = meter, lot.width / 1000
                else:
                    continue
                pcs = uom._compute_quantity(qty or 0.0, base, round=False) / size
                # Влади, 07.12: 0,30 m² (закръглено от 0,2968) ÷ 0,2968 = 1,01 бр. —
                # отклонение в рамките на точността на мярката е цяла бройка;
                # по-голямо остава дробно (сигнал за грешно количество)
                tolerance = uom._compute_quantity(uom.rounding / 2, base, round=False) / size
                whole = round(pcs)
                if abs(pcs - whole) <= tolerance + 1e-9:
                    pcs = whole
                total += pcs
            move.lot_pcs_qty = total
