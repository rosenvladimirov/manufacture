# Copyright 2025 Your Company
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models
from odoo.tools.float_utils import float_round


class StockRule(models.Model):
    _inherit = "stock.rule"

    @staticmethod
    def _po_split_total_area(lots, require_usage=False):
        """Връща общата нужда (m²) за po_split лотове = искано == вложено.

        Количеството за всеки лот = product_uom_qty × Σ(usage.pieces по всички
        позиции на лота). usage.pieces е авторитетната per-position нужда
        (raw_pieces × real_quantity), същата база, която MO-тата влагат — така
        PO ред-ът (искано) съвпада със сумата на вложеното в производството.

        final_quantity (COUNT DISTINCT GlassID от LogiKal) е ненадеждна за
        реалната нужда (не включва real_quantity, дедуплицира размери), затова
        се ползва само като fallback за лотове БЕЗ usage записи (legacy/import
        без position link).

        Връща None ако нито един лот няма po_split, или ако сумата е <= 0 —
        caller fallback-ва към стандартното поведение на purchase_stock.

        ``require_usage`` — None и когато някой po_split лот няма usage
        записи: final_quantity брои по-малко (лот 928: 2 срещу 10 бройки) и
        като таван би изрязал законна нужда (ревю 08.12, т. 4).
        """
        # po_split идва от stock_move_forced_lot_multi (19.0.4.3.1 вече го
        # носи — models/stock_lot.py); проверката остава като защита при
        # по-стара версия на брата: тогава поведението е стандартното
        if not lots or "po_split" not in lots._fields:
            return None
        po_split_lots = lots.filtered("po_split")
        if not po_split_lots:
            return None
        env = po_split_lots.env
        Usage = env.get("logikal.lot.position.usage")
        total = 0.0
        for lot in po_split_lots:
            uom_qty = getattr(lot, "product_uom_qty", 0.0) or 0.0
            # Реална обща нужда от лота = Σ usage.pieces по всички позиции
            pieces = 0.0
            if Usage is not None:
                usages = Usage.sudo().search([("lot_id", "=", lot.id)])
                pieces = sum(usages.mapped("pieces"))
            # Fallback само ако няма usage записи за този лот
            if not pieces:
                if require_usage:
                    return None
                pieces = getattr(lot, "final_quantity", 0.0) or 0.0
            total += uom_qty * pieces
        if total <= 0:
            return None
        # Закръгляме до UoM precision на продукта (m² → 0.01), за да не носи
        # PO ред-ът натрупана float грешка. В 19 uom.rounding е compute от
        # общата точност „Product Unit“ (uom/models/uom_uom.py:39, :62)
        product = po_split_lots[:1].product_id
        rounding = product.uom_id.rounding if product and product.uom_id else 0.01
        return float_round(total, precision_rounding=rounding)

    def _update_purchase_order_line(
        self, product_id, product_qty, product_uom, company_id, values, line
    ):
        """Сливане в съществуващ ред за po_split лотове: натрупване с ТАВАН.

        До 19.0.1.3.3 количеството на реда се ЗАМЕНЯШЕ с общата площ на лота
        (Σ product_uom_qty × usage.pieces) — каквото и да е търсенето. Така
        покупката винаги взимаше целия лот, дори когато част от него е на
        склад или на отворена покупка (бъг 3, Теолино dev19, 08.12,
        S26-003564-2 → P00160).

        Сега: ядрото натрупва (ред + набавяне), а общата площ на лота е само
        таван — повторно набавяне за същия лот (напр. ново потвърждаване на
        МО) не надува реда над лота. Ред, който вече е над тавана, не се
        намалява. Таванът важи само когато площта идва от usage записите на
        ВСИЧКИ лотове; по final_quantity (брои по-малко) таван няма — чисто
        натрупване като в ядрото (ревю 08.12, т. 4).
        """
        res = super()._update_purchase_order_line(
            product_id, product_qty, product_uom, company_id, values, line,
        )
        all_lots = line.forced_lot_ids
        incoming = values.get("forced_lot_ids")
        if incoming:
            if hasattr(incoming, "_name"):
                all_lots = all_lots | incoming
            else:
                all_lots = all_lots | self.env["stock.lot"].browse(list(incoming))
        total_area = self._po_split_total_area(all_lots, require_usage=True)
        if total_area is not None and "product_qty" in res:
            res["product_qty"] = max(
                line.product_qty, min(res["product_qty"], total_area)
            )
        return res
