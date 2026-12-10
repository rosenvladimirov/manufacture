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

import logging

from odoo import Command, api, fields, models
from odoo.tools.float_utils import float_compare, float_round

_logger = logging.getLogger(__name__)


class StockMove(models.Model):
    _inherit = "stock.move"

    forced_lot_extra_data = fields.Json(
        string="Extra Data",
        help="Arbitrary JSON data attached to this move for propagation purposes.",
    )

    forced_lot_ids = fields.Many2many(
        comodel_name="stock.lot",
        relation="stock_move_forced_lot_rel",
        column1="move_id",
        column2="lot_id",
        string="Forced Lots",
        help="Lots that must be used for this move. "
        "When set, the move will only accept these specific lots.",
        copy=True,
    )

    forced_lot_reserve_only = fields.Boolean(
        string="Reserve Forced Lots Only",
        copy=True,
        help="Set when the move takes its forced lot from stock or from an open "
        "purchase instead of buying it again. The reservation then takes only "
        "the forced lots of the move.",
    )

    def _prepare_procurement_values(self):
        """Подава forced_lot_ids към набавянето (за PO/MO надолу по веригата)."""
        values = super()._prepare_procurement_values()
        if self.forced_lot_ids:
            values["forced_lot_ids"] = self.forced_lot_ids
        return values

    @api.model
    def _prepare_merge_moves_distinct_fields(self):
        """Движения с различни forced_lot_ids не се сливат."""
        distinct_fields = super()._prepare_merge_moves_distinct_fields()
        distinct_fields.append("forced_lot_ids")
        return distinct_fields

    def _action_assign(self, force_qty=False):
        """Auto-fill на move_line.lot_id от forced_lot_ids след резервация.

        Върви СЛЕД super()._action_assign(), така че лот избран от quant
        резервацията печели. Пълни само празни линии (виж helper-а).
        """
        res = super()._action_assign(force_qty=force_qty)
        self._forced_lot_fill_empty_lines()
        return res

    def _action_done(self, cancel_backorder=False):
        """Forced_lot fill и по immediate-transfer пътя (lot-gap фикс).

        При mark_done БЕЗ предварителен _action_assign (напр. МО raw
        consumption в интегрирания Prepare/Optimize поток) move_line-ите
        се раждат тук без lot_id → core-ът вдига „You need to supply a
        Lot/Serial Number" (stock_move_line._action_done). Пълним от
        forced_lot_ids ПРЕДИ super(), със същата семантика като fill-а
        в _action_assign.
        """
        self._forced_lot_fill_empty_lines()
        return super()._action_done(cancel_backorder=cancel_backorder)

    def _forced_lot_fill_empty_lines(self):
        """Пълни lot_id на празните move_lines от forced_lot_ids.

        Пише САМО по линии без lot_id и без lot_name — никога не
        презаписва избор на резервацията или ръчно въведена стойност.

        Един forced лот → попълва lot_id на всички празни линии.
        Няколко forced лота → действа само при ТОЧНО една празна линия;
        разцепва я pro-rata на по една линия per лот. Други форми
        (няколко празни линии + няколко лота) се оставят на потребителя.

        Прескача лотове, които вече имат непразна move_line на move-а —
        предпазва от дублирани zero-qty линии, когато друг поток (напр.
        LogiKal importer-ът) е pre-seed-нал линиите.
        """
        MoveLine = self.env["stock.move.line"]
        for move in self:
            if not move.forced_lot_ids:
                continue
            if move.product_id.tracking == "none":
                continue
            forced_lots = move.forced_lot_ids
            empty_lines = move.move_line_ids.filtered(
                lambda ml: not ml.lot_id and not ml.lot_name
            )
            if not empty_lines:
                continue

            already_seeded_lot_ids = set(
                move.move_line_ids.filtered("lot_id").mapped("lot_id").ids
            )

            if len(forced_lots) == 1:
                if forced_lots.id in already_seeded_lot_ids:
                    continue
                empty_lines.write({"lot_id": forced_lots[0].id})
                continue

            if len(empty_lines) != 1:
                continue
            first = empty_lines[0]
            total_qty = first.quantity or move.product_uom_qty
            if total_qty <= 0:
                continue

            lots_to_seed = forced_lots.filtered(
                lambda l: l.id not in already_seeded_lot_ids
            )
            if not lots_to_seed:
                continue
            qty_per_lot = total_qty / len(lots_to_seed)
            first.write({
                "lot_id": lots_to_seed[0].id,
                "quantity": qty_per_lot,
            })
            for lot in lots_to_seed[1:]:
                # В 19 stock.move пази единицата в product_uom (не е
                # преименувано), а move.line — в product_uom_id.
                MoveLine.create({
                    "move_id": move.id,
                    "product_id": move.product_id.id,
                    "product_uom_id": move.product_uom.id,
                    "location_id": move.location_id.id,
                    "location_dest_id": move.location_dest_id.id,
                    "picking_id": move.picking_id.id,
                    "lot_id": lot.id,
                    "quantity": qty_per_lot,
                    "company_id": move.company_id.id,
                })

    # ------------------------------------------------------------ наличност по лот
    #
    # Бъг (3), Теолино dev19, 08.12 (S26-003564-2 → P00160): MTO ход с форсиран
    # лот винаги набавя цялото си количество (stock/models/stock_move.py,
    # _action_confirm) — ядрото гледа наличност само при mts_else_mto и то по
    # продукт, не по лот. Така лот, който вече е на склад свободен или е на
    # отворена покупка, се купува втори път.
    #
    # Тук, ПРЕДИ ядрото: за всеки чернови MTO ход с ЕДИН форсиран лот
    # смятаме свободното по този лот (свободни кванти + свободно входящо −
    # нерезервираното търсене на другите ходове за същия лот от същото място)
    # и покриваме от него. Покритото става make_to_stock (резервира само
    # лота си), набавя се само недостигът.
    #
    # Ревю 08.12:
    # - входящото се брои само ако покупката СТИГА до мястото на хода
    #   (иначе ход от Pre-Production или от рафт без push чака вечно);
    # - частта, покрита от покупка, се закача към реда (move_dest_ids) —
    #   като сливането на ядрото: отказ/изтриване на покупката я връща по
    #   правилата на purchase_stock, търсенето се вижда на реда, а при
    #   потвърждаване ядрото я свързва с приемането;
    # - покритото от склада и покритото от всеки ред са ОТДЕЛНИ ходове.
    #
    # 19.0.4.9.0 (Любо, #11228, т. 3): и ход с НЯКОЛКО лота. Стъклото на
    # позиция идва с до 6 лота на ред (ход 256513, M001863: 6 лота, 45,23 m²),
    # а проверката искаше точно един — лот на склад или на отворена покупка
    # се купуваше наново. Делът на всеки лот е този, по който би се разделило
    # набавянето (_forced_lot_allocation); покритото и недостигът на всеки
    # пипнат лот стават отделни ходове с този лот, непипнатите остават заедно.

    def _action_confirm(self, merge=True, merge_into=False, create_proc=True):
        extra = self.env["stock.move"]
        if create_proc and not self.env.context.get("forced_lot_skip_supply_check"):
            extra = self._forced_lot_cover_from_supply()
        return super(StockMove, self | extra)._action_confirm(
            merge=merge, merge_into=merge_into, create_proc=create_proc
        )

    def _forced_lot_supply_candidates(self):
        """Ходовете, за които се гледа наличността по лот преди набавянето.

        Ход с няколко лота (стъклото на позиция — до 6 лота на ред, напр.
        ход 256513) също влиза; делът на всеки лот се смята в
        ``_forced_lot_allocation``. Не се ли разпредели надеждно, ходът се
        прескача там — поведението остава старото.
        """
        return self.filtered(
            lambda m: m.state == "draft"
            and m.procure_method == "make_to_order"
            and not m.move_orig_ids
            and m.forced_lot_ids
            and m.product_id.is_storable
            and m.product_id.tracking != "none"
            and m.location_id.usage == "internal"
            and not m.location_id.should_bypass_reservation()
            and m.product_uom.compare(m.product_uom_qty, 0.0) > 0
        )

    # допустимото разминаване между сбора по лотове и търсенето на хода
    _FORCED_LOT_ALLOCATION_TOLERANCE = 0.01

    def _forced_lot_allocation(self):
        """Делът на всеки форсиран лот от търсенето на хода (мярка на продукта).

        Връща [(лот, количество), ...] със сбор ТОЧНО ``product_qty`` или
        False, ако делът не може да се изведе надеждно.

        Един лот → цялото търсене. Няколко → същото извеждане като
        разделянето на набавянето (``stock.rule._get_split_qty_for_lot`` с
        набавянето, което ходът би пуснал: позицията на МО-то × парчетата,
        после размерите, после поравно), мащабирано до търсенето. Така
        делът, който се покрива от склада, е делът, който иначе би се
        купил за този лот.

        False (ходът минава по стария път, без проверка), когато:
        - някой лот не се отделя (без po_split / force_split) или делът му
          е 0 — ядрото ще го набави заедно с родителя;
        - сборът на изведеното се разминава с търсенето с повече от 1 % —
          изведеното не е нуждата на това МО (напр. общото на лота без
          позиция), и разпределение по него би покрило чужда нужда.
        """
        self.ensure_one()
        lots = self.forced_lot_ids
        demand = self.product_qty
        if len(lots) == 1:
            return [(lots, demand)]
        separate = lots.filtered(lambda l: l.force_split or l.po_split)
        if separate != lots:
            return False
        Rule = self.env["stock.rule"]
        procurement = Rule.Procurement(
            self.product_id, demand, self.product_id.uom_id, self.location_id,
            self.reference or "", self.origin or "", self.company_id,
            self._prepare_procurement_values(),
        )
        po_split_count = len(lots.filtered(
            lambda l: l.po_split and not (l.force_split and l.split_buffer_qty)
        ))
        lot_qtys = []
        for lot in lots:
            qty = Rule._get_split_qty_for_lot(lot, procurement, po_split_count)
            if qty <= 0:
                return False
            lot_qtys.append((lot, qty))
        rounding = self.product_id.uom_id.rounding
        derived = sum(qty for _lot, qty in lot_qtys)
        if abs(derived - demand) > max(
                demand * self._FORCED_LOT_ALLOCATION_TOLERANCE, rounding):
            _logger.info(
                "Forced lots of move %s: the lot quantities (%s) do not match the "
                "demand %s — supply check skipped, procured as before",
                self.id, derived, demand,
            )
            return False
        scaled = Rule._forced_lot_scale_to_demand(lot_qtys, demand, rounding)
        if len(scaled) != len(lot_qtys):
            return False
        return scaled

    def _forced_lot_cover_parts(self, lot, need, consumed_stock, consumed_line):
        """Колко от ``need`` за ``lot`` се покрива от свободния склад и от
        излишъка по отворените покупки (по ред).

        Връща ([(количество, ред на покупка или False), ...], недостиг) в
        мярката на продукта и записва взетото в ``consumed_*`` — „изяденото“
        в тази партида (ходовете още са чернови и не се виждат като търсене).
        """
        self.ensure_one()
        rounding = self.product_id.uom_id.rounding
        key = (self.location_id.id, self.product_id.id, lot.id)
        free_stock, incoming = self._forced_lot_supply_breakdown(lot)
        free_stock -= consumed_stock.get(key, 0.0)

        rest = need
        parts = []
        take = float_round(max(min(rest, free_stock), 0.0), precision_rounding=rounding)
        if float_compare(take, 0.0, precision_rounding=rounding) > 0:
            parts.append((take, False))
            rest -= take
        for line, surplus in incoming:
            if float_compare(rest, 0.0, precision_rounding=rounding) <= 0:
                break
            surplus -= consumed_line.get(line.id, 0.0)
            take = float_round(max(min(rest, surplus), 0.0), precision_rounding=rounding)
            if float_compare(take, 0.0, precision_rounding=rounding) <= 0:
                continue
            parts.append((take, line))
            rest -= take
        for qty, line in parts:
            if line:
                consumed_line[line.id] = consumed_line.get(line.id, 0.0) + qty
            else:
                consumed_stock[key] = consumed_stock.get(key, 0.0) + qty
        return parts, float_round(max(rest, 0.0), precision_rounding=rounding)

    def _forced_lot_carve(self, qty, lot, procure_method):
        """Отделя ``qty`` (мярка на продукта) от хода в нов чернови ход с
        един лот. Количеството на хода намалява със същото — сборът остава."""
        self.ensure_one()
        qty_uom = self.product_id.uom_id._compute_quantity(
            qty, self.product_uom, rounding_method="HALF-UP"
        )
        vals = self.copy_data(self._prepare_move_split_vals(qty_uom))[0]
        vals.update({
            "procure_method": procure_method,
            "forced_lot_reserve_only": procure_method == "make_to_stock",
            "forced_lot_ids": [Command.set(lot.ids)],
        })
        # workorder_id е copy=False в mrp — без него частта не е на
        # операцията си в работната поръчка
        if "workorder_id" in self._fields and self.workorder_id:
            vals["workorder_id"] = self.workorder_id.id
        self.product_uom_qty = self.product_uom_qty - qty_uom
        return self.env["stock.move"].create(vals)

    def _forced_lot_cover_from_supply(self):
        """Покрива MTO ходове с форсиран лот от свободното по лота.

        Търсенето се взима първо от свободния склад, после от излишъка на
        отворените покупки (по ред). Всяка покрита част е отделен
        make_to_stock ход с forced_lot_reserve_only; частта от покупка се
        закача към реда ѝ. Недостигът остава на оригиналния MTO ход и се
        набавя от ядрото. Ако недостиг няма, оригиналният ход поема
        последната покрита част.

        Ход с няколко лота: всеки лот се проверява за своя дял (виж
        ``_forced_lot_allocation``). Покритото по лот е отделен ход с този
        лот; недостигът на частично покрит лот — отделен MTO ход с този лот
        (иначе делението на набавянето пак би купило целия му дял).
        Непипнатите лотове остават заедно на оригиналния ход с сбора от
        дяловете си — набавят се както досега. Ако непипнати няма,
        оригиналният ход поема последната част. Сборът на ходовете е
        търсенето на оригинала.

        Връща новите ходове, които трябва да се потвърдят заедно със self.
        """
        new_moves = self.env["stock.move"]
        consumed_stock = {}  # (място, продукт, лот) → количество
        consumed_line = {}  # ред на покупка → количество
        links = []  # (ход, ред на покупка) — закачат се след цикъла
        for move in self._forced_lot_supply_candidates():
            allocation = move._forced_lot_allocation()
            if not allocation:
                continue
            product = move.product_id
            rounding = product.uom_id.rounding
            per_lot = []
            for lot, need in allocation:
                parts, shortfall = move._forced_lot_cover_parts(
                    lot, need, consumed_stock, consumed_line)
                per_lot.append((lot, parts, shortfall))
            if not any(parts for _lot, parts, _sf in per_lot):
                continue
            untouched = self.env["stock.lot"].union(
                *[lot for lot, parts, _sf in per_lot if not parts])
            # частите: (лот, количество, ред или False, начин на набавяне)
            pieces = []
            for lot, parts, shortfall in per_lot:
                if not parts:
                    continue
                pieces += [(lot, qty, line, "make_to_stock") for qty, line in parts]
                if len(per_lot) > 1 and float_compare(
                        shortfall, 0.0, precision_rounding=rounding) > 0:
                    pieces.append((lot, shortfall, False, "make_to_order"))
            # един лот: недостигът остава на оригинала (както досега);
            # няма недостиг → оригиналът поема последната покрита част
            single_shortfall = len(per_lot) == 1 and float_compare(
                per_lot[0][2], 0.0, precision_rounding=rounding) > 0
            own = None
            if not untouched and not single_shortfall:
                own = pieces.pop()
            for lot, qty, line, method in pieces:
                part_move = move._forced_lot_carve(qty, lot, method)
                new_moves |= part_move
                if line:
                    links.append((part_move, line))
            if own:
                lot, _qty, line, method = own
                move.write({
                    "procure_method": method,
                    "forced_lot_reserve_only": method == "make_to_stock",
                    "forced_lot_ids": [Command.set(lot.ids)],
                })
                if line:
                    links.append((move, line))
            elif untouched and len(per_lot) > 1:
                move.forced_lot_ids = [Command.set(untouched.ids)]
            _logger.info(
                "Forced lots %s of %s: move %s covered %s, split into %d move(s); "
                "procured as before: %s",
                ", ".join(lot.display_name for lot, _p, _s in per_lot),
                product.display_name, move.id,
                [(lot.name, sum(q for q, _l in parts), sf) for lot, parts, sf in per_lot],
                len(pieces) + 1,
                move.forced_lot_ids.mapped("name") if move.procure_method == "make_to_order"
                else [],
            )
        for part_move, line in links:
            # както сливането в stock.rule._update_purchase_order_line на
            # purchase_stock: ходът става „надолу“ от реда
            line.sudo().move_dest_ids = [Command.link(part_move.id)]
        return new_moves

    def _forced_lot_po_line_reaches(self, line):
        """Стига ли стоката от реда до мястото на хода.

        Приемането отива в мястото по подразбиране на типа операция (или в
        крайното място на реда, ако е под него — purchase_stock
        _prepare_stock_move_vals); крайното място на реда (от набавянето)
        стига и с push верига. Ако нито едното не е под мястото на хода,
        нищо не носи стоката дотам — не се брои (dropship също отпада).
        """
        self.ensure_one()
        order = line.order_id
        if order.picking_type_id.code != "incoming":
            return False
        location = self.location_id
        dest = self.env["stock.location"].browse(order._get_destination_location())
        final = line.location_final_id or order._get_final_location_record()
        return any(loc and loc._child_of(location) for loc in (dest, final))

    def _forced_lot_supply_breakdown(self, lot):
        """Свободното по лота за този ход, в мярката на продукта.

        Връща (свободен склад, [(ред на покупка, излишък), ...]):

        - свободни кванти (количество − резервирано) под мястото на хода,
          без поддървото на дестинацията му;
        - излишък по отворени покупки с ТОЧНО този лот, които стигат до
          мястото на хода: неполученото минус нерезервираното търсене на
          ходовете, които редът вече захранва (move_dest_ids). Търсенето им
          над неполученото (редът е получен, стоката им е на склад) се брои
          срещу склада;
        - минус нерезервираното търсене на другите отворени ходове за лота от
          същото място, които не чакат своя верига и не са закачени към
          покупка (другите МО-та) — първо от склада, остатъкът от входящото.
          Ход с няколко лота се брои с цялото си търсене към всеки от тях
          — по-скоро купуваме, отколкото да вземем чуждото.
        """
        self.ensure_one()
        product = self.product_id
        location = self.location_id
        rounding = product.uom_id.rounding
        dest_path = self.location_dest_id.parent_path or "/-/"

        quants = self.env["stock.quant"].sudo().search([
            ("product_id", "=", product.id),
            ("lot_id", "=", lot.id),
            ("location_id", "child_of", location.id),
            ("location_id.usage", "=", "internal"),
        ])
        free_stock = sum(
            q.quantity - q.reserved_quantity
            for q in quants
            if not (q.location_id.parent_path or "").startswith(dest_path)
        )

        incoming = []
        fed = self.env["stock.move"]
        # търсенето на захранваните ходове, което неполученото по реда им не
        # покрива (редът е получен, стоката е на склад) — то е срещу склада
        overflow = 0.0
        if "purchase.order.line" in self.env:
            lines = self.env["purchase.order.line"].sudo().search([
                ("product_id", "=", product.id),
                ("forced_lot_ids", "in", lot.ids),
                ("company_id", "=", self.company_id.id),
                ("order_id.state", "in", ("draft", "sent", "to approve", "purchase")),
            ], order="id")
            for line in lines:
                feeding = line.move_dest_ids.filtered(
                    lambda m: m.state not in ("done", "cancel") and m not in self
                ) - fed
                # захранваните от покупка не се броят втори път като конкуренти
                fed |= feeding
                remaining = max(line.product_uom_id._compute_quantity(
                    line.product_qty - line.qty_received, product.uom_id, round=False
                ), 0.0)
                feeding_need = sum(m._forced_lot_unreserved_qty() for m in feeding)
                surplus = remaining - feeding_need
                if float_compare(surplus, 0.0, precision_rounding=rounding) < 0:
                    overflow -= surplus
                    continue
                if line.forced_lot_ids != lot or not self._forced_lot_po_line_reaches(line):
                    continue
                if float_compare(surplus, 0.0, precision_rounding=rounding) > 0:
                    incoming.append((line, surplus))

        others = self.env["stock.move"].sudo().search([
            ("product_id", "=", product.id),
            ("forced_lot_ids", "in", lot.ids),
            # и „assigned“: ход, резервирал ДРУГ лот, още има нужда от този
            ("state", "in", ("confirmed", "waiting", "partially_available", "assigned")),
            ("location_id", "child_of", location.id),
            ("id", "not in", self.ids),
        ]).filtered(
            lambda m: not m.move_orig_ids.filtered(
                lambda o: o.state not in ("done", "cancel")
            )
            and (m.procure_method == "make_to_stock" or m.move_orig_ids)
        ) - fed.sudo()
        competing = sum(m._forced_lot_unreserved_qty() for m in others) + overflow

        free_stock -= competing
        if float_compare(free_stock, 0.0, precision_rounding=rounding) < 0:
            deficit = -free_stock
            free_stock = 0.0
            left = []
            for line, surplus in incoming:
                cut = min(deficit, surplus)
                deficit -= cut
                if float_compare(surplus - cut, 0.0, precision_rounding=rounding) > 0:
                    left.append((line, surplus - cut))
            incoming = left
        return free_stock, incoming

    def _forced_lot_free_supply(self, lot):
        """Свободното по лота за този ход общо (склад + входящо), мярка на продукта."""
        free_stock, incoming = self._forced_lot_supply_breakdown(lot)
        return free_stock + sum(surplus for _line, surplus in incoming)

    def _forced_lot_unreserved_qty(self):
        """Търсенето на хода, което още не е резервирано (мярка на продукта).

        Броят се само редовете с форсиран лот на хода: ред с друг лот (ядрото
        резервира произволен лот на ход без forced_lot_reserve_only) не
        покрива нуждата от форсирания.
        """
        self.ensure_one()
        lines = self.move_line_ids
        if self.forced_lot_ids:
            lines = lines.filtered(lambda ml: ml.lot_id in self.forced_lot_ids)
        reserved = sum(lines.mapped("quantity_product_uom"))
        return max(self.product_qty - reserved, 0.0)

    def _run_procurement(self, old_qties=False):
        """mrp: промяна на количеството на суровина в потвърдено МО.

        Ядрото (mrp/models/stock_move.py _run_procurement) вика
        _adjust_procure_method(), което връща покрития make_to_stock ход в
        MTO по правилото. MTO ход без предшественик никога не резервира —
        МО-то чака покритото завинаги, а разликата се купува без проверка по
        лот (ревю 08.12, т. 5).

        Тук покритите ходове (forced_lot_reserve_only, make_to_stock, без
        верига) не минават през ядрото: остават make_to_stock със старото
        количество, а увеличението се отделя в нов чернови MTO ход, който
        минава през същата проверка като потвърждаването (свободното се
        взима, набавя се само недостигът).
        """
        old_qties = old_qties or {}
        kept = self.filtered(
            lambda m: m.forced_lot_reserve_only
            and m.procure_method == "make_to_stock"
            and not m.move_orig_ids
            and m.state not in ("draft", "done", "cancel")
        )
        res = None
        if self - kept:
            res = super(StockMove, self - kept)._run_procurement(old_qties)
        new_moves = self.env["stock.move"]
        for move in kept:
            diff = move.product_uom_qty - old_qties.get(move.id, 0.0)
            if move.product_uom.compare(diff, 0.0) <= 0:
                continue
            vals = move.copy_data(move._prepare_move_split_vals(diff))[0]
            vals.update({
                "procure_method": "make_to_order",
                "forced_lot_reserve_only": False,
            })
            move.with_context(no_procurement=True).product_uom_qty = (
                move.product_uom_qty - diff
            )
            new_moves |= self.env["stock.move"].create(vals)
        if new_moves:
            # без сливане: сливането пише product_uom_qty на покрития ход, а
            # записът в потвърдено МО пак вика _run_procurement
            new_moves._action_confirm(merge=False)
        kept.filtered(
            lambda m: m.state in ("confirmed", "partially_available")
            and (
                m._should_bypass_reservation()
                or m.picking_type_id.reservation_method == "at_confirm"
                or (m.reservation_date and m.reservation_date <= fields.Date.today())
            )
        )._action_assign()
        return res

    def _update_reserved_quantity_vals(
        self, need, location_id, lot_id=None, package_id=None, owner_id=None, strict=True
    ):
        """Ход с forced_lot_reserve_only резервира САМО форсираните си лотове.

        Без това ядрото взима който и да е лот на продукта (стъкло с друг
        размер), когато ходът вече не е във верига MTO.
        """
        if (
            lot_id
            or not self.forced_lot_reserve_only
            or not self.forced_lot_ids
            or self.product_id.tracking == "none"
        ):
            return super()._update_reserved_quantity_vals(
                need, location_id, lot_id=lot_id, package_id=package_id,
                owner_id=owner_id, strict=strict,
            )
        rounding = self.product_id.uom_id.rounding
        all_vals, taken = [], 0.0
        for lot in self.forced_lot_ids:
            left = need - taken
            if float_compare(left, 0.0, precision_rounding=rounding) <= 0:
                break
            vals, qty = super()._update_reserved_quantity_vals(
                left, location_id, lot_id=lot, package_id=package_id,
                owner_id=owner_id, strict=strict,
            )
            all_vals += vals
            taken += qty
        return all_vals, taken

    def action_open_forced_lot_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": "stock.move.forced.lot.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_move_id": self.id,
                "default_product_id": self.product_id.id,
            },
        }
