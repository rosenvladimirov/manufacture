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

from odoo import api, fields, models
from odoo.tools import float_compare
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)


class StockWarehouseOrderpoint(models.Model):
    _inherit = "stock.warehouse.orderpoint"

    # Ядрото на 19 дефинира _product_location_check като
    # models.Constraint('unique (product_id, location_id, company_id)')
    # (stock/models/stock_orderpoint.py:101). Детето (lot sub-rule) носи
    # същите product/location/company като родителя, затова го подменяме
    # със същото име и празна проверка — table_objects се сливат по име и
    # по-късната дефиниция печели (odoo/orm/model_classes.py:457-462), а
    # Constraint.apply_to_database сваля старото и слага новото при разлика
    # (odoo/orm/table_objects.py:104-117). Дефиницията "CHECK (TRUE)" е
    # буква по буква като в 18, за да съвпадне с коментара в мигрирана база.
    _product_location_check = models.Constraint(
        "CHECK (TRUE)",
        "Replaced by partial unique indexes on parent and lot sub-rules.",
    )

    # Истинската уникалност — частични уникални индекси. В 18 се създаваха
    # само от migrations/18.0.4.0.0/post-migrate.py (т.е. само при ъпгрейд,
    # не при чиста инсталация); в 19 ги декларираме като models.UniqueIndex,
    # така че ги има и при нова база. Имената дават същите имена в базата
    # (stock_warehouse_orderpoint_<име>) като индексите от 18-ата миграция.
    _product_location_parent_idx = models.UniqueIndex(
        "(product_id, location_id, company_id, warehouse_id) WHERE lot_id IS NULL",
        "A replenishment rule already exists for this product on this location.",
    )
    _parent_lot_idx = models.UniqueIndex(
        "(parent_id, lot_id) WHERE parent_id IS NOT NULL AND lot_id IS NOT NULL",
        "This lot already has a sub-rule under the same parent orderpoint.",
    )

    parent_id = fields.Many2one(
        comodel_name="stock.warehouse.orderpoint",
        string="Parent Orderpoint",
        ondelete="cascade",
        index=True,
        help="Lot-level orderpoints attach as children to a product-level "
        "parent. Children inherit product/location/warehouse from parent "
        "and add their own lot_id + min/max thresholds.",
    )

    child_ids = fields.One2many(
        comodel_name="stock.warehouse.orderpoint",
        inverse_name="parent_id",
        string="Lot Sub-rules",
        help="Per-lot reorder rules nested under this product-level "
        "orderpoint. Each child handles one specific lot; the standard "
        "scheduler picks them up automatically.",
    )

    lot_id = fields.Many2one(
        comodel_name="stock.lot",
        string="Lot",
        ondelete="cascade",
        index=True,
        help="Lot this orderpoint targets. Set only on child orderpoints "
        "— leave empty for product-level (parent) rules. When the lot is "
        "deleted, the child orderpoint is removed automatically (cascade).",
    )

    is_lot_child = fields.Boolean(
        compute="_compute_is_lot_child",
        store=True,
        index=True,
        help="True when this orderpoint is a child rule (has parent_id "
        "and lot_id). Used by default search domains to hide children "
        "from the standard list view.",
    )

    child_count = fields.Integer(
        compute="_compute_child_count",
        string="Lot Sub-rules Count",
        help="Number of lot-level sub-rules under this orderpoint. "
        "Shown as a badge in the Replenishment Report to flag parents "
        "that drive per-lot procurement.",
    )

    allowed_lot_ids = fields.Many2many(
        comodel_name="stock.lot",
        compute="_compute_allowed_lot_ids",
        string="Allowed Lots",
        help="Lots eligible to be picked as `lot_id` for a sub-rule under "
        "this orderpoint. Computed from `_get_lot_domain()` — extend that "
        "method in dependent modules to add filters (supplier, attribute, "
        "production date, etc.).",
    )

    @api.depends("child_ids")
    def _compute_child_count(self):
        for op in self:
            op.child_count = len(op.child_ids)

    @api.depends("parent_id")
    def _compute_is_lot_child(self):
        """Any orderpoint with a parent is a child rule.

        Trigger on `parent_id` alone (not `lot_id`) so that incomplete
        children — newly added rows still missing their lot_id — are
        already filtered out of the Replenishment Report. The model
        constraint enforces `lot_id` at save time.
        """
        for op in self:
            op.is_lot_child = bool(op.parent_id)

    @api.depends("product_id")
    def _compute_allowed_lot_ids(self):
        """Re-evaluate the placeholder domain whenever product changes.

        Add `@api.depends(...)` for any field your override of
        `_get_lot_domain` reads, so the M2O picker stays reactive in
        the form view.
        """
        Lot = self.env["stock.lot"]
        for op in self:
            domain = op._get_lot_domain()
            op.allowed_lot_ids = Lot.search(domain) if domain is not None else Lot

    def _get_lot_domain(self):
        """Placeholder domain for the lot picker on sub-rules.

        Override in dependent modules to inject additional filters.
        Examples of common extensions:

            def _get_lot_domain(self):
                domain = super()._get_lot_domain()
                if self.preferred_supplier_id:
                    domain.append(("supplier_id", "=",
                                   self.preferred_supplier_id.id))
                return domain

        Remember to add the new dependency to `_compute_allowed_lot_ids`
        via `@api.depends(...)` so the picker reacts to changes.

        Return `None` to fall through to an empty recordset (rather than
        the default product-only domain).
        """
        self.ensure_one()
        if not self.product_id:
            return [("id", "=", 0)]
        return [("product_id", "=", self.product_id.id)]

    # ---------------------------------------------------------------- constraints

    @api.constrains("parent_id")
    def _check_max_depth(self):
        for op in self:
            if op.parent_id and op.parent_id.parent_id:
                raise ValidationError(self.env._(
                    "Lot sub-rules cannot have their own sub-rules — "
                    "parent-child depth is limited to 2 levels."
                ))
            if op.parent_id == op:
                raise ValidationError(self.env._(
                    "Orderpoint cannot be its own parent."
                ))

    @api.constrains("parent_id", "product_id", "lot_id")
    def _check_child_consistency(self):
        for op in self:
            if not op.parent_id:
                continue
            if op.product_id != op.parent_id.product_id:
                raise ValidationError(self.env._(
                    "Child orderpoint product (%(child)s) must match parent "
                    "product (%(parent)s).",
                    child=op.product_id.display_name,
                    parent=op.parent_id.product_id.display_name,
                ))
            if not op.lot_id:
                raise ValidationError(self.env._(
                    "A child orderpoint must have a Lot set."
                ))
            if op.lot_id.product_id != op.parent_id.product_id:
                raise ValidationError(self.env._(
                    "Lot %(lot)s belongs to %(lot_product)s, not %(product)s.",
                    lot=op.lot_id.name,
                    lot_product=op.lot_id.product_id.display_name,
                    product=op.parent_id.product_id.display_name,
                ))

    @api.constrains("lot_id", "parent_id")
    def _check_unique_lot_per_parent(self):
        for op in self:
            if not op.parent_id or not op.lot_id:
                continue
            dup = self.search([
                ("parent_id", "=", op.parent_id.id),
                ("lot_id", "=", op.lot_id.id),
                ("id", "!=", op.id),
            ], limit=1)
            if dup:
                raise ValidationError(self.env._(
                    "Lot %(lot)s already has a sub-rule under parent %(parent)s.",
                    lot=op.lot_id.name,
                    parent=op.parent_id.name,
                ))

    # ---------------------------------------------------------------- inheritance from parent

    @api.onchange("parent_id")
    def _onchange_parent_inherit(self):
        """Children inherit product/location/warehouse/route from parent."""
        for op in self:
            if not op.parent_id:
                continue
            op.product_id = op.parent_id.product_id
            op.location_id = op.parent_id.location_id
            op.warehouse_id = op.parent_id.warehouse_id
            op.company_id = op.parent_id.company_id
            if not op.route_id:
                op.route_id = op.parent_id.route_id

    @api.model_create_multi
    def create(self, vals_list):
        """Auto-fill child fields inherited from parent at create time."""
        for vals in vals_list:
            parent_id = vals.get("parent_id")
            if not parent_id:
                continue
            parent = self.browse(parent_id)
            vals.setdefault("product_id", parent.product_id.id)
            vals.setdefault("location_id", parent.location_id.id)
            vals.setdefault("warehouse_id", parent.warehouse_id.id)
            vals.setdefault("company_id", parent.company_id.id)
            if parent.route_id:
                vals.setdefault("route_id", parent.route_id.id)
        return super().create(vals_list)

    # ---------------------------------------------------------------- procurement

    def _prepare_procurement_values(self, date=False):
        """Attach forced_lot_ids when this is a child (lot-level) orderpoint.

        Behavior:
        - Child orderpoint with `lot_id` → procurement carries
          `forced_lot_ids = [lot_id]` so the resulting MO/PO is locked
          to that single lot.
        - Parent (product-level) orderpoint → fall back to pending-move
          forced lots collection (existing LogiKal flow). Acts as the
          "orphan lot" rule for procurements not matching any child.
        """
        # 19: параметърът group отпадна заедно с procurement.group
        # (stock/models/stock_orderpoint.py:692, mrp/models/stock_orderpoint.py:237).
        values = super()._prepare_procurement_values(date=date)
        if self.lot_id:
            values["forced_lot_ids"] = self.lot_id
            return values
        pending = self._get_forced_lots()
        if pending:
            values["forced_lot_ids"] = pending
        return values

    def _get_qty_to_order(self, qty_in_progress_by_orderpoint=None):
        """Children-bearing parents do not order at product level.

        When a parent has at least one child sub-rule, the children carry
        the replenishment policy — parent's qty_to_order is suppressed so
        the cron does not double-order. Lots not registered as children
        still flow through the parent's product_min/max as the orphan
        fallback (via standard Odoo handling on demand).

        Lot-level children and product-level parents without children
        fall through to the standard compute.
        """
        # 19: force_visibility_days отпадна (stock/models/stock_orderpoint.py:461).
        if not self.lot_id and self.child_ids:
            return 0.0
        if self._lot_catchall():
            # ядрото чете прогнозата наново с контекста (без lot_id тук) —
            # махат се наличностите на другите партиди, както в `_compute_qty`
            qty_in_progress = (qty_in_progress_by_orderpoint or {}).get(self.id)
            if qty_in_progress is None:
                qty_in_progress = self._quantity_in_progress()[self.id]
            if float_compare(self.qty_forecast, self.product_min_qty,
                             precision_rounding=self.product_uom.rounding) >= 0:
                return 0.0
            forecast = (self.product_id.with_context(self._get_product_context()).virtual_available
                        - self._other_lots_on_hand() + qty_in_progress)
            return self._get_multiple_rounded_qty(
                max(self.product_min_qty, self.product_max_qty) - forecast)
        return super()._get_qty_to_order(
            qty_in_progress_by_orderpoint=qty_in_progress_by_orderpoint,
        )

    def _get_multiple_rounded_qty(self, qty_to_order):
        """Кратното на подправилото по партида — от ОСНОВНОТО правило, ако то има (Любо, 180506).

        Кратното идва от опаковката на доставчика, ако има такава, иначе е прътът:
        PLPWZ.70.111 — основно „Каса 84×6,5 м“ (546 м), подправило 6500 „Bar 6.5m“ ⇒
        поръчва се на цели каси (1 638 м), не на пръти (1 235 м). Основното без мярка
        (PLAWC 38/45) ⇒ остава прътът на партидата. Същото като в 18 (qty_multiple 546).
        """
        multiple = self.parent_id.replenishment_uom_id if self.lot_id and self.parent_id else False
        if not multiple:
            return super()._get_multiple_rounded_qty(qty_to_order)
        uom = self.product_id.uom_id
        qty = uom._compute_quantity(uom.round(qty_to_order), multiple)
        qty = fields.Float.round(qty, precision_digits=0, rounding_method="UP")
        return multiple._compute_quantity(qty, uom)

    def _get_product_context(self):
        """Scope stock reads to this lot for child orderpoints.

        Child orderpoints compute their qty_forecast/qty_on_hand from
        quants of `lot_id` only, not all lots of the product. Standard
        Odoo passes `location` in the context; we also inject
        `lot_id` so `product.virtual_available` filters correctly.
        """
        # 19: visibility_days отпадна (stock/models/stock_orderpoint.py:484);
        # lot_id в контекста се чете от stock/models/product.py:154,180-183.
        ctx = super()._get_product_context()
        if self.lot_id and not self._lot_catchall():
            ctx["lot_id"] = self.lot_id.id
        return ctx

    # ---------------------------------------------------------------- catch-all child (18 semantics)

    def _lot_catchall(self):
        """Подправилото поема и търсенето БЕЗ партида — както в 18.

        Задача №302 (Клаудио 180445, 02.12.2026): в 19 ядрото филтрира по
        `lot_id` от контекста и ДВИЖЕНИЯТА (stock/models/product.py,
        ``move_line_ids.lot_id``), а в 18 — само наличността. Подправилото по
        партида 6500 спря да вижда търсенето от МО без партида, а основното
        правило по замисъл мълчи (горе) ⇒ никой не поръчваше: 578 профила.

        Поема го ЕДИНСТВЕНОТО подправило на основното правило (576 от 578 в
        dev19) — дължината по подразбиране. При две и повече подправила кое
        да поеме не се гадае: остава поведението на 19 (виж ADR).
        """
        self.ensure_one()
        return bool(self.lot_id and self.parent_id and len(self.parent_id.child_ids) == 1)

    def _other_lots_on_hand(self):
        """Наличното на ДРУГИТЕ партиди в мястото на правилото.

        Контекстът на подправилото-поемач е без `lot_id` (иначе движенията се
        губят), а наличността трябва да остане само на неговата партида —
        точно както в 18: наличност по партида + всички движения.
        """
        self.ensure_one()
        ctx = super()._get_product_context()
        product = self.product_id
        return (product.with_context(ctx).qty_available
                - product.with_context(dict(ctx, lot_id=self.lot_id.id)).qty_available)

    def _compute_qty(self):
        super()._compute_qty()
        for op in self.filtered(lambda o: o.product_id and o.location_id and o._lot_catchall()):
            other = op._other_lots_on_hand()
            op.qty_on_hand -= other
            op.qty_forecast -= other

    # ---------------------------------------------------------------- existing pending-move lots

    def _get_forced_lots(self):
        self.ensure_one()
        # Точката стои на РОДИТЕЛЯ (напр. WH/Stock), а движенията тръгват от
        # основната наличност на склада — след „Рафт“ (11.09) това е ЛИСТЪТ
        # WH/Stock/Рафт. Точно равенство с локацията на точката ги губеше и
        # покупката излизаше без лот. НЕ child_of: той би придърпал и лотовете
        # на Pre-Production и Remnant/Offcut (остатъци) в покупката.
        locations = self.location_id | self.warehouse_id.lot_stock_id
        moves = self.env["stock.move"].search([
            ("product_id", "=", self.product_id.id),
            ("location_id", "in", locations.ids),
            ("state", "in", ("waiting", "confirmed", "partially_available")),
            ("forced_lot_ids", "!=", False),
        ])
        if not moves:
            return self.env["stock.lot"]
        lots = moves.mapped("forced_lot_ids")
        _logger.info(
            "Orderpoint %s (%s): found %d forced lot(s) from %d pending move(s)",
            self.name, self.product_id.display_name, len(lots), len(moves),
        )
        return lots
