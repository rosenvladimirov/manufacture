# Copyright 2026 Rosen Vladimirov, Terraros Commerce Ltd.
# License OPL-1 (Odoo Proprietary License v1.0)
# https://www.odoo.com/documentation/user/legal/licenses/licenses.html

import contextlib
import json
import logging
import math

import psycopg2

from odoo import _, api, fields, models
from odoo.exceptions import RedirectWarning, UserError
from markupsafe import Markup
from odoo.tools import float_compare

_logger = logging.getLogger(__name__)


class MrpProduction(models.Model):
    """Inject a 'preparation' gate **after** Plan in the MO lifecycle.

    State flow when ``picking_type_id.staged_preparation_enabled`` is True:

        draft
          ↓ action_confirm  (native — Pick/Store pickings и PO chain
          ↓                  се раждат веднага, MTO маршрутите работят нормално;
          ↓                  glass / armouring lot-tracked продукти получават
          ↓                  своите PO drafts at confirm time)
        confirmed
          ↓ button_plan (Enterprise Plan)  — workorders се планират нативно,
          ↓                                  after super(): state flip-ва към
          ↓                                  'preparation' за staged MOs.
        preparation                       ← Pre-production gate: workorders
          │                                 имат назначени dates, материалите
          │                                 имат PO chain, но операторът не
          │                                 може да стартира progress. Visual
          │                                 marker за "planned, awaiting
          │                                 floor release".
          ↓ action_prepare_production
        confirmed                         ← Released to floor: progress е
          ↓                                 unlock-нат, нищо логистично не
          ↓                                 се мени (Pick/Store вече живи).
        progress → to_close → done

    When ``staged_preparation_enabled`` е False, MO следва native draft →
    confirmed → progress → done flow непокътнато.

    **ХИБРИД (v18.0.2.2.0):** избирателно отлагане на вътрешните компонентни
    picks до floor release, БЕЗ да чупи glass/MTO chain-а:
      • lot-tracked компоненти (стъкло, барове) → нормален make_to_order на
        Confirm → PO/MTO chain тръгва навреме (доставчиците получават поръчки
        рано — точно това, което старият full-suppress чупеше).
      • non-lot-tracked компоненти (хардуер) → форсирани make_to_stock в
        stock.move._adjust_procure_method докато ``staged_released`` е False →
        вътрешните Стока→Pre-Production picks НЕ се раждат на Confirm. Раждат
        се едва на action_prepare_production (re-confirm с make_to_order).

    Така floor-ът не получава вътрешни трансфери преди „Подготви за
    производство", а стъклото/MTO пак получават PO навреме. Дискриминаторът е
    ``product.tracking`` (none → отлага се; lot/serial → не).

    **Фаза 2 / правило B (v18.0.2.5.0) — move-level недостиг + идемпотентност:**
    при action_prepare_production консумационният парон N (Pre-Production→
    Production) е make_to_stock и при assign резервира наличния Pre-Production
    буфер ПЪРВО. Пикът ① (Stock→Pre-Production) се оразмерява на НЕДОСТИГА =
    N.demand − N.reserved. Буферът покрива всичко → пик не се прави (Prepare е
    идемпотентен: повторен натиск не дублира — лекува 161-164). Материал,
    резервиран за ЧУЖДО МО, не се краде (assign взима само свободния quant), та
    правилно остава в недостига. Стъклото/lot-tracked си остава отделно (свой
    PO/MTO chain от Confirm; не влиза в дневния Stock→Pre-Production пик).

    **История:** v18.0.1.x правеше full-suppress (всичко след Prepare) →
    чупеше glass MTO. v18.0.2.0.0 махна suppress-а изцяло (всичко на Confirm) →
    floor получаваше трансфери преди подготовка. v18.0.2.2.0 = хибридът между
    двете. v18.0.2.4.0 добави батч агрегацията (Фаза 1). v18.0.2.5.0 = правило B.
    """

    _inherit = "mrp.production"

    state = fields.Selection(
        selection_add=[
            ("confirmed",),
            ("preparation", "Preparation"),
            ("progress",),
        ],
        ondelete={"preparation": lambda recs: recs.write({"state": "confirmed"})},
    )

    staged_preparation_enabled = fields.Boolean(
        related="picking_type_id.staged_preparation_enabled",
        store=False,
        help="Mirror of the picking type's flag — drives override visibility.",
    )

    staged_released = fields.Boolean(
        string="Released to floor",
        default=False,
        copy=False,
        help=(
            "True след 'Подготви за производство'. Докато е False (intermediate "
            "фаза), не-стъклените raw moves са swap-нати на Stock→Production "
            "(1-step, make_to_stock) → резервират от WH/Stock + ордерпоинтът "
            "вижда търсенето, БЕЗ физически Стока→Pre-Production pick. На "
            "'Подготви' се swap-ват обратно към буфера и се ражда вторият пикинг."
        ),
    )
    staged_cutting_optimization_id = fields.Many2one(
        "mrp.cutting.optimization",
        string="Staged cutting optimization",
        copy=False,
        help=(
            "Живата разкройна оптимизация, изчислена в _staged_optimize_and_gate "
            "(ПРЕДИ confirm). Whole-bar планът и forced-lot пиновете четат от нея. "
            "copy=False → backorder-ите не я наследяват (нямат нов разкрой)."))
    # ADR-0098 / ADR-0100 (Любо, 20.10): ПфП е ВИНАГИ фонова задача —
    # разкроят и материализацията не се смятат в заявката на браузъра.
    staged_prep_job_state = fields.Selection(
        [("queued", "Cutting running"),
         ("awaiting", "Cutting awaits approval"),
         ("releasing", "Preparation running"),
         ("failed", "Preparation failed")],
        string="Background Preparation",
        copy=False,
        help="Prepare for Production runs as a background job. While it runs "
             "the order cannot be prepared again; when it ends you get a "
             "notification and a note in the chatter.")
    staged_prep_job_uuid = fields.Char(copy=False, readonly=True)
    # №312 (25.11): полето по-горе казва какво е ЗАПОЧНАЛО, не какво още
    # тече. Умре ли задачата, без да успее да се отбележи (срив, спрян
    # работник, паднал обработчик на грешката), МО-то остава на „тече
    # подготовка“ — а екранът криеше бутона именно по полето и нямаше как
    # човек да го върне. Бутоните вече питат ЖИВА ЛИ Е задачата.
    staged_prep_job_alive = fields.Boolean(
        string="Background job still running",
        compute="_compute_staged_prep_job_alive",
        help="True only while the background job behind this order is still "
             "alive in the queue. An order left behind by a job that died is "
             "not blocked: it can be prepared again.")
    staged_prep_error = fields.Text(
        string="Preparation Error", copy=False, readonly=True)
    # Любо 21.10 (TG 173288): „да записва грешките във формичката за
    # одобрение“ — предупрежденията от разкроя не само изскачат.
    staged_prep_warnings = fields.Text(
        string="Cutting Warnings", copy=False, readonly=True)
    # Като при вноса от ЛогиКал: процент и етап, които се виждат, ДОКАТО
    # задачата върви — четат се от отделната таблица (non-stored).
    staged_prep_progress = fields.Float(
        string="Preparation Progress", compute="_compute_staged_prep_progress")
    staged_prep_stage = fields.Char(
        string="Preparation Stage", compute="_compute_staged_prep_progress")

    def _compute_staged_prep_progress(self):
        uuids = [u for u in self.mapped("staged_prep_job_uuid") if u]
        rows = {r.job_uuid: r for r in self.env[
            "mrp.production.prep.progress"].sudo().search(
                [("job_uuid", "in", uuids)])} if uuids else {}
        for production in self:
            row = rows.get(production.staged_prep_job_uuid)
            production.staged_prep_progress = row.progress if row else 0.0
            production.staged_prep_stage = row.stage if row else False

    # ── Staged endpoint-swap helpers ────────────────────────────────────
    def _staged_intermediate_active(self):
        """True докато MO е staged и още НЕ е released към пода."""
        self.ensure_one()
        return bool(self.staged_preparation_enabled and not self.staged_released)

    def _staged_warehouse(self):
        self.ensure_one()
        return (self.picking_type_id.warehouse_id
                or self.location_src_id.warehouse_id
                or self.env["stock.warehouse"])

    @staticmethod
    def _staged_is_glass(product):
        """Стъклото (категория съдържа 'Glass') остава MTO — НЕ се swap-ва."""
        return "Glass" in (product.categ_id.complete_name or "")

    # ── Първата операция (Любо, #11228, 10.12) ──────────────────────────
    # „ПфП създава Pick Components САМО за материалите на ПЪРВАТА операция;
    # ред без операция = първата (както при отказа на ПфП, ADR-0186).“
    # Материалите на по-късните операции — стъклото на L Glazing (монтаж),
    # L GlazingSF (остъкляване в цеха) — се изписват направо от рафта
    # (lot_stock_id), без пик: на пода на цеха не им е мястото.
    # Дотук стъклото на монтажа влизаше в PC още при потвърждаване, а
    # „Подготви“ слагаше при него и обкова на остъкляването (WH/PC/00158).

    def _staged_first_operation(self):
        """Първата операция С МАТЕРИАЛИ: най-малка поредност, после id.

        Само приложимите за продукта (``_skip_operation_line`` — архивирана
        или за друг вариант не се брои). Решение на Любо (10.12, 2.36.2):
        празна операция не се брои — „L Engineering“ (seq 10, без редове) на
        рецепта 733 правеше всичките 20 материала на Production ALU в M001998
        „по-късни“ и ги изкарваше от Pick Components. С материали е операция,
        на която стои ред на рецептата или суровина на МО-то. Няма ли такава —
        празно, т.е. всичко е първо (`_staged_is_first_operation`).
        """
        self.ensure_one()
        operations = self.bom_id.operation_ids.filtered(
            lambda o: not o._skip_operation_line(
                self.product_id, self.never_product_template_attribute_value_ids))
        with_materials = (
            self.bom_id.bom_line_ids.operation_id
            | self.move_raw_ids.filtered(
                lambda m: m.state != "cancel").operation_id)
        operations = operations.filtered(lambda o: o in with_materials)
        return operations.sorted(lambda o: (o.sequence, o.id))[:1]

    def _staged_is_first_operation(self, move_or_operation):
        """Материалът на ПЪРВАТА операция ли е (ход или операция).

        Без операция ⇒ първата. Рецепта без операции ⇒ всичко е първо.
        Операция от друга рецепта (на кит) ⇒ първата — не знаем мястото ѝ в
        тази, затова поведението остава старото (през ПфП).
        """
        self.ensure_one()
        operation = move_or_operation
        if operation and operation._name == "stock.move":
            operation = operation.operation_id
        if not operation:
            return True
        first = self._staged_first_operation()
        if not first or operation.bom_id != self.bom_id:
            return True
        return operation == first

    def _staged_raft_location(self, product, operation):
        """Рафтът на склада за материал на по-късна операция, иначе False.

        Само за staged МО: по-късната операция взима от рафта (lot_stock_id)
        и преди, и след „Подготви“ — иначе ново движение (Update BoM, смяна
        на количеството) пак би тръгнало от Pre-Production и би родило пик.
        """
        self.ensure_one()
        if not self.staged_preparation_enabled:
            return False
        if self._staged_is_first_operation(operation):
            return False
        wh = self._staged_warehouse()
        return wh.lot_stock_id if wh else False

    # ── Override: raw/finished move endpoints в intermediate фаза ────────
    # Не-стъклените raw moves → Stock→Production (1-step, make_to_stock):
    # резервират от WH/Stock, ордерпоинтът вижда търсенето, няма буфер-pick.
    # Finished move → Production→Stock (1-step). Стъклото остава нативно (pbm,
    # make_to_order) → glass PO + pick на Confirm. На 'Подготви' се swap-ват
    # обратно към pbm/sam буфера (action_prepare_production).

    def _get_move_raw_values(self, product, product_uom_qty, product_uom,
                             operation_id=False, bom_line=False):
        vals = super()._get_move_raw_values(
            product, product_uom_qty, product_uom, operation_id, bom_line)
        # #11228: материал на по-късна операция — от рафта, без ПфП, във
        # всяка фаза. Стъклото оставя начина на набавяне на ядрото (MTO от
        # рафта, покупката се връзва направо към суровината); другото е MTS
        # (виж stock.move._staged_keep_mts).
        operation = operation_id
        if not isinstance(operation, models.BaseModel):
            operation = self.env["mrp.routing.workcenter"].browse(operation or [])
        if not operation and bom_line:
            operation = bom_line.operation_id
        raft = self._staged_raft_location(product, operation)
        if raft:
            vals["location_id"] = raft.id
            vals["warehouse_id"] = raft.warehouse_id.id
            if not self._staged_is_glass(product):
                vals["procure_method"] = "make_to_stock"
            return vals
        if not self._staged_intermediate_active():
            return vals
        if self._staged_is_glass(product):
            return vals
        wh = self._staged_warehouse()
        if wh and wh.lot_stock_id:
            vals["location_id"] = wh.lot_stock_id.id
            vals["warehouse_id"] = wh.id
            vals["procure_method"] = "make_to_stock"
        return vals

    def _get_move_finished_values(self, product_id, product_uom_qty, product_uom,
                                  operation_id=False, byproduct_id=False,
                                  cost_share=0):
        vals = super()._get_move_finished_values(
            product_id, product_uom_qty, product_uom,
            operation_id, byproduct_id, cost_share)
        if not self._staged_intermediate_active():
            return vals
        wh = self._staged_warehouse()
        if wh and wh.lot_stock_id:
            vals["location_dest_id"] = wh.lot_stock_id.id
            vals["warehouse_id"] = wh.id
        return vals

    # ── Override: button_plan (EE Plan) ─────────────────────────────────
    # Native ``button_plan`` (mrp/models/mrp_production.py:1613):
    #     orders_to_plan = self.filtered(lambda order: not order.is_planned)
    #     orders_to_confirm = orders_to_plan.filtered(lambda mo: mo.state == 'draft')
    #     orders_to_confirm.action_confirm()
    #     for order in orders_to_plan:
    #         order._plan_workorders()
    #     return True
    #
    # След като super() мине → workorders са планирани (is_planned=True),
    # raw moves имат свои Pick pickings ако warehouse е 2/3-step, PO drafts
    # за MTO компоненти са родени. Flip-ваме state към 'preparation' за
    # staged-enabled MOs — това е post-plan gate преди progress.

    def button_plan(self):
        # Re-staging блок (#10): вече стейджнато/пуснато MO не се планира повторно.
        for production in self:
            if production.staged_released:
                raise UserError(_(
                    "MO %s is already staged/released — re-planning is blocked "
                    "(prevents duplicate transfers / negative stock).",
                    production.name))
        result = super().button_plan()
        moved = self.browse()
        for production in self:
            if (
                production.staged_preparation_enabled
                and production.state == "confirmed"
            ):
                production.state = "preparation"
                moved |= production
        return self._staged_plan_list_action(moved) or result

    def button_unplan(self):
        """№159 (Любо, 13.10): „ако планирам някоя поръчка тя минава в статус
        ПФП, но ако избера Unplan не я връща в статус Confirmed“. `button_plan`
        вдига confirmed → preparation, а обратното липсваше ⇒ МО оставаше в
        подготовка без план. Пусната (staged_released) — отказ, като при
        повторния Plan: трансферите вече са родени."""
        for production in self:
            if production.staged_released:
                raise UserError(_(
                    "MO %s is already staged/released — unplanning is blocked "
                    "(its transfers are already made).",
                    production.name))
        result = super().button_unplan()
        for production in self:
            if production.staged_preparation_enabled and production.state == "preparation":
                production.state = "confirmed"
        return result

    def _staged_plan_list_action(self, moved):
        """№119 (Любо, 01.10): „Plan“ от СПИСЪКА → списъкът наново с филтъра
        „In Preparation“, не „To Do“ — планираните МО отиват точно там.

        Само когато бутонът е натиснат от списъка (контекстът го носи от
        изгледа) и поне едно МО е минало в подготовка. От формата — нищо не се
        сменя: човекът остава на своето МО.
        """
        if not (moved and self.env.context.get("staged_plan_from_list")):
            return False
        action = self.env["ir.actions.act_window"]._for_xml_id("mrp.mrp_production_action")
        action["context"] = {"search_default_staged_in_preparation": 1}
        action["target"] = "main"
        return action

    def button_mark_done(self):
        # Produce ГАРД (Phase 2, B+A — дизайн Любо, msg 157110): staged MO НЕ
        # може да Produce, ако whole-bar трансферът към Pre-Production още не е
        # валидиран — иначе консумацията не намира материал в буфера и (при
        # разрешен отрицателен склад) бие ТИХО на минус (най-вероятният корен на
        # предишния омазан случай). Инвариант = РЕЗЕРВАЦИЯТА; твърд (пренася
        # force, защото е ПРЕДИ super()); съобщението сочи висящия WH/PC трансфер.
        # СТРУКТУРЕН тригер (adversarна верификация): викаме за ВСЯКО MO —
        # гардът е no-op ако няма staged bar pbm-леги. Не се ключа на мутируемия
        # staged_released (copy=False → backorder-ите го губят) нито на
        # picking-type флага → backorder-и и директен Produce от 'preparation'
        # СЪЩО се охраняват (и двете заобикаляха стария флагов тригер).
        for production in self:
            # 🔑 ПЪРВО отменените: другият гард стеснява по cut
            # продукти и изключва `cancel` по построение, тъй че не
            # покрива случая с армировката.
            production._staged_guard_cancelled_raw()
            production._staged_guard_pre_production()
        # Whole-bar B credit-back (Любо 157140): offcut by-product move-овете се
        # създават ПРЕДИ super() → pre_button_mark_done/_mark_byproducts_as_
        # produced ги вижда (picked=True), после _post_inventory→_cal_price
        # override ги остойностява (cost_share) → offcut намалява себестойността
        # на готовия продукт СТРОГО FIFO. Идемпотентно (guard на входа).
        for production in self:
            production._staged_create_offcut_byproducts()
        # №93 (18.0.2.23.0): „Produce" НЕ ражда остатък. Той е роден при PfP
        # (трансферът „Remnants <разкрой>"), а лотът му е сменен при кацането на
        # прътите. Консумацията (плъгинът) изписва само „пръти − остатъци".
        # #10: производството да работи И от 'preparation' (native очаква
        # confirmed/progress). Директен mark_done от Preparation → авто-старт.
        for production in self:
            if production.state == "preparation":
                production.state = "progress"
        return super().button_mark_done()

    def _staged_create_buffer_pick(self, consumption, stock_loc, pbm, pg,
                                   pbm_type, shortage):
        """Пик за недостига на консумация, която е РОДЕНА вече в буфера.

        🔑 ЗАЩО СЪЩЕСТВУВА (11.09): поръчките от точка за поръчка се раждат по
        стандартния двустъпков път — суровините им излизат направо с
        `location_id = Pre-Production`, в същата секунда като поръчката. Няма
        едностъпково движение, което да се преражда в пик, тъй че подготовката
        не създаваше НИЩО.
        ```
        WH/MO/01690 · 01691 · от OP/00627 и OP/00628
        суровина 0.00 / 8.75 · буфер 0.00 · WH/Stock 10.50 м
        Produce → „You need to supply a Lot/Serial Number"
        ```
        ⚠️ И екранът лъжеше в обратната посока: „Component Status: Available",
        защото брои целия склад, а резервацията е нула.

        ⇒ Мерилото е НЕДОСТИГЪТ срещу буфера, не откъде тръгва движението.
        Пикът е обикновено попълване Склад → буфер, за липсващото.

        ⛔ Невързан, като всички останали след ④: следата е `staged_pick_move_id`,
        не `move_orig_ids`. Форсираният лот се пренася — инак пикът би донесъл
        друг прът и проследимостта пада без грешка.
        """
        self.ensure_one()
        pick = consumption.copy({
            "location_id": stock_loc.id,
            "location_dest_id": pbm.id,
            "product_uom_qty": shortage,
            "raw_material_production_id": False,
            "workorder_id": False,
            # 19: procurement.group отпадна — групирането е по stock.reference.
            "reference_ids": [(6, 0, pg.ids)],
            # 19: трансферите на МО-то се смятат през production_group_id
            # (copy=False) — без него пикът не се вижда от МО-то
            "production_group_id": self.production_group_id.id,
            "picking_id": False,
            "picking_type_id": (pbm_type.id if pbm_type
                                else consumption.picking_type_id.id),
            "procure_method": "make_to_stock",
            "move_orig_ids": False,
            "move_dest_ids": False,
            "forced_lot_ids": [(6, 0, consumption.forced_lot_ids.ids)],
            "state": "draft",
        })
        consumption.staged_pick_move_id = pick.id
        return pick

    def _staged_note_no_transfer(self, prichina):
        """Бележка в чатъра: подготвителен трансфер НЕ е създаден, и защо.

        🔑 ЗАЩО СЪЩЕСТВУВА: пикингът се ражда само за движения, които в мига на
        подготовката тръгват от склада. Не се ли роди, дотук не оставаше НИЩО —
        нито ред в лога, нито бележка. Мерено на 10.09 (Клаудио): 17 поръчки без
        подготвителен трансфер, 16 от тях вече произведени.

        ⚠️ И най-скъпото беше не липсата, а че причината не се пази: щом
        подготовката веднъж пренасочи движението към Pre-Production, данните вече
        не помнят откъде е тръгвало. Затова бележката се пише В МОМЕНТА.

        ⛔ Не спира нищо. Липсата на трансфер може да е напълно редна (едностъпков
        склад, стъкло, изцяло от остатъци) — казва се, не се съди.
        """
        self.ensure_one()
        self.message_post(body=_(
            "No preparation transfer was created for this order, because "
            "%(reason)s. The components will be consumed straight from their "
            "current location. If a transfer was expected here, this is the "
            "moment it did not happen.",
            reason=prichina,
        ))

    def _staged_pattern_owner(self, pattern):
        """Детерминистичен owner-MO id на pattern-а (споделеният прът се брои
        ВЕДНЪЖ). Owner = MO с макс piece-метри на pattern-а, tie→най-малко id;
        fallback на product-ниво (в opt.production_ids) за unlinked patterns.
        ЕДНА логика за fresh plan / offcut leg / credit-back → нула двойно
        кредитиране при cross-MO shared бар. Връща owner id или False.
        """
        self.ensure_one()
        opt = self.staged_cutting_optimization_id
        Piece = self.env.get("mrp.cutting.piece")
        if not opt or Piece is None:
            return False
        mo_m = {}
        for pc in Piece.search([("cutting_pattern_id", "=", pattern.id),
                                ("production_id", "!=", False)]):
            mo_m[pc.production_id.id] = mo_m.get(pc.production_id.id, 0.0) \
                + (pc.length_mm or 0.0) * (pc.quantity or 0.0)
        if mo_m:
            return max(mo_m, key=lambda mid: (mo_m[mid], -mid))
        # unlinked → product-ниво fallback измежду MO-тата в оптимизацията
        opt_mo_ids = set(opt.production_ids.ids)
        same_prod = opt.pattern_ids.filtered(
            lambda p: p.bar_product_id == pattern.bar_product_id)
        prod_mo = {}
        for pc in Piece.search([("cutting_pattern_id", "in", same_prod.ids),
                                ("production_id", "!=", False)]):
            if pc.production_id.id in opt_mo_ids:
                prod_mo[pc.production_id.id] = prod_mo.get(
                    pc.production_id.id, 0.0) \
                    + (pc.length_mm or 0.0) * (pc.quantity or 0.0)
        cand = prod_mo or {mid: 0.0 for mid in opt_mo_ids}
        if not cand:
            return False
        return max(cand, key=lambda mid: (cand[mid], -mid))

    def _staged_whole_bar_plan(self):
        """Whole-bar консумация (costing A, Любо 157140) per бар-продукт, UoM=м.

        Връща {product: (whole_bar_meters, [source_lots])} за СВЕЖИ цели пръти на
        self (source_offcut_lot_id празно; старите остатъци → `_staged_offcut_plan`,
        пътуват с PC). Анкер =
        staged_cutting_optimization_id. meters = Σ(usage_count × bar_capacity_mm)
        /1000 за pattern-и, чийто owner (_staged_pattern_owner) е MO∈self.
        Инвариант: Σ_batch == total_bars_used × capacity/1000 (валидирано 572/88).
        """
        self.ensure_one()
        opt = self.staged_cutting_optimization_id
        if not opt or opt.state != "done":
            return {}
        self_ids = set(self.ids)
        plan = {}
        for pattern in opt.pattern_ids.filtered(
                lambda p: not p.source_offcut_lot_id
                and p.source_model == "stock.lot" and p.source_id
                and p.bar_product_id):
            if self._staged_pattern_owner(pattern) not in self_ids:
                continue
            product = pattern.bar_product_id
            meters, lots = plan.get(product, (0.0, set()))
            meters += pattern.usage_count * pattern.bar_capacity_mm / 1000.0
            lots.add(pattern.source_id)
            plan[product] = (meters, lots)
        return {p: (m, sorted(lots)) for p, (m, lots) in plan.items()}

    def _staged_batch_bar_plan(self):
        """Планът на РАЗКРОЯ за цялата партида: ``{product: метри}``.

        Агрегирано, НЕ per-МО. Сумата е авторитетна; разбивката по собственик
        не е — при cross-MO един прът съдържа парчета от няколко поръчки и
        ``_staged_pattern_owner`` го приписва целия на едната (виж бележката
        при whole-bar override-а, 19.08).

        Този план знае РАЗПОЛОЖЕНИЕТО — кое парче на кой прът ляга — затова е
        меродавен за това КОЛКО пръта да се преместят. Осредненото количество
        знае само метри и служи само когато план изобщо няма.
        Аргументът е на Клаудио, 19.08.
        """
        plan = {}
        for opt in self.mapped("staged_cutting_optimization_id"):
            if not opt or opt.state != "done":
                continue
            for pattern in opt.pattern_ids.filtered(
                    lambda p: not p.source_offcut_lot_id
                    and p.source_model == "stock.lot" and p.source_id
                    and p.bar_product_id
                    # 👻 ПРАЗНИ pattern-и НЕ се броят (Любо/Клаудио, 19.08).
                    # Оптимизаторът издава прът с cuts_json "{}" — не реже нито
                    # един милиметър, но стои в плана като използван. Мерено:
                    # 4 от 4 сесии, винаги ЕДИН, винаги касата (6150), винаги
                    # „6150 — P8", remnant 6130, disposition offcut. Сесия 3
                    # (седем МО) го няма — появява се при набора без МО 22.
                    # Ако се брои, пикингът занася в склада прът, от който няма
                    # какво да се отреже, и отпадъкът излиза завишен:
                    # каса 4.76% вместо 2.44%, цялата сесия 3.81% вместо 2.97%.
                    and (p.cuts_json or "").strip() not in ("", "{}", "[]")):
                product = pattern.bar_product_id
                plan[product] = plan.get(product, 0.0) + (
                    pattern.usage_count * pattern.bar_capacity_mm / 1000.0)
        return plan

    @api.model
    def _staged_buffer_reserved(self, consumptions, product, pbm,
                                skip_lots=None):
        """Колко от продукта консумациите ВЕЧЕ държат в буфера (№120).

        Броят се резервираните редове на консумациите на партидата в `pbm`
        (и поддървото му), в мерната единица на движението. Редове на лотовете
        в ``skip_lots`` (старите остатъци — те пътуват с отделен крак) не се
        броят. Резервираното за ЧУЖДО МО не е в ``consumptions`` ⇒ не се брои.
        """
        skip_lots = skip_lots or self.env["stock.lot"]
        prefix = pbm.parent_path or "/-/"
        lines = consumptions.filtered(
            lambda m: m.product_id == product
            and m.state not in ("done", "cancel")).move_line_ids.filtered(
            lambda ml: (ml.location_id.parent_path or "").startswith(prefix)
            and ml.lot_id not in skip_lots)
        return sum(ml.product_uom_id._compute_quantity(
            ml.quantity, ml.move_id.product_uom) for ml in lines)

    @api.model
    def _staged_buffer_whole_bars(self, consumptions, product, pbm, bar_lot,
                                  skip_lots=None):
        """Метрите ЦЕЛИ пръти в буфера, на разположение на партидата (№120, т.2).

        🔴 Тест 02.10 (Клаудио, M002088): в буфера 2 свободни цели пръта лот
        6500 (13 м); МО-то при потвърждаване резервира от тях 11,58 м. Броят на
        резервираните метри, закръглен надолу, дава 1 прът ⇒ пикът докарва цял
        прът в повече. Физически в буфера стоят ДВА.
        ⇒ Брои се физическото: количеството на лотовете с дължината на целия
        прът в `pbm` (и поддървото му), минус резервираното за ЧУЖДИ движения —
        свободното и резервираното от консумациите на партидата. Свободното се
        брои, защото партидата резервира точно оттам при потвърждаване.
        Старите остатъци (``skip_lots``) и лотовете с друга дължина не са цели
        пръти. Резултатът е в цели пръти, надолу, в мерната единица на продукта.
        """
        skip_lots = skip_lots or self.env["stock.lot"]
        if not bar_lot or not bar_lot.bar_length_mm or not pbm:
            return 0.0
        bar_m = bar_lot.bar_length_mm / 1000.0
        quants = self.env["stock.quant"].sudo().search([
            ("product_id", "=", product.id),
            ("location_id", "child_of", pbm.id),
            ("lot_id.bar_length_mm", "=", bar_lot.bar_length_mm),
        ]).filtered(lambda q: q.lot_id not in skip_lots and q.quantity > 0)
        if not quants:
            return 0.0
        free = sum(q.quantity - q.reserved_quantity for q in quants)
        lots = quants.lot_id
        ours = consumptions.filtered(
            lambda m: m.product_id == product
            and m.state not in ("done", "cancel")).move_line_ids.filtered(
            lambda ml: ml.lot_id in lots
            and ml.location_id in quants.location_id)
        ours_qty = sum(ml.product_uom_id._compute_quantity(
            ml.quantity, product.uom_id) for ml in ours)
        bars = (free + ours_qty) / bar_m
        return max(math.floor(bars + 1e-6), 0) * bar_m

    @api.model
    def _staged_plan_pick_target(self, planned, reserved, bar_m):
        """Пикът по плана: планът минус буфера, в ЦЕЛИ пръти (№120).

        Складът вади цели пръти, затова недостигът се закръгля НАГОРЕ до
        прът; буферът покрива всичко ⇒ 0. Делението се изчиства от шума на
        плаващата запетая (209,10 / 6,15 = 33,999… или 34,000…1), иначе
        закръглянето нагоре би добавило прът отгоре.
        """
        need = max((planned or 0.0) - (reserved or 0.0), 0.0)
        bars = need / bar_m
        if abs(bars - round(bars)) < 1e-6:
            bars = round(bars)
        return math.ceil(bars) * bar_m

    def _staged_offcut_plan(self):
        """Offcut-sourced консумация per (bar_product, source_offcut_lot): метри.
        Патерни с source_offcut_lot_id SET (режат от СЪЩЕСТВУВАЩ offcut лот).
        meters = usage_count × bar_capacity_mm/1000 (за offcut pattern
        bar_capacity_mm == source_offcut_lot.offcut_length_mm). Owner attribution
        ИДЕНТИЧНА на fresh плана (_staged_pattern_owner). fresh/offcut патерните
        са взаимно изключващи се (source_offcut_lot_id gate) → без double-count.
        Връща {product: {lot: meters}}.
        """
        self.ensure_one()
        opt = self.staged_cutting_optimization_id
        if not opt or opt.state != "done":
            return {}
        self_ids = set(self.ids)
        plan = {}
        for pattern in opt.pattern_ids.filtered(
                lambda p: p.source_offcut_lot_id and p.bar_product_id):
            if self._staged_pattern_owner(pattern) not in self_ids:
                continue
            product = pattern.bar_product_id
            lot = pattern.source_offcut_lot_id
            meters = pattern.usage_count * pattern.bar_capacity_mm / 1000.0
            by_lot = plan.setdefault(product, {})
            by_lot[lot] = by_lot.get(lot, 0.0) + meters
        return plan

    def _staged_offcut_picks(self, offcut_plan, stock_loc, pbm, pg, pbm_type,
                             attach_to=None):
        """Старият остатък пътува с PC, като цял прът (№93, Любо ТГ 167875).

        ⚓ „За стария остатък не би трябвало да има разлика от цял прът":
        прът, рязан от стар остатък („4640" в Remnant / Offcut), влиза в
        буфера със СЪЩИЯ PC като целите пръти, а МО-то го изписва оттам —
        4,64 − 1,64 = 3,00; новият остатък („1640") се ражда в буфера и се
        връща с трансфера „Remnants <разкрой>".

        По едно движение на (продукт, стар остатък): WH/Stock → Pre-Production,
        форсиран лот = старият остатък, количество = метрите на pattern-ите
        му (`_staged_offcut_plan`, собственикът на pattern-а го носи — сборът
        по партидата е точно разкроят). Редът се резервира САМО от
        Remnant / Offcut и САМО с този лот (`stock.move._staged_assign_pc`).

        📍 Движението тръгва от WH/Stock (като пикинга), когато остатъчната
        локация е под него (ADR-0051); иначе — от самата остатъчна локация.

        `attach_to` — движение на PC на същото МО: старият остатък влиза в
        НЕГОВИЯ пикинг (един PC, два източника). Без такова — пикинг се ражда
        по правилата (`_assign_picking`), а сливането на партидата го събира.

        ⛔ Заменя крака Offcut → Production (`_staged_offcut_consumptions`,
        до 18.0.2.23.0): той изписваше стария остатък направо от остатъчната
        локация, покрай буфера. Заварените крака остават и се четат от
        плъгина, както досега; нови не се раждат.
        """
        self.ensure_one()
        Move = self.env["stock.move"]
        if not offcut_plan or "forced_lot_ids" not in Move._fields:
            return Move
        off = self._staged_offcut_location()
        if not off:
            return Move
        src = stock_loc if (off.parent_path or "").startswith(
            stock_loc.parent_path or "/-/") else off
        picks = Move
        for product, by_lot in offcut_plan.items():
            for lot, meters in by_lot.items():
                if meters <= 0.0 or not lot:
                    continue
                # 19: stock.move няма `name` — етикетът „МО — лот" отпада,
                # произходът (`origin`) носи МО-то, лотът е форсиран по-долу.
                picks |= Move.create({
                    "product_id": product.id,
                    "product_uom": product.uom_id.id,
                    "product_uom_qty": meters,
                    "location_id": src.id,
                    "location_dest_id": pbm.id,
                    "procure_method": "make_to_stock",
                    # 19: procurement.group отпадна — групирането на
                    # пикинга е по stock.reference (препратките на МО-то).
                    "reference_ids": [(6, 0, pg.ids if pg else [])],
                    "production_group_id": self.production_group_id.id,
                    "picking_type_id": (pbm_type.id if pbm_type
                                        else self.picking_type_id.id),
                    "company_id": self.company_id.id,
                    "origin": self.name,
                    "forced_lot_ids": [(6, 0, lot.ids)],
                    "staged_offcut_src_lot_id": lot.id,
                    "staged_offcut_production_id": self.id,
                    "state": "draft",
                })
        if not picks:
            return picks
        # Като пиковете на целите пръти: потвърждение без снабдяване, после
        # пикингът — чуждият (на целите пръти) или по правилата.
        picks.write({"state": "confirmed"})
        picking = attach_to.picking_id if attach_to else False
        if picking:
            picks.write({"picking_id": picking.id})
        else:
            picks._assign_picking()
        picks._action_assign()
        return picks

    def _staged_create_offcut_byproducts(self):
        """Стъпка 7 (Whole-bar B credit-back): offcut остатъкът → by-product
        move на move_finished_ids (Production→Remnant/Offcut), forced към НОВ
        is_offcut лот. Стойността се сетва през cost_share в _cal_price → offcut
        намалява СЕБЕСТОЙНОСТТА на готовия продукт СТРОГО FIFO, ДИРЕКТНО (не
        after-super inventory gain). НЕ вика _create_offcut_lots (механизъм (a)
        = inventory adjustment = DOUBLE-VALUE). Owner attribution → само owner-MO
        ражда offcut (нула двойно кредитиране cross-MO). Спазва offcut_keep_cap.
        """
        self.ensure_one()
        Move = self.env["stock.move"]
        # ИДЕМПОТЕНТНОСТ: повторен вход (consumption/backorder wizard re-entry) →
        # не дублирай by-products/лотове.
        if self.move_byproduct_ids.filtered("is_staged_offcut"):
            return Move
        opt = self.staged_cutting_optimization_id
        if not opt or opt.state != "done":
            return Move
        # ⛔ КРЕДИТ-БЕКЪТ СЕ ГАСИ (дума на Росен, 09.09: „спираме и двата,
        # минаваме изцяло на подход 2"; дума на Любо, 08.09: „твърдо не минаваме
        # през бай продукти").
        #
        # Тук прътът се изписва ЦЯЛ на поръчката, а остатъкът се връща като
        # страничен продукт и взима стойността си през `cost_share` от
        # СЕБЕСТОЙНОСТТА НА ПОРЪЧКАТА — вместо от цената, на която прътът е
        # купен. Точно това Любо отхвърли принципно още на 23.08.
        #
        # 🔑 Защо превключвател, а не изтриване — по същата причина, по която
        # ядрото пази режима `inventory`: инсталация без подателя на подход 2
        # би останала без НИКАКЪВ механизъм за остатъци и би ги хвърляла в
        # скрап мълчешком. Режимът се чете МЕКО: няма ли го полето, пътят не
        # тръгва — гасенето е по подразбиране, не раждането.
        if getattr(opt, "offcut_birth_mode", False) != "byproduct":
            return Move
        if "is_staged_offcut" not in Move._fields \
                or "forced_lot_ids" not in Move._fields:
            return Move
        # Именуването на остатъка живее в mrp_cutting_optimization (ЕДНО
        # определение за трите викача). Липсва ли то, липсват и `is_offcut` /
        # `offcut_length_mm` по-долу ⇒ пътят не тръгва, вместо да именува сам.
        if not hasattr(self.env["stock.lot"], "_create_offcut_lot"):
            return Move
        adapter = self.env.get("cutting.source.adapter.mrp_production")
        if adapter is None:
            return Move
        offcut_loc = adapter._offcut_location()
        prod_loc = self.production_location_id
        Lot = self.env["stock.lot"]
        self_ids = set(self.ids)
        cap = opt.offcut_keep_cap
        legs = Move
        for pattern in opt.pattern_ids.filtered(
                lambda p: p.disposition == "offcut" and p.remnant_length > 0
                and p.bar_product_id):
            if self._staged_pattern_owner(pattern) not in self_ids:
                continue
            product = pattern.bar_product_id
            # Количеството и полето на лота идват от ЕДНО число — дължината,
            # която складът може да държи. Инак движението носи 1.814 м, а
            # лотът твърди 1810 мм, и инвариантът „лотът е цяло число по своята
            # дължина" пада от само себе си (виж 49206ae, 23.08).
            held_mm = Lot._offcut_length_from_qty(product, pattern.remnant_length)
            meters = held_mm / 1000.0
            for bar_num in range(pattern.usage_count):
                # №91 (опасност ⑤): таванът е в ПАРЧЕТА — лотът на остатъка е
                # общ по дължина (ADR-0049), броят на лотовете вече не казва
                # колко парчета лежат. Ядро без броенето — по лотове, както
                # досега.
                if hasattr(Lot, "_offcut_piece_count"):
                    held_pieces = Lot._offcut_piece_count(product)
                else:
                    held_pieces = Lot.search_count([
                        ("product_id", "=", product.id),
                        ("is_offcut", "=", True)])
                if cap and held_pieces >= cap:
                    break   # cap достигнат → остатъкът е скрап (без by-product)
                lot = Lot._create_offcut_lot({
                    "product_id": product.id,
                    "company_id": self.company_id.id,
                    "mrp_cutting_pattern_id": pattern.id,
                    "is_offcut": True,
                    "offcut_length_mm": held_mm,
                    "ref": "Offcut (B credit-back) from %s / %s" % (
                        pattern.name, self.name),
                }, held_mm)
                leg = Move.create({
                    # 19: stock.move вече няма `name` — произходът носи МО-то.
                    "origin": self.name,
                    "product_id": product.id,
                    "product_uom": product.uom_id.id,
                    "product_uom_qty": meters,
                    "quantity": meters,
                    "location_id": prod_loc.id,
                    "location_dest_id": offcut_loc.id,
                    "production_id": self.id,       # → move_finished_ids link
                    "reference_ids": [(6, 0, self.reference_ids.ids)],
                    "production_group_id": self.production_group_id.id,
                    "company_id": self.company_id.id,
                    "picking_type_id": self.picking_type_id.id,
                    "byproduct_id": False,          # additional → move_byproduct_ids
                    "cost_share": 0.0,              # placeholder; истинската в _cal_price
                    "is_staged_offcut": True,
                    "forced_lot_ids": [(6, 0, lot.ids)],
                    "state": "draft",
                })
                leg.picked = True                   # by-product = произведен
                legs |= leg
        if legs:
            legs._action_confirm(merge=False)
            legs._staged_pin_offcut_lot()
        return legs

    # ── №93: остатъкът се ражда при PfP, лотът се сменя при кацането ─────
    #
    # ⚓ РЕШЕНИЕТО (Любо, ТГ 167821/167822/167824/167825; Росен, 29.09 —
    # „вариант А, логиката е като инвентаризация"):
    #   ① при PfP — ЕДИН трансфер „Remnants <разкрой>" на целия разкрой:
    #      Pre-Production → Remnant/Offcut, по едно движение на остатък, лот =
    #      дължината („4630"). Чака.
    #   ② щом прътите кацнат в Pre-Production (PC валидиран) — лотът на
    #      остатъка се сменя там: 6500 → 4630 през `stock.lot._relabel`
    #      (модул `stock_lot_relabel`: две движения, равна стойност). После
    #      трансферът резервира ТОЧНО 4630 и става „Готов".
    #   ③ „Produce" изписва своя дял − остатъка (плъгинът) и НЕ ражда нищо.
    #   ④ трансфера валидира човек, когато парчето е на рафта.
    #   ⑤ прът от СТАР остатък — ТОЧНО като цял прът (Любо, ТГ 167875,
    #      18.0.2.24.0): PC го носи Remnant/Offcut → Pre-Production („4640"),
    #      в буфера 4640 → 1640, „1640" се връща със същия трансфер, МО-то
    #      изписва 4,64 − 1,64 = 3,00 от буфера. Без смяна на място и без крак.
    #
    # 🔴 ЗАЩО НЕ ПРИ „PRODUCE" (18.0.2.21–22): раждането там беше по един
    # трансфер на МО и смяната на лота ставаше направо в квантите — без
    # движение и без слой. Лотът „изчезваше" и „се появяваше" без следа.

    def _cutting_remnant_born_at_produce(self, optimization):
        """Куката на плъгина (cutting_plugin_mrp_production 18.0.1.52.0):
        остатъците на този разкрой ги ражда ТОЗИ модул ⇒ подателят на плъгина
        (`action_move_remnants_to_offcut`, и през „Generate Lots") мълчи.

        📌 Името е историческо — от 18.0.2.23.0 раждането е при PfP, не при
        „Produce". Смисълът на куката е „друг модул ражда остатъка", тъй че
        името се пази, за да не се разминат двете страни (модулите не зависят
        един от друг и се обновяват поотделно).

        ⚠️ Редът в MRO не е гарантиран — затова и двете страни питат
        `super()`, ако го има, вместо да разчитат коя е отгоре.
        """
        self.ensure_one()
        parent = getattr(super(), "_cutting_remnant_born_at_produce", None)
        if parent and parent(optimization):
            return True
        return bool(
            optimization
            and self.staged_cutting_optimization_id == optimization
            and getattr(optimization, "offcut_birth_mode", False) == "transfer")

    def _staged_remnant_runs(self):
        """Разкроите на поръчките, чиито остатъци ражда този модул."""
        return self.mapped("staged_cutting_optimization_id").filtered(
            lambda o: o.state == "done"
            and getattr(o, "offcut_birth_mode", False) == "transfer"
            and hasattr(o, "_remnant_bars") and hasattr(o, "_remnant_lot"))

    @api.model
    def _staged_offcut_location(self):
        # ⚠️ БЕЗ резерва към склада: помощникът на адаптера пада към WH/Stock,
        # а тогава всеки остатък би кацнал обратно при целите пръти.
        return self.env.ref(
            "cutting_plugin_mrp_production.stock_location_offcut",
            raise_if_not_found=False)

    @api.model
    def _staged_run_productions(self, opt):
        """Поръчките на разкроя — и тези по прътите му."""
        Bar = self.env.get("mrp.cutting.bar")
        mos = opt.production_ids
        if Bar is not None:
            mos |= Bar.search([("optimization_id", "=", opt.id)]
                              ).line_ids.production_id
        return mos

    def _staged_birth_remnants_at_pfp(self):
        """PfP: ЕДИН трансфер на остатъците за всеки разкрой на партидата.

        🔑 По едно движение на остатък от ЦЕЛИЯ разкрой (всички МО), в количество
        ТОЧНО `offcut_new` на плъгина: изборът на прътите, количеството
        (надолу до стъпката на мярката) и лотът идват от ЕДНОТО правило
        (`opt._remnant_bars()` + `opt._remnant_lot()`). Движението носи
        лота-източник (`staged_remnant_src_lot_id`, „6500") и лота-цел
        (`staged_remnant_lot_id`, „4630").

        ⏳ Трансферът се ражда ЧАКАЩ, без резервация: в буфера още няма нито
        прът, нито „4630". Лотът се сменя, когато прътите кацнат
        (`_staged_relabel_remnants`), и чак тогава трансферът резервира.

        📍 Прът от СТАР остатък („4640"): като цял прът (Любо, ТГ 167875) —
        PC го носи от Remnant / Offcut в буфера, там лотът на новия остатък
        се сменя 4640 → 1640 и „1640" се връща със СЪЩИЯ трансфер.
        Смяната на място в Remnant / Offcut (до 18.0.2.23.0) отпада; прът,
        чийто лот вече е сменен така (заварени поръчки), се прескача.

        Идемпотентно: прът с живо движение (или вече сменен лот) се прескача.
        """
        Move = self.env["stock.move"]
        born = Move
        offcut_loc = self._staged_offcut_location()
        for opt in self._staged_remnant_runs():
            mos = self.filtered(
                lambda p: p.staged_cutting_optimization_id == opt).sorted("id")
            anchor = mos[:1]
            buffer = anchor.location_src_id
            if not offcut_loc or not buffer:
                opt.message_post(body=_(
                    "The remnants of cutting run %(run)s were not planned: the "
                    "remnant location or the component location of %(mo)s is "
                    "missing.", run=opt.display_name, mo=anchor.display_name))
                continue
            bars = opt._remnant_bars()
            live = Move.search([
                ("staged_remnant_bar_ref", "in", [b[0].id for b in bars]),
                ("staged_remnant_lot_id", "!=", False),
                ("state", "!=", "cancel"),
            ])
            planned = set(live.mapped("staged_remnant_bar_ref"))
            moves = Move
            skipped = []
            for bar, qty, src_lot, _kind in bars:
                if bar.id in planned:
                    continue
                # Заварено (до 18.0.2.23.0): стар остатък, сменен на място ⇒
                # остатъкът му вече носи своя лот и лежи в Remnant / Offcut.
                if self._staged_bar_relabel_net(bar.id) > 0:
                    continue
                product = bar.pattern_id.bar_product_id
                if not src_lot:
                    skipped.append((bar, _("the source bar lot is unknown")))
                    continue
                new_lot = opt._remnant_lot(product, qty, anchor.company_id)
                # 19: stock.move няма `name` — етикетът „pattern — лот"
                # отпада; произходът е „Remnants <разкрой>", лотът е в
                # `staged_remnant_lot_id`.
                moves |= Move.create({
                    "product_id": product.id,
                    "product_uom": product.uom_id.id,
                    "product_uom_qty": qty,
                    "location_id": buffer.id,
                    "location_dest_id": offcut_loc.id,
                    "company_id": anchor.company_id.id,
                    "origin": _("Remnants %s", opt.name),
                    "staged_remnant_bar_ref": bar.id,
                    "staged_remnant_lot_id": new_lot.id,
                    "staged_remnant_src_lot_id": src_lot.id,
                    "procure_method": "make_to_stock",
                })
            if moves:
                anchor._staged_remnant_picking(moves, buffer, offcut_loc, opt)
                born |= moves
            anchor._staged_note_remnants(opt, skipped)
            # Прътите може вече да са в буфера (пикът отменен — буферът
            # покрива всичко): тогава лотът се сменя веднага.
            mos._staged_relabel_remnants(opt)
        return born

    def _staged_remnant_picking(self, moves, src, offcut_loc, opt):
        """ЕДИН вътрешен трансфер „Remnants <разкрой>", вързан за разкроя.

        Движенията се потвърждават без резервация — резервира ги
        `stock.move._staged_assign_remnant`, и то само след смяната на лота."""
        self.ensure_one()
        ptype = self.picking_type_id.warehouse_id.int_type_id or \
            self.env["stock.picking.type"].search([
                ("code", "=", "internal"),
                ("company_id", "in", (self.company_id.id, False))], limit=1)
        vals = {
            "picking_type_id": ptype.id,
            "location_id": src.id,
            "location_dest_id": offcut_loc.id,
            "origin": _("Remnants %s", opt.name),
            "company_id": self.company_id.id,
        }
        if "cutting_optimization_id" in self.env["stock.picking"]._fields:
            vals["cutting_optimization_id"] = opt.id
        picking = self.env["stock.picking"].create(vals)
        moves.write({"picking_id": picking.id})
        moves._action_confirm(merge=False)
        return picking

    def _staged_run_bars_pending(self, opt):
        """Пиковете на прътите за разкроя, които още НЕ са кацнали.

        🔑 Смяната на лота ЧАКА ЦЕЛИЯ PC (решение за частичния, 29.09):
        остатъкът е сметнат върху целия разкрой, а при частично кацане не
        се знае кои пръти са дошли. Сменен рано, лотът би взел метри, които
        консумацията очаква, и тя би останала непокрита. С backorder —
        чака и backorder-а; без backorder (останалото отказано) PC е
        приключен и смяната тръгва с каквото е кацнало (липсващото се казва).

        Пиковете се намират по следата (`staged_pick_move_id`, `move_orig_ids`
        отпреди ④), по връзката на пикинга с разкроя и по backorder-ите им —
        backorder-ът не наследява нито следата, нито `cutting_optimization_id`.
        ⚠️ Само продуктите с остатък: стъклото и обковът (MTO, идват на монтаж)
        не бива да задържат смяната.
        """
        Move = self.env["stock.move"]
        Picking = self.env["stock.picking"]
        products = self.env["product.product"].union(
            *[b[0].pattern_id.bar_product_id for b in opt._remnant_bars()])
        if not products:
            return Move
        run = self._staged_run_productions(opt)
        raw = run.move_raw_ids.filtered(lambda m: m.product_id in products)
        picks = (raw.staged_pick_move_id | raw.move_orig_ids).filtered(
            lambda m: m.product_id in products)
        # №93: и старите остатъци в PC — лотът на новия остатък („1640") се
        # сменя, щом кацне и стария („4640").
        picks |= Move.search([("staged_offcut_production_id", "in", run.ids)])
        pickings = picks.picking_id
        if "cutting_optimization_id" in Picking._fields:
            pickings |= Picking.search([("cutting_optimization_id", "=", opt.id)])
        todo = pickings
        while todo:
            todo = todo.backorder_ids - pickings
            pickings |= todo
        return (picks | pickings.move_ids).filtered(
            lambda m: m.product_id in products
            and m.state not in ("done", "cancel")
            and not m.staged_remnant_lot_id)

    def _staged_relabel_remnants(self, opt):
        """Прътите кацнаха ⇒ лотът на всеки остатък се сменя В БУФЕРА.

        За всяко чакащо движение на трансфера: `stock.lot._relabel` 6500 →
        4630 за количеството на остатъка, там, където лежи свободният лот на
        пръта (буферът или негово дете — НЕ остатъчната локация, макар да е
        дете на буфера). После `_action_assign` резервира ТОЧНО 4630 ⇒ „Готов".

        ⛔ Не стига ли свободният лот на пръта — бележка в чатъра на разкроя и
        в лога; другите остатъци продължават. ⚠️ Празни сметки на „Lot
        Relabel" при автоматична оценка НЕ се преглъщат — грешката на
        `_relabel` спира валидирането: конфигурацията липсва, не материалът.
        """
        Move = self.env["stock.move"]
        if self._staged_run_bars_pending(opt):
            return Move
        Bar = self.env["mrp.cutting.bar"]
        bar_ids = [b[0].id for b in opt._remnant_bars()]
        waiting = Move.search([
            ("staged_remnant_bar_ref", "in", bar_ids),
            ("staged_remnant_lot_id", "!=", False),
            ("staged_remnant_src_lot_id", "!=", False),
            ("state", "not in", ("done", "cancel")),
        ], order="id")
        if not waiting:
            return Move
        anchor = self.sorted("id")[:1] or self._staged_run_productions(
            opt).sorted("id")[:1]
        skipped = []
        relabelled = Move
        for move in waiting:
            if self._staged_bar_relabel_net(move.staged_remnant_bar_ref) > 0:
                continue
            bar = Bar.browse(move.staged_remnant_bar_ref).exists()
            relabelled |= anchor._staged_relabel_one(
                opt, bar, move.product_uom_qty, move.staged_remnant_src_lot_id,
                move.staged_remnant_lot_id, move.location_id, skipped)
        waiting._action_assign()
        anchor._staged_note_remnants(opt, skipped)
        return relabelled

    def _staged_relabel_one(self, opt, bar, qty, src_lot, dst_lot, root,
                            skipped, offcut_side=False, undo=False):
        """Една смяна на лота за един прът, със следа към него.

        Мястото е първата локация под `root` (самата `root` първо), където
        свободният `src_lot` стига за цялото количество. Без остатъчната
        локация, освен ако `offcut_side` — само за обратната смяна на заварен
        стар остатък, сменен на място до 18.0.2.23.0 (Undo)."""
        Move = self.env["stock.move"]
        product = src_lot.product_id
        location, free = self._staged_relabel_location(
            product, src_lot, qty, root, offcut_side)
        if not location:
            skipped.append((bar, _(
                "only %(free)s of lot %(lot)s is free in %(loc)s, "
                "%(qty)s needed",
                free=free, lot=src_lot.name, loc=root.display_name, qty=qty)))
            return Move
        reference = "%s · %s: %s → %s" % (
            opt.name, bar.pattern_id.name if bar else "?", src_lot.name,
            dst_lot.name)
        pair = self.env["stock.lot"]._relabel(
            product, qty, location, src_lot, dst_lot, reference)
        pair.write({"staged_relabel_bar_ref": bar.id if bar else 0,
                    "staged_relabel_undo": undo})
        return pair

    @api.model
    def _staged_relabel_location(self, product, lot, qty, root, offcut_side):
        """(локация, свободно общо) — къде `lot` стига свободен за `qty`."""
        Quant = self.env["stock.quant"]
        off = self._staged_offcut_location()
        quants = Quant.search([
            ("product_id", "=", product.id),
            ("lot_id", "=", lot.id),
            ("location_id", "child_of", root.id),
            ("location_id.usage", "=", "internal"),
            ("quantity", ">", 0),
        ], order="in_date, id")
        if off and not offcut_side:
            quants = quants.filtered(
                lambda q: not (q.location_id.parent_path or "").startswith(
                    off.parent_path or "/-/"))
        locations = quants.location_id.sorted(lambda l: l != root)
        rounding = product.uom_id.rounding
        total = 0.0
        for location in locations:
            free = Quant._get_available_quantity(
                product, location, lot_id=lot, strict=True)
            total += free
            if float_compare(free, qty, precision_rounding=rounding) >= 0:
                return location, free
        return self.env["stock.location"], total

    @api.model
    def _staged_bar_relabel_net(self, bar_id):
        """Колко пъти е сменен лотът на остатъка на този прът, нето от
        обратните смени (Undo). >0 ⇒ остатъкът носи своя лот."""
        outs = self.env["stock.move"].search([
            ("staged_relabel_bar_ref", "=", bar_id),
            ("lot_relabel_role", "=", "out"),
            ("state", "=", "done"),
        ])
        back = outs.filtered("staged_relabel_undo")
        return len(outs - back) - len(back)

    def _staged_note_remnants(self, opt, skipped):
        """Отказът НЕ спира нищо, но и НЕ мълчи — чатърът на разкроя и логът."""
        if not skipped:
            return
        _logger.warning(
            "Остатъци на %s: лотът не е сменен — %s", opt.display_name,
            "; ".join("%s: %s" % (b.display_name if b else "?", why)
                      for b, why in skipped[:10]))
        opt.message_post(body=_(
            "Some remnants of cutting run %(run)s did not get their own lot "
            "and their transfer stays waiting: %(list)s",
            run=opt.display_name,
            list="; ".join("%s: %s" % (b.display_name if b else "?", why)
                           for b, why in skipped)))

    def _staged_undo_remnants(self):
        """Undo Preparation: трансферът на остатъците се отказва, а сменените
        лотове се връщат обратно (4630 → 6500) — пак през `_relabel`, със
        следа и равна стойност.

        Засегнати са прътите с парче на отменяните поръчки. ⛔ Валидиран
        трансфер на остатък значи, че прътите вече са нарязани (Любо, 23.08)
        — тогава отказ: подготовката не може да се върне.
        """
        Move = self.env["stock.move"]
        Bar = self.env.get("mrp.cutting.bar")
        if Bar is None:
            return Move
        undone = Move
        for opt in self._staged_remnant_runs():
            mos = self.filtered(lambda p: p.staged_cutting_optimization_id == opt)
            bars = Bar.search([("optimization_id", "=", opt.id)]).filtered(
                lambda b: b.line_ids.production_id & mos)
            if not bars:
                continue
            moves = Move.search([
                ("staged_remnant_bar_ref", "in", bars.ids),
                ("staged_remnant_lot_id", "!=", False),
                ("state", "!=", "cancel"),
            ])
            done = moves.filtered(lambda m: m.state == "done")
            if done:
                raise UserError(_(
                    "Cannot undo the preparation of %(mos)s: the remnant "
                    "transfer %(picks)s is already validated, so the bars are "
                    "already cut.",
                    mos=", ".join(mos.mapped("name")),
                    picks=", ".join(done.picking_id.mapped("name"))))
            moves._action_cancel()
            skipped = []
            reversed_pairs = Move
            off = self._staged_offcut_location()
            for bar in bars:
                if self._staged_bar_relabel_net(bar.id) <= 0:
                    continue
                fwd = Move.search([
                    ("staged_relabel_bar_ref", "=", bar.id),
                    ("lot_relabel_role", "=", "out"),
                    ("staged_relabel_undo", "=", False),
                    ("state", "=", "done"),
                ], order="id desc", limit=1)
                back_in = fwd.lot_relabel_pair_id
                where = back_in.location_dest_id
                # Обратно там, където е станала смяната — и само там: в буфера
                # не се бърка „4630" от остатъчната локация (чужди, валидирани).
                in_off = bool(off) and (where.parent_path or "").startswith(
                    off.parent_path or "/-/")
                reversed_pairs |= mos[:1]._staged_relabel_one(
                    opt, bar, back_in.product_uom_qty,
                    fwd.lot_relabel_dst_lot_id, fwd.lot_relabel_src_lot_id,
                    where, skipped, offcut_side=in_off, undo=True)
            mos[:1]._staged_note_remnants(opt, skipped)
            opt.message_post(body=_(
                "Preparation undone for %(mos)s: %(moves)s remnant move(s) "
                "cancelled, %(relabels)s lot relabel(s) reversed.",
                mos=", ".join(mos.mapped("name")), moves=len(moves),
                relabels=len(reversed_pairs) // 2))
            undone |= reversed_pairs
        return undone

    def _cal_price(self, consumed_moves):
        """Whole-bar B credit-back (Любо 157140): offcut by-product move-овете
        (is_staged_offcut) абсорбират ТОЧНО FIFO стойността на остатъчната
        дължина → намаляват СЕБЕСТОЙНОСТТА на готовия продукт СТРОГО FIFO, ПРЕДИ
        core да раздели. cost_share се смята ТУК (total_cost и стойностите на
        консумационните движения съществуват едва сега). stock.move.cost_share=digits=0 → пълна
        прецизност (offcut е additional move, не bom.byproduct digits=(5,2)).
        """
        self.ensure_one()
        # 19: stock.valuation.layer отпадна — стойността живее в stock.move.value
        # (модул stock_account, положителна величина за консумацията; ядреният
        # mrp_account._cal_price сумира `move.value` директно). Без
        # stock_account полето го няма ⇒ пътят не тръгва (меко, както в 18 без
        # SVL).
        if "value" not in self.env["stock.move"]._fields:
            return super()._cal_price(consumed_moves)
        offcut_moves = self.move_byproduct_ids.filtered(
            lambda m: m.is_staged_offcut and m.state not in ("done", "cancel")
            and m.quantity > 0)
        finished_moves = self.move_finished_ids.filtered(
            lambda x: x.product_id == self.product_id
            and x.state not in ("done", "cancel") and x.quantity > 0)
        if offcut_moves and consumed_moves and finished_moves:
            # total_cost — РЕПЛИКА едно-към-едно на mrp_account._cal_price (19):
            # готовите движения могат да са няколко, количеството е сумата им.
            work_center_cost = sum(
                wo._cal_cost() for wo in self.workorder_ids)
            quantity = sum(
                m.product_uom._compute_quantity(m.quantity, m.product_id.uom_id)
                for m in finished_moves)
            extra_cost = self.extra_cost * quantity
            total_cost = (sum(consumed_moves.sudo().mapped("value"))
                          + work_center_cost + extra_cost)
            if float_compare(total_cost, 0.0, precision_digits=2) > 0:
                for off in offcut_moves:
                    bar = off.product_id
                    cons = consumed_moves.filtered(
                        lambda m: m.product_id == bar)
                    cons_val = sum(cons.sudo().mapped("value"))
                    cons_qty = sum(
                        m.product_uom._compute_quantity(
                            m.quantity, m.product_id.uom_id) for m in cons)
                    if cons_qty <= 0 or cons_val <= 0:
                        off.cost_share = 0.0
                        continue
                    unit_cost = cons_val / cons_qty          # FIFO цена/метър
                    off_qty = off.product_uom._compute_quantity(
                        off.quantity, off.product_id.uom_id)  # остатък, метри
                    offcut_value = off_qty * unit_cost
                    off.cost_share = min(
                        offcut_value / total_cost * 100.0, 100.0)
        return super()._cal_price(consumed_moves)

    def _staged_guard_pre_production(self):
        """Produce гард (B+A): блокира Produce, докато staged Pre-Production
        bar-консумациите не са РЕЗЕРВИРАНИ (`assigned`) — т.е. материалът реално
        е в буфера (whole-bar трансферът е валидиран).

        Скоуп: САМО режещи/бар входове (продуктите с cut.piece на това MO —
        вкл. РЪЧНИ pieces). Обков/стъкло/по-късните операции са ИЗВЪН проверката
        (идват на монтаж) — adversarна верификация: старият само-стъкло филтър
        блокираше и обков, чупейки Phase-2 замисъла „режи барове сега, обков
        после". „Покрито изцяло от буфера" случаят минава (легът е assigned).
        Съобщението (A) именува висящите Stock→Pre-Production трансфери.
        """
        self.ensure_one()
        wh = self._staged_warehouse()
        pbm = wh.pbm_loc_id if wh else False
        if not pbm:
            return
        # Режещите/бар продукти = тези с cut.piece на MO-то (instance, вкл. ръчни
        # — не само BoM-темплейт). Само техните pbm-леги охраняваме.
        bar_products = self.cutting_piece_ids.mapped("product_id")
        if not bar_products:
            return
        legs = self.move_raw_ids.filtered(
            lambda m: m.location_id == pbm
            and m.state not in ("done", "cancel")
            and m.product_id in bar_products)
        unreserved = legs.filtered(lambda m: m.state != "assigned")
        if not unreserved:
            return
        # A: висящите upstream трансфери (M: Stock→Pre-Prod) за actionable текст.
        pending = unreserved.move_orig_ids.filtered(
            lambda m: m.location_dest_id == pbm
            and m.picking_id and m.picking_id.state not in ("done", "cancel")
        ).picking_id
        names = ", ".join(pending.mapped("name")) or _("the staging transfer")
        raise UserError(_(
            "Cannot produce %(mo)s — its components are not yet in "
            "Pre-Production (reservation missing). Validate the staging "
            "transfer first: %(picks)s.\n\nNot reserved: %(prods)s",
            mo=self.name, picks=names,
            prods=", ".join(unreserved.mapped("product_id.display_name")),
        ))

    # ── Action: prepare for production (preparation → confirmed) ────────
    # Release-to-floor button. Сетва staged_released=True (спира deferral-а в
    # stock.move._adjust_procure_method), после re-confirm-ва отложените
    # (non-lot-tracked) raw moves → pull rule ражда вътрешните Стока→
    # Pre-Production picks ЕДВА сега. Lot-tracked moves вече са materialized
    # на Confirm и не се пипат. Накрая flip към 'confirmed' → unlock progress.

    def action_prepare_production(self):
        """„Подготви за производство“ — веднага фонова задача, без прозорец.

        ADR-0098 (Любо, 21.10, TG 173278): „натискането на ПфП трябва да
        стартира фоновата задача, не старта (старта е евентуално отделна
        фонова задача)“. Прозорецът „Да — старт / Не — само подготви“ (№116)
        отпада: пробният „View Cutting“ в него заместваше прозореца и нямаше
        връщане. Разкроят се гледа след задачата — истинският, от МО-то.
        Стартът е отделен бутон (`action_staged_start`).
        """
        staged = self.filtered(
            lambda p: p.staged_preparation_enabled
            and p.state == "preparation" and not p.staged_released)
        if not staged:
            raise UserError(_(
                "No staged MO in 'Preparation' to prepare. (Already released "
                "MOs cannot be re-staged.)"))
        staged._staged_prep_check_not_running()
        staged._staged_prep_check_not_awaiting()
        staged._staged_prep_check_nothing_started()
        staged._staged_prepare_enqueue()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "info",
                "title": _("Preparation started"),
                "message": _("Running in the background for %s. "
                             "You will be notified when it is ready.",
                             ", ".join(staged.mapped("name"))),
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def action_staged_start(self):
        """„Старт на производството“ — отделно от подготовката (ADR-0098).

        Само подготвените (пуснати в цеха) МО-та в „Preparation“: стават
        „In Progress“ и се заключват; непълната резервация остава в чатъра.
        Лека стъпка — без фонова задача.
        """
        ready = self.filtered(
            lambda p: p.state == "preparation" and p.staged_released)
        if not ready:
            raise UserError(_(
                "Nothing to start: only orders that are prepared for "
                "production (released to the floor) can be started."))
        running = ready._staged_prep_running()
        if running:
            raise UserError(_(
                "Preparation is still running in the background for: %s.",
                ", ".join(running.mapped("name"))))
        for production in ready:
            production.state = "progress"
            production.is_locked = True
            production._staged_note_partial_reservation(True)
        return True

    def _staged_note_partial_reservation(self, start):
        """Записва в чатъра, ако МО тръгва в производство с НЕПЪЛНА резервация.

        🔴 Мерено на fulltest (21.08), докладвано от Клаудио:
          WH/MO/00137 · сесия 63 · Frame 70x62 липсват 3.04 · sash 70x75 липсват 2.17
          WH/MO/00141 · сесия 64 · Glassbead липсват 0.28 · Frame 70x62 липсват 0.48
        Двете са в `progress`, а движенията им са `partially_available`. Тоест
        разкроят е сметнал плана и МО-тата са тръгнали върху материал, който НЕ
        е целият запазен. Планът казва „режи от този прът", а прътът не е негов.

        🔑 НЕ БЛОКИРА нарочно. Човекът може да иска да почне с наличното
        — това е негово право. Но дотук нямаше НИКАКВА следа: ни лог, ни
        съобщение, а `Component Status` показва „Available", защото стъпва на
        `forecast_availability`, който брои и незарезервираните трохи. От
        списъка беше НЕВЪЗМОЖНО да се различи кое МО има целия материал.

        ⇒ Затова следата отива в чатъра на самото МО, където остава завинаги и
        се вижда от човека, който ще произвежда.
        """
        if not start:
            return
        for production in self:
            short = production.move_raw_ids.filtered(
                lambda m: m.state == "partially_available")
            if not short:
                continue
            lines = "<br/>".join(
                "&#8226; %s — needs %.2f, reserved %.2f, <b>short %.2f</b>" % (
                    m.product_id.display_name, m.product_uom_qty,
                    m.quantity or 0.0,
                    m.product_uom_qty - (m.quantity or 0.0))
                for m in short)
            # ⚠️ Markup — инак `message_post` ескейпва HTML-а и в чатъра се
            # виждат самите тагове (мерено: body почваше с „&lt;p&gt;&lt;b&gt;").
            production.message_post(
                body=Markup(
                    "<p><b>%s</b></p><p>%s</p><p>%s</p>"
                ) % (
                    _("Started with incomplete reservation."),
                    Markup(lines),
                    _("The cutting plan assigns bars that are not fully "
                      "reserved for this order. Component Status may still "
                      "read \"Available\" - it counts forecast, not "
                      "reservation."),
                ),
                subject=_("Incomplete reservation at start"))
            _logger.warning(
                "Staged: %s тръгва в производство с НЕПЪЛНА резервация — %s",
                production.name,
                "; ".join("%s липсват %.2f" % (
                    m.product_id.display_name,
                    m.product_uom_qty - (m.quantity or 0.0)) for m in short))

    def _staged_cancel_is_whole_bar_resize(self, move):
        """Cancel-нато от whole-bar resize ли е — или наистина отменен материал?

        🔑 РАЗЛИКАТА, измерена на fulltest (03.09) върху `WH/MO/00259`:
        движение 6926 (Sash DZ 45x94, 26.60 м) е `cancel`, но материалът НЕ е
        отменен — **заменен** е. 18 от 20-те парчета на това МО се режат от
        СПОДЕЛЕНИ пръти (P178 ×62, P180 ×16), начислени на другите МО по
        whole-bar правилото; на 00259 остава само остатъкът. Материалът е
        консумиран, само че през МО 264/265/322/323/324.

        ⇒ Признакът е, че парчетата за ТОЗИ продукт стоят в ШАРКИ: щом
        оптимизацията ги е разпределила по пръти, материалът е планиран и
        платен някъде — просто не през това движение.

        ⛔ Гардът остава непокътнат за истинския случай (`WH/MO/00098`, 21.08:
        72 армировки произведени срещу отменени 93.6 м). Там парчета НЯМА —
        армировката е с нула `cutting_piece_ids` — тъй че условието не се
        задейства и отказът си остава.

        📌 Тоест разграничението е между „материалът го няма" и „материалът е
        отчетен другаде". Първото е тихо разминаване с инвентара; второто е
        нормалната работа на разкроя.
        """
        self.ensure_one()
        Piece = self.env.get("mrp.cutting.piece")
        if Piece is None:
            return False
        return bool(Piece.sudo().search_count([
            ("production_id", "=", self.id),
            ("product_id", "=", move.product_id.id),
            ("cutting_pattern_id", "!=", False),
        ]))

    def _staged_guard_cancelled_raw(self):
        """Отказва Produce, когато материал е ОТМЕНЕН, а продуктът се произвежда.

        🔴 РЕАЛЕН СЛУЧАЙ, намерен на fulltest (21.08): `WH/MO/00098`
        (Reinforcement 34 x 23) е `done` с 72 бр готова продукция, а
        единственото му raw движение — `move 3733`, 93.6 м — е `cancel` с
        `quantity = 0`. Тоест 72 армировки са произведени, а материалът е
        отменен, не изразходван. Прътите остават в склада НА ХАРТИЯ, физически
        ги няма, и разминаването е тихо — вижда се чак на инвентаризация.

        ⚠️ ЗАЩО СЪЩЕСТВУВАЩИЯТ ГАРД НЕ ГО ХВАНА, две независими причини:
          ① `_staged_guard_pre_production` излиза на `if not bar_products:
             return`, а армировката има НУЛА `cutting_piece_ids`;
          ② дори да влизаше, филтърът му е `m.state not in ("done",
             "cancel")` ⇒ отменените са ИЗКЛЮЧЕНИ по построение.

        ⇒ Затова е отделен метод, върху ВСИЧКИ raw движения, без стесняване
        по продукт.

        📌 Обхватът е нарочно тесен: само движения, за които рецептата Е
        искала количество (`product_uom_qty > 0`). Компонент, отменен защото
        наистина не е нужен, идва с нула и не вдига нищо.

        🔑 Мерено при вкарването: в цялата база на fulltest има ТОЧНО
        ЕДНО такова движение — това на WH/MO/00098. Гардът не е теоретичен и не
        е шумен.
        """
        self.ensure_one()
        cancelled = self.move_raw_ids.filtered(
            lambda m: m.state == "cancel" and m.product_uom_qty > 0
            and not self._staged_cancel_is_whole_bar_resize(m))
        if not cancelled:
            return
        lines = "\n".join(
            "  · %s — %.2f %s" % (
                m.product_id.display_name, m.product_uom_qty,
                m.product_uom.name or "")
            for m in cancelled)
        raise UserError(_(
            "Cannot produce %(mo)s — material is CANCELLED, not consumed."
            "\n\n%(lines)s\n\n"
            "Producing now would book the finished goods while the material "
            "stays in stock on paper only. Either restore these component "
            "lines, or cancel the order.",
            mo=self.name, lines=lines))

    @api.model
    def _staged_first_picks(self, consumptions, pbm):
        """Пиковете, които пълнят буфера за тези консумации.

        След ④ (10.09) веригата не се закача ⇒ `move_orig_ids` е празно;
        следата е `staged_pick_move_id`. Четат се и двете: заварените вързани
        движения отпреди ④ още съществуват.
        """
        return (consumptions.staged_pick_move_id
                | consumptions.move_orig_ids).filtered(
            lambda m: m.location_dest_id == pbm and m.picking_id
            and m.picking_id.state not in ("done", "cancel"))

    def _compute_picking_ids(self):
        """Поръчката вижда ПфП трансфера и когато редовете ѝ са слети в чужд.

        В 19 ядрото намира трансферите на МО-то само по `production_group_id`
        на движенията. След сливането на ПфП оцелелият ред носи групата на ЕДНА
        поръчка ⇒ останалите губеха трансфера от бутона „Transfers“. Следата
        към ПфП е `staged_pick_move_id` на консумациите — добавяме по нея.
        Без поетапна подготовка следа няма ⇒ поведението е на ядрото.
        """
        super()._compute_picking_ids()
        for order in self:
            extra = (order.move_raw_ids.staged_pick_move_id.picking_id
                     - order.picking_ids)
            if extra:
                order.picking_ids |= extra
                order.delivery_count = len(order.picking_ids)

    @api.model
    def _staged_merge_pc_moves(self, picking):
        """Слива редовете на ПфП трансфера до един на материал (+ лот).

        Ключът `staged_pfp_merge` маха production_group_id, fen_root_lot_id и
        date_deadline от distinct полетата САМО за това сливане (виж
        `stock.move._merge_move_itemgetter`). forced_lot_ids и design_lot_id
        остават ⇒ стъкла с различни лотове не се сливат.

        Сумата по продукт не се променя; следата `staged_pick_move_id` се
        пренасочва към оцелелия ред по-късно (`_staged_repoint_consumptions`).
        Връща броя слети (изтрити) редове.
        """
        live = picking.move_ids.filtered(
            lambda m: m.state not in ("done", "cancel", "draft"))
        if len(live) == len(live.product_id):
            return 0                      # нищо повторено — не пипаме резервацията
        before = len(picking.move_ids)
        picking.do_unreserve()
        picking.move_ids.with_context(staged_pfp_merge=True)._merge_moves()
        picking.action_assign()           # ре-резервация (+ forced_lot fill)
        after = len(picking.move_ids)
        _logger.info(
            "Staged batch: ПфП %s — #724 merge: %d → %d движения "
            "(%d продукта)", picking.name, before, after,
            len(picking.move_ids.product_id))
        return before - after

    @api.model
    def _staged_repoint_consumptions(self, pickings, consumptions):
        """Пренасочва следата на консумациите към живото движение на пика.

        `_merge_moves` трие слетите движения, оразмеряването по плана нулира
        всички освен първото на продукт, а `staged_pick_move_id` е
        `ondelete="set null"` ⇒ консумацията губи пика си и куката в
        `_action_done` не я подсеща при кацане. Кандидат: същият продукт и,
        ако има форсиран лот, общ лот. Връща пренасочените консумации.
        """
        s_lot = "forced_lot_ids" in self.env["stock.move"]._fields
        zhivi = pickings.move_ids.filtered(
            lambda m: m.state not in ("done", "cancel")
            and m.product_uom_qty > 0)
        prenasocheni = self.env["stock.move"]
        for N in consumptions.exists().filtered(
                lambda n: n.state not in ("done", "cancel")):
            pick = N.staged_pick_move_id.exists()
            if pick and pick in zhivi:
                continue
            # №93: движението на стар остатък не е пик за цели пръти — то
            # носи само своя лот (консумация без свои пръти вече го сочи).
            cand = zhivi.filtered(
                lambda m: m.product_id == N.product_id
                and not m.staged_offcut_src_lot_id
                and (not s_lot or not N.forced_lot_ids
                     or m.forced_lot_ids & N.forced_lot_ids))[:1]
            if cand:
                N.staged_pick_move_id = cand.id
                prenasocheni |= N
        return prenasocheni

    def _staged_pfp_scope(self, plan, offcut_plan):
        """Кое движение ПфП води към буфера (#11228).

        Материалът на първата операция (без операция = първата). Изключение —
        прът от разкроя (свежият план или старите остатъци): разкроят е
        сметнат за прътите на МО-то, целите пръти и остатъците пътуват с PC
        към буфера. Прът, сложен на по-късна операция, пак минава през ПфП
        (иначе остатъкът му остава в буфера без консумация, а консумацията —
        от рафта по дробното количество) и това се казва в чатъра.
        """
        self.ensure_one()
        cut_products = set(plan) | set(offcut_plan)
        # Пръти на целия разкрой (Любо 10.12, реален случай 26-003658-1): разкроят е
        # общ за партидата, а планът на МО-то носи само прътите, чийто „собственик“
        # е то (`_staged_pattern_owner`). Прът на по-късна операция в МО, което не е
        # собственик, оставаше на рафта и се изписваше оттам по дробното количество,
        # докато целите пръти отиват в буфера с другото МО.
        opt = self.staged_cutting_optimization_id
        if opt and "bar_product_id" in opt.pattern_ids._fields:
            cut_products |= set(opt.pattern_ids.bar_product_id)

        def in_scope(move):
            return (self._staged_is_first_operation(move)
                    or move.product_id in cut_products)
        return in_scope

    # ── Материалите от рафта — за сведение (Любо, 10.12) ────────────────
    # Материал на по-късна операция не влиза в Pick Components и в проверката
    # за липси (ADR-0186). Отделен артикул, сложен в ЛогиКал на по-късна
    # операция, иначе би излязъл от ПфП тихо. Тук се изрежда — без блок.

    def _staged_shelf_rows(self, in_scope=None):
        """Редовете, които ПфП оставя на рафта: по-късна операция, не прът от
        разкроя, не стъкло (стъклото никога не е в подготвителния трансфер).

        Връща [(ход, статус)] по реда на операциите; статус е
        'available' / 'expected' / 'short' (`stock.move._staged_shelf_status`).
        """
        self.ensure_one()
        if not self.staged_preparation_enabled:
            return []
        if in_scope is None:
            in_scope = self._staged_pfp_scope(
                self._staged_whole_bar_plan(), self._staged_offcut_plan())
        moves = self.move_raw_ids.filtered(
            lambda m: m.state not in ("done", "cancel")
            and not self._staged_is_first_operation(m)
            and not in_scope(m)
            and not self._staged_is_glass(m.product_id))
        moves = moves.sorted(lambda m: (
            m.operation_id.sequence, m.operation_id.id,
            m.product_id.display_name or "", m.id))
        return [(move, move._staged_shelf_status()) for move in moves]

    def _staged_shelf_status_label(self, status):
        return {
            "available": _("Available"),
            "expected": _("Expected (incoming)"),
            "short": _("Not available"),
        }.get(status, status)

    def _staged_shelf_html(self, rows, with_order=True):
        """Таблицата с материалите от рафта — за прозореца и за бележката."""
        if not rows:
            return Markup("")
        head = [_("Product"), _("Operation"), _("Quantity"), _("Availability")]
        if with_order:
            head.insert(0, _("Order"))
        cells = Markup("").join(Markup("<th>%s</th>") % h for h in head)
        body = Markup("")
        for move, status in rows:
            values = [
                move.product_id.display_name,
                move.operation_id.name or "",
                "%s %s" % (move.product_uom_qty, move.product_uom.name),
                self._staged_shelf_status_label(status),
            ]
            if with_order:
                values.insert(0, move.raw_material_production_id.name)
            body += Markup("<tr>%s</tr>") % Markup("").join(
                Markup("<td>%s</td>") % v for v in values)
        return Markup(
            '<table class="table table-sm o_staged_shelf"><thead><tr>%s</tr>'
            "</thead><tbody>%s</tbody></table>") % (cells, body)

    def _staged_note_later_operations(self, in_scope):
        """Бележка: кои материали на по-късни операции ПфП остави на рафта,
        и кои пръти от разкроя са на по-късна операция, но пак минават."""
        self.ensure_one()
        live = self.move_raw_ids.filtered(
            lambda m: m.state not in ("done", "cancel"))
        later = live.filtered(lambda m: not self._staged_is_first_operation(m))
        if not later:
            return
        bars = later.filtered(in_scope)
        left = later - bars
        if left:
            # Любо 10.12: материал, преместен на по-късна операция (отделните
            # материали на съпоставката в ЛогиКал), не изчезва тихо — бележката
            # изрежда кой е, на коя операция и има ли го
            body = Markup("%s") % _(
                "Prepare for Production left %(count)s component line(s) of "
                "later operations (%(operations)s) out of the preparation "
                "transfer: they are consumed straight from %(location)s.",
                count=len(left),
                operations=", ".join(sorted(set(left.operation_id.mapped("name")))),
                location=self._staged_warehouse().lot_stock_id.display_name,
            )
            rows = self._staged_shelf_rows(in_scope)
            if rows:
                body += Markup("<br/>%s") % _("From the shelf (glass not listed):")
                body += self._staged_shelf_html(rows, with_order=False)
            self.message_post(body=body)
        if bars:
            self.message_post(body=_(
                "Bars of the cutting plan are set on a later operation "
                "(%(products)s); they still go through the preparation "
                "transfer, because the cutting plan sends whole bars and "
                "remnants to the buffer.",
                products=", ".join(sorted(set(bars.product_id.mapped("display_name")))),
            ))

    def _staged_do_prepare(self, start=False):
        # Ядрото на стейджинга (материализация Стока→Pre-Production). ``start``
        # идва от wizard-а: True → MO стартира (In Processing/progress + lock);
        # False → остава в Preparation (стартира се по-късно).
        for production in self:
            if not production.staged_preparation_enabled:
                raise UserError(_(
                    "Staged preparation is not enabled for this picking type. "
                    "Enable 'Staged Preparation' on '%s' first.",
                    production.picking_type_id.display_name,
                ))
            # Re-staging блок (#10): вече стейджнато MO не се стейджва повторно
            # (без дублирани трансфери/отрицателни наличности).
            if production.staged_released:
                raise UserError(_(
                    "MO %s is already staged/released — cannot re-stage.",
                    production.name))
            if production.state != "preparation":
                raise UserError(_(
                    "MO %(name)s is in state '%(state)s'; only MOs in "
                    "'Preparation' can be prepared.",
                    name=production.name, state=production.state,
                ))

            # Phase 2 (дизайн Любо): разкроят + feasibility гейтът вече минаха
            # ПРЕДИ confirm (виж action_prepare_production / _batch →
            # _staged_optimize_and_gate). Тук СЛЕД потвърждение САМО
            # материализираме — резервации/трансфер с ОПТИМИЗИРАНИТЕ количества
            # + progress. Нищо не се оптимизира тук (инверсията на реда).

            # 1) Маркираме released.
            production.staged_released = True

            wh = production._staged_warehouse()
            pbm = wh.pbm_loc_id
            prod_loc = production.production_location_id

            # mrp_one_step или липсва Pre-Production → нищо за местене (no-op).
            if wh.manufacture_steps not in ("pbm", "pbm_sam") or not pbm:
                # Двата низа са РАЗДЕЛНИ, а не избор вътре в `_()`: извличането
                # на преводите чете литерали, не изрази.
                if wh.manufacture_steps not in ("pbm", "pbm_sam"):
                    prichina = _("the warehouse is set to one-step manufacturing")
                else:
                    prichina = _("the warehouse has no Pre-Production location")
                production._staged_note_no_transfer(prichina)
                production.state = "progress" if start else "preparation"
                if start:
                    production.is_locked = True
                production._staged_note_partial_reservation(start)
                continue

            # 2) Препратка на МО-то (новите picks да не merge-ват с други MO).
            #    19: procurement.group отпадна; ядрото групира пикингите по
            #    stock.reference (reference_ids). Ядрото я ражда при create на
            #    МО-то; тук само гарантираме, че я има.
            if not production.reference_ids:
                self.env["stock.reference"].create({
                    "name": production.name,
                    "production_ids": [(4, production.id)],
                })
            pg = production.reference_ids
            pbm_type = wh.pbm_type_id

            # 3) Кандидати: не-стъклени raw moves, които на Confirm са 1-step
            #    Stock → Virtual-Production. Чупим при ДЕСНИЯ край (Virtual-Prod).
            # #11228 (Любо, 10.12): САМО материалите на първата операция
            # (без операция = първата). По-късните (L Glazing, L GlazingSF)
            # остават от рафта, make_to_stock, без пик — PC/00158 носеше
            # обкова на остъкляването при профилите. Изключение: прът от
            # разкроя — виж `_staged_pfp_scope`.
            _plan = production._staged_whole_bar_plan()
            _offcut_plan = production._staged_offcut_plan()
            in_scope = production._staged_pfp_scope(_plan, _offcut_plan)
            candidates = production.move_raw_ids.filtered(
                lambda m: m.state not in ("done", "cancel")
                and not self._staged_is_glass(m.product_id)
                and m.location_dest_id == prod_loc
                and m.location_id == wh.lot_stock_id
                and in_scope(m))
            # 🔑 ПОРЪЧКИ ОТ СНАБДЯВАНЕТО (11.09, мерено по WH/MO/01690 и 01691):
            # раждат се по СТАНДАРТНИЯ двустъпков път — суровините им излизат
            # направо с `location_id = Pre-Production`, в същата секунда като МО-то.
            # Горният филтър не намира нищо (нищо не тръгва от склада), пик не се
            # ражда, и поръчката стои с 0.00 резервирано при пълен склад. Екранът
            # показва „Available", защото брои целия склад, и Produce иска лот.
            #
            # ⇒ Подготовката се води по НЕДОСТИГА срещу буфера, не по произхода на
            # движението. Тези тук вече СА консумации — просто нямат пик, който да
            # се преражда, затова пикът им се СЪЗДАВА (виж по-долу).
            v_bufera = production.move_raw_ids.filtered(
                lambda m: m.state not in ("done", "cancel")
                and not self._staged_is_glass(m.product_id)
                and m.location_dest_id == prod_loc
                and m.location_id == pbm)
            # ⚠️ Тук БЕЗ `in_scope`: движение, вече родено в буфера, без пик
            # чака вечно. Новите материали на по-късни операции се раждат на
            # рафта (`_get_move_raw_values`), затова тук стигат само заварени.

            # Whole-bar A (Любо 157140): консумацията N зарежда ЦЕЛИ ФИЗИЧЕСКИ
            # ПРЪТИ (метри) вместо дробния полезно×(1+loss). Свежият план +
            # offcut планът се четат по-горе (преди кандидатите, #11228).
            # Изцяло от стари остатъци (в offcut-плана, но НЕ в свежия): цял
            # прът от склада не трябва. №93 (Любо, ТГ 167875): консумацията
            # (буфер → производство) СЕ РАЖДА, както за всеки прът — старият
            # остатък пристига в буфера с PC. Пикът за цели пръти (M) се
            # отказва по-долу, щом консумацията е родена. Дотук кандидатът се
            # отказваше изцяло и остатъкът се изписваше с крак покрай буфера.
            _fully_offcut = set(_offcut_plan) - set(_plan)
            # ⛔ Празен списък ⇒ пикинг НЕ се ражда — и дотук това ставаше
            # мълчаливо. Мерено на 10.09 (Клаудио): 17 поръчки без подготвителен
            # трансфер, 16 от тях ВЕЧЕ ПРОИЗВЕДЕНИ. Никъде нито ред за това.
            # Тук бележката казва КОЙ от изходите е сработил, за да не се гадае
            # после по данни, които вече не помнят състоянието отпреди.
            if not candidates and not v_bufera and not _offcut_plan:
                prichina = _(
                    "no component move starts from stock — they are either "
                    "already sourced elsewhere, excluded as glass, or not on "
                    "the first operation")
                production._staged_note_no_transfer(prichina)
            production._staged_note_later_operations(in_scope)
            # За всеки бар-продукт делим whole-bar метрите пропорционално на
            # кандидат-move-овете; последният поема rounding остатъка. Продукт
            # БЕЗ свеж план (стъкло/обков/ръчни/fully-offcut) → без override.
            # ⚖️ ОСРЕДНЯВАНЕ НАД ЦЕЛИ ПРЪТИ при cross-MO (Росен, 19.08).
            # Принципът: „винаги гоним осредняване на отпадъка; не може базата
            # да е обща, а погледната от МО с осредняване от всички".
            # При cross-MO разкрой прътите са СПОДЕЛЕНИ (мерено 19.08: 8 от 18
            # пръта между до 6 МО), а ``_staged_pattern_owner`` приписва целия
            # прът на ЕДНО МО. Резултатът беше разминаване в двете посоки:
            # МО 23 получи 84 от 118 пръта при 15 от 55 изделия, МО 34 — 2 вместо 9.
            # Затова whole-bar override-ът важи САМО за самостоятелна сесия,
            # където прътът наистина е на едно МО. При обща база остава
            # осредненото ``полезно × (1 + loss)`` от ``apply_loss_feedback``.
            # NB: offcut leg-ът и forced_lot пиновете НЕ се пипат — costing A
            # продължава да кредитира остатъка отделно.
            _opt_cross = production.staged_cutting_optimization_id
            _is_cross_mo = bool(_opt_cross) and len(_opt_cross.production_ids) > 1
            _wb_override = {}
            if _plan and _is_cross_mo:
                _logger.info(
                    "Whole-bar: МО %s е в cross-MO разкрой (%d МО) → консумацията "
                    "остава ОСРЕДНЕНА, без override по цели пръти.",
                    production.name, len(_opt_cross.production_ids))
            if _plan and not _is_cross_mo:
                _by_prod = {}
                for _M in candidates:
                    _by_prod.setdefault(_M.product_id, self.env["stock.move"])
                    _by_prod[_M.product_id] |= _M
                for _prod, _moves in _by_prod.items():
                    if _prod not in _plan:
                        continue
                    _target = _plan[_prod][0]           # цели свежи пръти, метри
                    # №93: старите остатъци на МО-то — също цели „пръти" от
                    # буфера (пътуват с PC), не отделен крак.
                    _target += sum(_offcut_plan.get(_prod, {}).values())
                    if _target <= 0.0:
                        continue
                    _moves = _moves.sorted("id")
                    _old = sum(_moves.mapped("product_uom_qty")) or 0.0
                    _n, _run = len(_moves), 0.0
                    for _i, _mv in enumerate(_moves):
                        if _i == _n - 1:
                            _share = _target - _run     # остатъкът → без drift
                        else:
                            _frac = (_mv.product_uom_qty / _old) if _old > 0 \
                                else 1.0 / _n
                            _share = round(_target * _frac, 6)
                            _run += _share
                        _wb_override[_mv.id] = _share

            # B изисква РЕД: N (консумация) резервира Pre-Production буфера
            # ПРЕДИ да се закачи веригата към пика. Ако ① пикът се линкне към N
            # преди assign, N влиза в 'waiting' (чака origin-а) и НЕ резервира
            # наличния буфер. Затова: (а) създаваме N БЕЗ верига, (б) assign-ваме
            # → резервират буфера, (в) оразмеряваме пика на недостига и (г) ЧАК
            # ТОГАВА линкваме веригата (резервацията оцелява — валидирано).
            pairs = []                       # [(M пик, N консумация), ...]
            for M in candidates:
                if M.state == "assigned":
                    M._do_unreserve()
                # Планираният workorder стои на M (от button_plan). Той трябва
                # да отиде на КОНСУМАЦИЯТА (N), не на пика — иначе компонентът
                # не е закачен за никоя операция и Produce гърми с „supply
                # Lot/Serial". (operation_id се копира; workorder_id е copy=False.)
                wo_id = M.workorder_id.id
                # ② НОВ парон (консумация): Pre-Production → Virtual-Production,
                #    procure_method = make_to_stock, БЕЗ верига (move_orig=False)
                #    → при assign резервира свободния Pre-Production буфер.
                N = M.copy({
                    "location_id": pbm.id,
                    "location_dest_id": prod_loc.id,
                    "procure_method": "make_to_stock",
                    "raw_material_production_id": production.id,
                    "reference_ids": [(6, 0, pg.ids)],
                    "production_group_id": production.production_group_id.id,
                    "picking_id": False,
                    "picking_type_id": production.picking_type_id.id,
                    "workorder_id": wo_id,
                    "move_orig_ids": False,
                    "move_dest_ids": False,
                    # Whole-bar A (Любо 157140): ИЗРИЧЕН пин на планирания бар-лот
                    # върху консумацията N — НЕ разчитаме на copy=True на
                    # forced_lot_ids. Ако forced_lot_multi flip-не copy=False, N
                    # тихо би теглил ПРОИЗВОЛЕН лот от буфера (costing/проследимост
                    # се чупят БЕЗ грешка). Източникът е M.forced_lot_ids —
                    # авторитетно пинат в _staged_optimize_and_gate = pattern
                    # .source_id (важи за fresh И offcut). Празно → без пин.
                    "forced_lot_ids": [(6, 0, M.forced_lot_ids.ids)],
                    # Whole-bar A: N консумира ЦЕЛИ пръти (метри), не дробното
                    # полезно×(1+loss). Продукт без разкроен план → native qty
                    # (нулева регресия за стъкло/обков/ръчни). Резервационният ред
                    # по-долу е ИНВАРИАНТЕН на демандната стойност (UoM=метри).
                    "product_uom_qty": _wb_override.get(M.id, M.product_uom_qty),
                    "state": "draft",
                })
                # forced-lot консумация → лотът е предопределен → авто-консумация
                # (manual_consumption=False). Иначе workorder-attached tracked
                # move става manual_consumption=True и Produce All иска ръчно
                # регистриране на лота → „supply Lot/Serial" грешка (Любо го хвана).
                if N.forced_lot_ids or N.product_id in _offcut_plan:
                    N.manual_consumption = False
                # ① съществуващият move → ПЪРВИ ПИКИНГ: Stock → Pre-Production.
                #    Десният край се отлепя от Virtual-Prod; Stock-краят (и
                #    procurement-ът от Confirm) ОСТАВА. Веригата към N се закача
                #    ПО-КЪСНО (виж по-долу), за да не блокира буфер-резервацията.
                M.write({
                    "location_dest_id": pbm.id,
                    "raw_material_production_id": False,
                    "workorder_id": False,
                    "reference_ids": [(6, 0, pg.ids)],
                    "picking_type_id": pbm_type.id if pbm_type
                    else M.picking_type_id.id,
                })
                pairs.append((M, N))

            production.state = "progress" if start else "preparation"
            if start:
                production.is_locked = True  # старт → заключено (без edit/re-plan)
            production._staged_note_partial_reservation(start)
            if pairs or v_bufera:
                # ② Потвърждаваме консумациите и ги assign-ваме (още БЕЗ верига)
                #    → make_to_stock N резервира наличния Pre-Production буфер.
                #    reserved = N.quantity (core stock_move._action_assign:
                #    reserved_availability = move.quantity). Assign взима само
                #    СВОБОДНИЯ quant → материал, резервиран за ЧУЖДО МО, не се
                #    пипа → правилно остава в недостига (не крадем чуждото).
                consumptions = self.env["stock.move"].union(
                    *[N for _, N in pairs]) | v_bufera
                consumptions._action_confirm(merge=False)
                consumptions._action_assign()
                # ① B — оразмеряваме всеки пик на НЕДОСТИГА = demand − reserved.
                kept_picks = self.env["stock.move"]
                covered = 0
                for M, N in pairs:
                    rounding = N.product_uom.rounding
                    shortage = N.product_uom_qty - N.quantity
                    # №93: изцяло от стари остатъци ⇒ цял прът от склада не
                    # трябва; недостигът идва със стария остатък в PC.
                    if N.product_id in _fully_offcut or float_compare(
                            shortage, 0.0, precision_rounding=rounding) <= 0:
                        # Буферът покрива всичко → пик НЕ е нужен (идемпотентно:
                        # повторен Prepare не дублира пик — лекува 161-164).
                        M._action_cancel()
                        covered += 1
                        continue
                    # NB: тук НЕ се закръгля. Закръглението до цял прът е на
                    # ниво ПАРТИДА, след сливането на пиковете (решение на
                    # Росен, 19.08) — per-МО закръгляне трупаше по 1-2 пръта на
                    # профил и даваше +4 излишни на партида.
                    M.product_uom_qty = shortage            # само недостигът
                    # ⛔ ВЕРИГА НЕ СЕ ЗАКАЧА (④, решение на Росен 10.09).
                    # `move_dest_ids` не е само следа — тя НАЛАГА ТАВАН:
                    # вързаното движение резервира само каквото веригата му е
                    # доставила. Доставеше ли пикът по-малко (непълен трансфер,
                    # NO BACKORDER), консумацията оставаше заключена под тавана,
                    # докато свободен материал от ВЕРНИЯ лот лежи в ВЯРНАТА
                    # локация. Мерено по WH/MO/01641: 1,03 таван при 7,02 свободни.
                    #
                    # 🔑 Буферът е ЛОКАЦИЯ, не етап. Пикът го пълни, консумацията
                    # взима оттам. Следата се пази в `staged_pick_move_id`, а
                    # дораздаването при кацане прави куката в `stock.move.
                    # _action_done` — native propagation вече няма кой да го стори.
                    N.staged_pick_move_id = M.id
                    kept_picks |= M
                # ⑤ Консумациите, РОДЕНИ в буфера (поръчки от снабдяването):
                #    пик няма какво да се преражда, затова се СЪЗДАВА — и само
                #    ако буферът не ги покрива.
                for N in v_bufera:
                    rounding = N.product_uom.rounding
                    shortage = N.product_uom_qty - N.quantity
                    if float_compare(shortage, 0.0,
                                     precision_rounding=rounding) <= 0:
                        covered += 1
                        continue
                    kept_picks |= production._staged_create_buffer_pick(
                        N, wh.lot_stock_id, pbm, pg, pbm_type, shortage)
                if kept_picks:
                    # пиковете → assign към Pick Components picking (за да се
                    # ПОКАЖАТ като трансфер за оператора) + резервация от Stock.
                    kept_picks.write({"state": "confirmed"})
                    kept_picks._assign_picking()
                    kept_picks._action_assign()             # резервират от Stock
                _logger.info(
                    "Staged preparation (B): MO %s → %d консумация(и); %d пик(а) "
                    "за недостига, %d покрити изцяло от Pre-Production буфер",
                    production.name, len(pairs), len(kept_picks), covered)

            # ── Стъпка 6 (№93, 18.0.2.24.0): старите остатъци — в PC ──
            # Remnant / Offcut → Pre-Production, в пикинга на целите пръти на
            # МО-то (един PC, два източника). МО-то ги изписва от буфера, като
            # цели пръти. Крак Offcut → Production вече НЕ се ражда.
            if _offcut_plan:
                _mine = production.move_raw_ids.filtered(
                    lambda m: m.location_id == pbm
                    and m.state not in ("done", "cancel"))
                _attach = self._staged_first_picks(_mine, pbm)[:1]
                offcut_picks = production._staged_offcut_picks(
                    _offcut_plan, wh.lot_stock_id, pbm, pg, pbm_type,
                    attach_to=_attach)
                for _N in _mine.filtered(lambda n: not n.staged_pick_move_id):
                    # Консумацията, която няма пик за цели пръти, държи следата
                    # към стария остатък — за да я подсети кацането.
                    _cand = offcut_picks.filtered(
                        lambda m: m.product_id == _N.product_id)[:1]
                    if _cand:
                        _N.staged_pick_move_id = _cand.id
                if offcut_picks:
                    _logger.info(
                        "Staged (6): MO %s → %d стар(и) остатък(а) в PC %s "
                        "(Remnant/Offcut → Pre-Production, форсиран лот).",
                        production.name, len(offcut_picks),
                        ", ".join(offcut_picks.picking_id.mapped("name")))

        # ── CROSS-MO АГРЕГАЦИЯ → 1 Stock→Pre-Production трансфер/ден (Phase 2) ──
        # Wizard-ът вика self.production_ids._staged_do_prepare на ЦЯЛАТА партида
        # наведнъж → тук (recordset ниво, СЛЕД per-MO цикъла) агрегираме
        # новородените Pick Components пикинги в ЕДИН. Преместено от
        # action_prepare_production_batch (там беше НЕДОСТИЖИМО след return —
        # „1 трансфер/ден" никога не се случваше; adversarна верификация го хвана).
        pc_pickings = self.env["stock.picking"]
        consumptions = self.env["stock.move"]
        for production in self:
            wh = production._staged_warehouse()
            pbm = wh.pbm_loc_id if wh else False
            if not pbm:
                continue
            bridges = production.move_raw_ids.filtered(
                lambda m: m.location_id == pbm
                and m.state not in ("done", "cancel"))
            consumptions |= bridges
            # 🔴 №93 (25.09): след ④ (10.09) веригата НЕ се закача ⇒
            # `move_orig_ids` е празно и този блок не намираше НИЩО — нито
            # сливане, нито пик по плана. Мерено на fulltest: сливани пикинги
            # 14 от 37 (20.08–10.09) → 2 от 58 (след 10.09); разкрой 1138 излезе
            # на три пика по недостига (498,96 м) вместо 80 пръта (520 м).
            # Следата след ④ е `staged_pick_move_id` — търсим и по нея.
            pc_pickings |= self._staged_first_picks(bridges, pbm).picking_id
            # №93: и пикингът на стария остатък, ако МО-то няма цели пръти.
            pc_pickings |= self.env["stock.move"].search([
                ("staged_offcut_production_id", "=", production.id),
                ("state", "not in", ("done", "cancel")),
                ("picking_id", "!=", False)]).picking_id.filtered(
                lambda p: p.state not in ("done", "cancel"))
        if len(pc_pickings) > 1:
            target = pc_pickings.sorted("id")[0]
            others = pc_pickings - target
            others.move_ids.write({"picking_id": target.id})
            origins = sorted({o for o in pc_pickings.mapped("origin") if o})
            if origins:
                target.origin = ", ".join(origins)[:2000]
            others.filtered(lambda p: not p.move_ids).unlink()
            _logger.info(
                "Staged batch: %d PC пикинга → 1 агрегиран трансфер %s",
                len(pc_pickings), target.name)
        # #724: един ред на материал в ПфП. 🔴 (09.12, Любо, dev19) Дотук
        # сливането вървеше само при len(pc_pickings) > 1 — сложеше ли ядрото
        # всичко в ЕДИН трансфер от самото начало (PC/00134), то изобщо не
        # тръгваше. И когато тръгнеше, в 19 не сливаше нищо (PC/00131:
        # „153 → 153“) — виж `_staged_merge_pc_moves`.
        for _pk in pc_pickings.exists():
            self._staged_merge_pc_moves(_pk)

        # ⬆️ КОЛКО ПРЪТА СЕ МЕСТЯТ — „каквото разкроят е планирал" (Росен +
        # Клаудио, 19.08). Планът знае РАЗПОЛОЖЕНИЕТО (кое парче на кой прът),
        # осредненото количество знае само метри. Затова планът е ИЗТОЧНИКЪТ, а
        # осредненото — само резерва, когато план изобщо няма (МО без разкрой,
        # ръчна подготовка). Тогава то се закръгля нагоре до цял прът, защото
        # складът не вади 40.6 пръта от рафта.
        # ⚠️ Планът се чете АГРЕГИРАНО за партидата: сумата е вярна, разбивката
        # по собственик — не (вж. _staged_batch_bar_plan).
        _batch_plan = self._staged_batch_bar_plan()
        # №120: старите остатъци на партидата имат свой крак — резервираното
        # от тях в буфера не намалява пика на целите пръти.
        _offcut_lots = self.mapped(
            "staged_cutting_optimization_id.pattern_ids.source_offcut_lot_id")
        for _pk in pc_pickings.exists():
            _bumped = False
            _by_product = {}
            # №93: старият остатък носи СВОЯ лот и своите метри — планът на
            # целите пръти не го оразмерява.
            for _mv in _pk.move_ids.filtered(
                    lambda m: m.state not in ("done", "cancel")
                    and not m.staged_offcut_src_lot_id):
                _by_product.setdefault(_mv.product_id, self.env["stock.move"])
                _by_product[_mv.product_id] |= _mv
            for _product, _moves in _by_product.items():
                _lot = _moves.forced_lot_ids[:1] or self.env["stock.lot"].search(
                    [("product_id", "=", _product.id),
                     ("bar_length_mm", ">", 0)], limit=1)
                if not _lot or not _lot.bar_length_mm:
                    continue                     # не е прът (уплътнения, обков)
                _bar_m = _lot.bar_length_mm / 1000.0
                _current = sum(_moves.mapped("product_uom_qty"))
                _planned = _batch_plan.get(_product)
                if _planned:
                    # 🔴 №120 (01.10, PC/00492): планът е ЦЕЛИЯТ разкрой, а
                    # част от прътите вече лежат в буфера, резервирани за
                    # същите МО. Без приспадането пикът по недостига (209,10 м)
                    # се връщаше на целия план (227,55 м) ⇒ 3 пръта отгоре и
                    # фалшив backorder при валидиране.
                    # №120 т.2 (тест 02.10, M002088): буферът се мери с
                    # ФИЗИЧЕСКИТЕ цели пръти, не с резервираните метри.
                    _reserved = self._staged_buffer_whole_bars(
                        consumptions, _product, _pk.location_dest_id,
                        _lot, _offcut_lots)
                    _target = self._staged_plan_pick_target(
                        _planned, _reserved, _bar_m)  # ← планът командва
                    _src = "план − буфер %.2f (цели пръти)" % _reserved
                else:
                    _target = math.ceil(_current / _bar_m - 1e-9) * _bar_m
                    _src = "закръглено осреднено (няма план)"
                if float_compare(_target, _current,
                                 precision_rounding=_moves[0].product_uom.rounding) == 0:
                    continue
                if not _bumped:
                    _pk.do_unreserve()
                    _bumped = True
                # Целта отива на ПЪРВОТО движение, останалите се нулират —
                # след _merge_moves обикновено е едно на продукт.
                _moves[0].product_uom_qty = _target
                for _extra in _moves[1:]:
                    _extra.product_uom_qty = 0.0
                _logger.info(
                    "Пик по %s: %s %.2f → %.2f м = %d пръта по %.2f",
                    _src, _product.default_code or _product.id,
                    _current, _target, round(_target / _bar_m), _bar_m)
                # Инвариантът, който Клаудио поиска: при „пик = планът" броят
                # пръти в пика е ТЪЖДЕСТВЕН на Σ usage_count. Разминаване значи
                # сбъркан план — искаме да се вижда, не да се допълва мълчаливо.
                _n = _target / _bar_m
                if abs(_n - round(_n)) > 1e-6:
                    _logger.error(
                        "Пикът за %s не е цял брой пръти (%.4f) — планът или "
                        "дължината на пръта е сбъркана.",
                        _product.default_code or _product.id, _n)
            if _bumped:
                _pk.action_assign()
        # 🔑 Следата след сливането и оразмеряването (№93). `_merge_moves` трие
        # слетите движения, а оразмеряването нулира всички освен първото на
        # продукт. `staged_pick_move_id` е `ondelete="set null"` ⇒ консумацията
        # губи пика си и куката в `_action_done` не я подсеща при кацане.
        # Пренасочваме я към живото движение на пика за СЪЩИЯ продукт и лот.
        pc_pickings = pc_pickings.exists()
        if pc_pickings:
            self._staged_repoint_consumptions(pc_pickings, consumptions)
            # 🔒 Пикът на партидата — ТРАНСФЕР НА РАЗКРОЯ (№93, ③ и ④ на Любо).
            # Щом е вързан, гардът `_check_not_executed` на разкроя вижда
            # валидирания пик и отказва повторно смятане: прътите вече са на
            # масата. И склададжията вижда от кой разкрой е пикът.
            # Само при ЕДИН разкрой в партидата — смесена партида не се връзва
            # към един от тях наслуки.
            opts = self.mapped("staged_cutting_optimization_id")
            if len(opts) == 1 and "cutting_optimization_id" in \
                    self.env["stock.picking"]._fields:
                pc_pickings.filtered(
                    lambda p: not p.cutting_optimization_id
                ).write({"cutting_optimization_id": opts.id})
        # №93 (29.09): остатъците се раждат ТУК — един трансфер на разкроя,
        # Pre-Production → Remnant/Offcut, чакащ. ⛔ НЕ подателят на плъгина: той
        # тръгваше от рафта (STOR/00262 WH/Stock/Рафт → Remnant/Offcut, лот
        # „6500") — хартиено излизане на метри, които PfP вече пренася в буфера.
        self._staged_birth_remnants_at_pfp()
        self._staged_trolleys_and_export()
        return True

    def _staged_trolleys_and_export(self):
        """При пускане на пода: първо КОЛИЧКИТЕ, после ИЗНОСЪТ.

        Дума на Любо: *„искам при релийзване на поръчките автоматично да се
        прави и износ"*, и веднага след това редът: *„количките трябва да са
        готови ПРЕДИ износа, понеже те влизат в етикетите, тоест в машинните
        файлове."*

        ⚠️ Дотук нито едното не се случваше само. Не беше „спряло да работи" —
        никога не е било свързано в поток: 0 парчета с количка от 24 160 и 0
        записа за изнесен машинен файл за цялото съществуване на базата.

        🔑 И двете стъпки отказват МЕКО. Пускането на пода не бива да пада,
        защото разкроят няма какво да разпредели или защото износът е сгрешил —
        човекът вече е натиснал бутона по други причини. Провалът се пише в
        лога и в чатъра на поръчката, вместо да отмени цялото пускане.
        """
        opts = self.mapped("staged_cutting_optimization_id").filtered(
            lambda o: o.state == "done")
        if not opts:
            return False
        for opt in opts:
            if not hasattr(opt, "action_assign_trolleys"):
                # Плъгинът с количките липсва — няма какво да се разпределя и
                # няма как да се изнесе с верни етикети. Мълчи се нарочно.
                return False
            try:
                opt.action_assign_trolleys(raise_if_empty=False)
            except Exception as error:      # noqa: BLE001
                _logger.warning(
                    "Пускане на пода: количките за сесия %s не се разпределиха:"
                    " %s", opt.id, error)
                self._staged_export_note(opt, error, stage="колички")
                continue
            try:
                opt.action_export_all()
            except Exception as error:      # noqa: BLE001
                _logger.warning(
                    "Пускане на пода: износът за сесия %s не мина: %s",
                    opt.id, error)
                self._staged_export_note(opt, error, stage="износ")
        return True

    def _staged_export_note(self, opt, error, stage):
        """Казва провала на човека, не само на лога.

        Тихият провал при всяко пускане е точно това, от което Клаудио
        предупреди: закачиш ли стъпката, без да я чуваш, тя ще мълчи месеци.
        """
        for production in self:
            production.message_post(body=_(
                "Release to floor: the %(stage)s step did not complete for "
                "cutting session %(session)s. The order was released anyway. "
                "Error: %(error)s",
                stage=stage, session=opt.display_name, error=error,
            ))

    def _staged_optimize_and_gate(self):
        """Phase 2 (дизайн Любо, msg 157090): ОПТИМИЗАЦИЯ + FEASIBILITY ГЕЙТ,
        изпълнени ПРЕДИ всякакъв ангажимент (инверсията на реда).

        Пуска cross-MO разкроя за self (само MO с cutting pieces). Оптимизаторът
        чете СВОБОДНАТА бар-картина — free_qty (net от паралелните резервации) +
        offcut/remnant лотове (Phase 1 „Remnant/Offcut" локацията; адаптерът чете
        is_offcut лотове). Reservation-aware (Любо 157257/157258): адаптерът вади
        вече заплютото от други MO-та (`_lot_free_qty`) → гейтът лови и частично
        покритите случаи (MO 10/11-тип), не само нулевите. При НЕДОСТИГ
        (оптимизаторът не може да покрие всички парчета срещу СВОБОДНИТЕ пръти)
        → ЧИСТ UserError с недостига; извикващата транзакция се откатва
        → 0 ангажимент. При УСПЕХ нищо не се резервира/мести — само се подготвя
        планът (patterns + loss-коефициент); материализацията идва СЛЕД confirm
        (в `_staged_do_prepare`).

        Огледало на предишния разкрой, но като ТВЪРД ГЕЙТ (не swallow-ва).
        Липсващ cutting стек (модулите не са инсталирани) → no-op (не гейтва).
        """
        Opt = self.env.get("mrp.cutting.optimization")
        adapter = self.env.get("cutting.source.adapter.mrp_production")
        if Opt is None or adapter is None:
            return None
        # MO-та, които оптимизаторът реално ще реже. Дискриминаторът е СЪЩОТО,
        # което адаптерът реже — instance `cutting_piece_ids` (вкл. РЪЧНИ pieces
        # без BoM-темплейт) ИЛИ BoM-темплейт pieces (материализират се при
        # optimize). adversarна верификация: само-BoM-темплейт филтърът
        # прескачаше MO с ръчни pieces → минаваха БЕЗ feasibility гейт.
        with_pieces = self.filtered(
            lambda p: p.cutting_piece_ids
            or (p.bom_id
                and any(p.bom_id.bom_line_ids.mapped("cutting_piece_ids"))))
        if not with_pieces:
            return None
        opt = Opt.create({
            "name": _("Cut: %s") % (", ".join(with_pieces.mapped("name"))[:60]),
            "material_domain": "mrp_production",
            "production_ids": [(6, 0, with_pieces.ids)],
        })
        try:
            opt.action_optimize()
        except UserError as exc:
            # ЧИСТ СТОП: UserError-ът откатва цялата транзакция (вкл.
            # opt.create/patterns) → нищо не е ангажирано.
            #
            # ⛔ ОБВИВКАТА НЕ ПОСТАВЯ ДИАГНОЗА. Дотук тя лепеше „Add bar stock
            # (or recover offcuts) and retry" върху ВСЯКА грешка от разкроя, а
            # `ValidationError` е наследник на `UserError` — тоест и причини,
            # които нямат нищо общо с материала, излизаха като недостиг.
            #
            # ⚠️ Мерено на 10.09 (WH/MO/01687): 12 парчета на резач, маркиран
            # „не се реже", 393 м прът на склад — и съобщението пращаше човека
            # да купува прът. Клаудио: „текстът праща човека да гони
            # несъществуващ проблем."
            #
            # 🔑 Вътрешните гардове вече казват СВОЯТА причина и своя изход
            # (недостиг → кой профил и колко; фиктивен резач → кой резач;
            # липсваща дължина → коя формула). Обвивката добавя само това, което
            # знае със сигурност: къде спря и че нищо не е записано.
            detail = exc.args[0] if exc.args else str(exc)
            # №116 (Любо, 01.10): „искам бутон към оптимизацията, за да видя
            # какво се е получило". Отказът пак откатва всичко; бутонът пуска
            # ПРОБАТА наново, в отделна транзакция (`_staged_cutting_trial`).
            raise RedirectWarning(
                _("Cannot prepare for production — the cutting run refused:"
                  "\n\n%s\n\nNothing was committed.", detail),
                self.env.ref(
                    "mrp_production_staged_preparation."
                    "action_staged_cutting_trial").id,
                _("View Cutting"),
                {"staged_trial_mo_ids": with_pieces.ids})
        # Whole-bar A (Любо 157140): анкерираме живия разкрой към MO-тата — от
        # него четат whole-bar планът + forced-lot пиновете СЛЕД confirm (друга
        # транзакция).
        with_pieces.write({"staged_cutting_optimization_id": opt.id})
        # Forced-lot пин за СВЕЖИ цели пръти. action_optimize НЕ вика
        # generate_piece_lots (само ръчният action_generate_lots го прави — а то
        # МИНТВА offcut лотове през inventory adjustment = costing A double-value).
        # Затова тук викаме generate_piece_lots САМО за да пинне forced_lot_ids
        # (=pattern.source_id) върху raw move-овете, БЕЗ да ражда offcut лотове.
        # Offcut-ът се кредитира при Produce (проследим лот). Offcut-sourced
        # pattern-ите се пропускат тук — те имат свой Offcut→Production leg.
        if adapter is not None:
            for pattern in opt.pattern_ids.filtered(
                    lambda p: not p.source_offcut_lot_id
                    and p.source_model == "stock.lot" and p.source_id
                    and p.bar_product_id):
                try:
                    adapter.generate_piece_lots(
                        pattern, json.loads(pattern.cuts_json or "{}"))
                except Exception as pin_err:  # noqa: BLE001 — пинът не блокира
                    _logger.warning(
                        "Staged Phase 2: forced-lot пин пропуснат за pattern %s "
                        "(%s).", pattern.id, pin_err)
        _logger.info(
            "Staged Phase 2: разкрой + feasibility OK за %s (%d МО) → confirm.",
            opt.name, len(with_pieces))
        return opt

    @api.model
    def _staged_cutting_trial_action(self, mo_ids):
        """„Виж разкроя“ от отказа — ПРОБЕН разкрой, нищо не се записва (№116).

        Отказът на гейта е откатил всичко, затова разкроят се пуска наново, в
        savepoint, с `trial=True` (ядрото не вдига при недостиг, а връща и
        непобраните парчета). Резултатът се преписва в прозорец ПРЕДИ отката —
        после savepoint-ът маха и разкроя, и всичко, което адаптерът е родил
        по пътя (парчета от рецептата). В склада не остава нищо.
        """
        productions = self.browse(mo_ids).exists()
        Opt = self.env.get("mrp.cutting.optimization")
        if not productions or Opt is None:
            raise UserError(_("There is nothing to show: the orders or the "
                              "cutting module are gone."))

        class _Otkat(Exception):
            """Връща savepoint-а — пробата не бива да остава."""

        problems, report = "", ""
        try:
            with self.env.cr.savepoint():
                opt = Opt.create({
                    "name": _("Trial: %s")
                    % (", ".join(productions.mapped("name"))[:60]),
                    "material_domain": "mrp_production",
                    "production_ids": [(6, 0, productions.ids)],
                })
                adapter = opt._adapter()
                groups = adapter.collect_groups(opt)
                if groups:
                    res = opt._run_optimization(groups, trial=True)
                    problems = res.get("problems_text") or ""
                    report = self._staged_trial_report(res)
                else:
                    # Празното има повече от една причина — адаптерът знае
                    # своя домейн (същото като `action_optimize` на ядрото).
                    problems = (hasattr(adapter, "explain_empty")
                                and adapter.explain_empty(opt)) or _(
                        "The source produced no pieces to cut")
                raise _Otkat()
        except _Otkat:
            pass
        except UserError as exc:
            # Пробата сама отказа (не недостиг: няма парчета, фиктивен
            # резач…) — казва се нейната причина.
            problems = exc.args[0] if exc.args else str(exc)
        wizard = self.env["mrp.production.cutting.trial"].create({
            "production_ids": [(6, 0, productions.ids)],
            "problems_text": problems,
            "report_html": report,
        })
        return {
            "type": "ir.actions.act_window",
            "name": _("Trial Cutting (nothing saved)"),
            "res_model": "mrp.production.cutting.trial",
            "res_id": wizard.id,
            "view_mode": "form",
            "target": "new",
        }

    @api.model
    def _staged_trial_report(self, res):
        """Пробата като таблица: по прът — парчетата и остатъкът; отделно —
        парчетата, които НЕ влизат (МО, дължина). Числата идват от
        разкроя както е, нищо не се закръгля."""
        Product = self.env["product.product"]

        def ime(bt):
            pid = bt.get("product_id")
            return Product.browse(pid).display_name if pid else "?"

        def mo(ref):
            prod = getattr(ref, "production_id", False)
            return prod.name if prod else ""

        bins = res.get("bins") or []
        waste = sum(e["bin"].waste() for e in bins)
        rows = []
        for n, e in enumerate(bins, 1):
            b, bt = e["bin"], e["bt"]
            rows.append(Markup(
                "<tr><td>%s</td><td>%s</td><td>%.0f</td><td>%s</td>"
                "<td>%.0f</td><td>%s</td></tr>") % (
                n, ime(bt), bt.get("length") or 0.0,
                " · ".join("%.0f" % length for length, _ref in b.pieces),
                b.remnant or 0.0, b.disposition or ""))
        html = Markup("<p><b>%s</b> %s · <b>%s</b> %.2f m</p>") % (
            _("Bars:"), len(bins), _("Waste:"), waste / 1000.0)
        html += Markup(
            "<table class='table table-sm'><thead><tr><th>#</th><th>%s</th>"
            "<th>%s</th><th>%s</th><th>%s</th><th></th></tr></thead>"
            "<tbody>%s</tbody></table>") % (
            _("Profile"), _("Bar (mm)"), _("Pieces (mm)"),
            _("Remnant (mm)"), Markup("").join(rows))
        unplaced = res.get("unplaced") or []
        if unplaced:
            html += Markup("<h4>%s</h4>") % _("Pieces that do not fit")
            html += Markup(
                "<table class='table table-sm'><thead><tr><th>%s</th>"
                "<th>%s</th><th>%s</th></tr></thead><tbody>%s</tbody>"
                "</table>") % (
                _("Profile"), _("Order"), _("Length (mm)"),
                Markup("").join(
                    Markup("<tr><td>%s</td><td>%s</td><td>%.0f</td></tr>")
                    % (label, mo(ref), length)
                    for label, length, ref in unplaced))
        return html

    # ── Откат на подготовката ───────────────────────────────────────────
    def action_unprepare_production(self, target_state="draft"):
        """Обратната операция на ``action_prepare_production``.

        Подготовката разцепва всеки raw move на ПИК (Stock→Pre-Production) и
        КОНСУМАЦИЯ (Pre-Production→Production) и ражда втори пикинг. Тук го
        връщаме назад: движенията стават пак ЕДНОСТЪПКОВИ (Stock→Production,
        make_to_stock — виж коментара на ``staged_released``), роденият пикинг
        се маха, резервациите падат и МО-то се връща в ``draft``.

        Искане на Росен, 19.08: провалена или отменена подготовка не бива да
        оставя зад себе си висящ пикинг и разцепени движения.

        ``target_state`` решава ДОКЪДЕ се връща поръчката:
          • ``confirmed`` — стейджингът пада, поръчката остава потвърдена
            (за пренареждане на подготовката, без да се разглобява);
          • ``draft`` — пълно отваряне, за да се пипне рецептата.
        Изборът се прави от визарда; директното извикване пази стария
        подразбиращ се ``draft``.
        """
        if target_state not in ("draft", "confirmed"):
            raise UserError(_(
                "Unknown target state '%(state)s' for unprepare; expected "
                "'draft' or 'confirmed'.", state=target_state))
        for production in self:
            if not production.staged_preparation_enabled:
                raise UserError(_(
                    "Staged preparation is not enabled for MO %(name)s.",
                    name=production.name))
            if production.state in ("done", "cancel"):
                raise UserError(_(
                    "MO %(name)s is '%(state)s' — nothing to unprepare.",
                    name=production.name, state=production.state))

        # 🔴 №93 (30.09, тестът на Клаудио): партидната подготовка слива
        # PC-тата на всички МО в ЕДИН пикинг, а `_merge_moves` — и движенията
        # между МО-тата. Откатът МО по МО пипаше само движенията, вързани с
        # консумациите на поръчката, превръщаше ОБЩОТО движение в суров ред на
        # първото МО, а останалото (нулираните при оразмеряването, обков,
        # стъкла) държеше PC жив ⇒ новото Prepare се сливаше в него ⇒ ×2.
        # ⇒ PC-тата се отказват ЦЕЛИ, веднъж за всички МО; консумациите стават
        # пак едностъпкови. Отказ с имена, ако PC носи и чужди поръчки или
        # нещо в него вече е изпълнено — ПРЕДИ да се пипне каквото и да е.
        pickings = self._staged_prep_pickings()
        done = pickings.move_ids.filtered(lambda m: m.state == "done")
        if done:
            raise UserError(_(
                "Cannot undo the preparation: the transfer %(picks)s is already "
                "partly done — the bars are already on the table.",
                picks=", ".join(done.picking_id.mapped("name"))))
        chuzhdi = self._staged_prep_owners(pickings) - self
        if chuzhdi:
            raise UserError(_(
                "The transfer %(picks)s also carries %(others)s. Undo the "
                "preparation of all these orders together — undoing only some "
                "of them would leave the transfer half-emptied.",
                picks=", ".join(pickings.mapped("name")),
                others=", ".join(chuzhdi.mapped("name"))))

        # №93: трансферът на остатъците се отказва, сменените лотове се връщат
        # (4630 → 6500) — ПРЕДИ движенията на поръчките да се разглобят.
        self._staged_undo_remnants()

        # ① PC-тата — цели: резервациите падат, веригите се откачат (иначе
        # отказът на пика се пренася по `move_dest_ids` в консумацията), движенията
        # се отказват.
        live = pickings.move_ids.filtered(
            lambda m: m.state not in ("done", "cancel"))
        if live:
            live._do_unreserve()
            live.write({"move_dest_ids": [(5, 0, 0)]})
            live._action_cancel()

        Alloc = self.env.get("mrp.cutting.allocation")
        for production in self:
            wh = production._staged_warehouse()
            pbm = wh.pbm_loc_id if wh else False
            # ⚠️ НЕ ``location_src_id`` — при staged МО той сочи самия
            # Pre-Production буфер. Едностъпковото движение тръгва от Stock.
            stock_loc = wh.lot_stock_id if wh else production.location_src_id

            # ② Консумациите (буфер → производство) стават пак ЕДНОСТЪПКОВИ
            # (Stock → Production, make_to_stock) и носят същото количество.
            # Дотук на тяхно място се преизползваше пикът — а при сливане той
            # е общ за няколко МО.
            production.do_unreserve()
            consumptions = production.move_raw_ids.filtered(
                lambda m: m.state not in ("done", "cancel")
                and pbm and m.location_id.id == pbm.id)
            consumptions.write({
                "location_id": stock_loc.id,
                "procure_method": "make_to_stock",
                "move_orig_ids": [(5, 0, 0)],
                "staged_pick_move_id": False,
            })
            # Заварените (отпреди ④) чакаха пика по веригата — без нея не чакат.
            consumptions._recompute_state()

            # ③ Разкроят пуска поръчката. Резервацията и изписването четат
            # разпределенията по МО + продукт във ВСИЧКИ разкрои — оставени,
            # старият и новият разкрой се сумират (MO/01814: 147,05 + 147,05).
            if Alloc is not None:
                Alloc.search([("production_id", "=", production.id)]).unlink()
            production.staged_cutting_optimization_id = False

            # ④ Флагът пада → ``_staged_keep_mts`` пак важи. ПЛАНИРАНО МО се
            # връща в „preparation“: Plan е скрит (is_planned), а Prepare иска
            # точно това състояние — иначе от екрана няма изход (Клаудио, 30.09).
            production.staged_released = False
            production.state = (
                "preparation"
                if target_state == "confirmed" and production.is_planned
                else target_state)
            _logger.info(
                "Staged preparation ОТКАТ: MO %s → %s; %d консумация(и) "
                "върнати на една стъпка", production.name, production.state,
                len(consumptions))

        # ⑤ Опразнените PC-та се махат.
        pickings = pickings.exists()
        prazni = pickings.filtered(
            lambda p: not p.move_ids.filtered(lambda m: m.state != "cancel"))
        prazni.unlink()
        _logger.info("Staged preparation ОТКАТ: %d PC пикинг(а) изтрити",
                     len(prazni))
        return True

    def _staged_prep_pickings(self):
        """PC-тата (Stock → Pre-Production) на тези поръчки, още неприключени.

        Следата е `staged_pick_move_id` на консумациите; `move_orig_ids` — за
        заварените отпреди ④ (10.09); плюс движенията на стария остатък.
        ⚠️ Същото правило ползва и визардът („Transfers to delete“) — иначе
        броят на екрана лъже (показваше 0 при жив PC).
        """
        Move = self.env["stock.move"]
        pickings = self.env["stock.picking"]
        for production in self:
            wh = production._staged_warehouse()
            pbm = wh.pbm_loc_id if wh else False
            if not pbm:
                continue
            consumptions = production.move_raw_ids.filtered(
                lambda m: m.state not in ("done", "cancel")
                and m.location_id.id == pbm.id)
            pickings |= (consumptions.staged_pick_move_id
                         | consumptions.move_orig_ids).filtered(
                lambda m: m.location_dest_id == pbm).picking_id
            pickings |= Move.search([
                ("staged_offcut_production_id", "=", production.id),
                ("picking_id", "!=", False)]).picking_id
        return pickings.filtered(lambda p: p.state not in ("done", "cancel"))

    def _staged_prep_owners(self, pickings):
        """Всички поръчки, чиито консумации пълнят тези PC-та."""
        Move = self.env["stock.move"]
        moves = pickings.move_ids
        owners = Move.search([
            ("staged_pick_move_id", "in", moves.ids),
            ("state", "not in", ("done", "cancel")),
        ]).raw_material_production_id
        owners |= moves.move_dest_ids.filtered(
            lambda m: m.state not in ("done", "cancel")
        ).raw_material_production_id
        owners |= moves.staged_offcut_production_id
        return owners

    # Любо 08.12: „направете го да казва по-ясно какъв му е проблемът“ —
    # вместо общото „никоя не е в Подготовка“ съобщението изрежда всяка
    # поръчка и защо точно не става (приключена, още непланирана, вече
    # подготвена…), за да е ясно какво да се направи.
    _STAGED_REASON_LIMIT = 15

    def _staged_not_eligible_reason(self, mode):
        """Защо тази поръчка не става за „Подготви“ (mode='prepare') или за
        „Откажи подготовката“ (mode='unprepare'); False — става."""
        self.ensure_one()
        if self.state == "done":
            return _("already done")
        if self.state == "cancel":
            return _("cancelled")
        if not self.staged_preparation_enabled:
            return _("staged preparation is not enabled for its operation "
                     "type (%s)", self.picking_type_id.display_name or "-")
        if mode == "prepare":
            if self.staged_released:
                return _("already prepared for production")
            if self.state == "draft":
                return _("not confirmed yet - confirm it, then plan it")
            if self.state == "confirmed":
                return _("not planned yet - plan it first (button Plan)")
            if self.state != "preparation":
                state = dict(self._fields["state"]._description_selection(
                    self.env)).get(self.state, self.state)
                return _("is already '%s' - preparation is before that", state)
            return False
        if not self.staged_released:
            return _("not prepared - there is nothing to undo")
        return False

    def _staged_raise_not_eligible(self, mode):
        lines = []
        for production in self:
            reason = production._staged_not_eligible_reason(mode)
            if reason:
                lines.append("• %s - %s" % (production.name, reason))
        more = len(lines) - self._STAGED_REASON_LIMIT
        lines = lines[:self._STAGED_REASON_LIMIT]
        if more > 0:
            lines.append(_("... and %s more", more))
        if mode == "prepare":
            head = _("None of the selected manufacturing orders can be "
                     "prepared for production:")
        else:
            head = _("None of the selected manufacturing orders can be "
                     "unprepared:")
        raise UserError("%s\n\n%s" % (head, "\n".join(lines)))

    def action_unprepare_production_batch(self, target_state="draft"):
        """Откат за МАРКИРАНИТЕ МО-та — огледало на
        ``action_prepare_production_batch``.

        Филтрира, вместо да гърми: при избор на цяла дневна партида един
        неподходящ ред (вече приключен, или изобщо неподготвен) не бива да
        спира отката на останалите.
        """
        eligible = self.filtered(
            lambda p: p.staged_preparation_enabled
            and p.staged_released
            and p.state not in ("done", "cancel"))
        if not eligible:
            self._staged_raise_not_eligible("unprepare")
        skipped = self - eligible
        if skipped:
            _logger.info(
                "Staged preparation ОТКАТ (партида): пропуснати %d МО-та (%s)",
                len(skipped), ", ".join(skipped.mapped("name")))
        return eligible.action_unprepare_production(target_state=target_state)

    def action_unprepare_production_wizard(self):
        """Отваря визарда за откат — бутоните минават през него, за да може
        човекът да избере ДОКЪДЕ да се върне поръчката (Confirmed или Draft).

        Филтрира тук, а не във визарда: така неподходящите редове изобщо не
        стигат до избора и съобщението е ясно още на натискането.
        """
        eligible = self.filtered(
            lambda p: p.staged_preparation_enabled
            and p.staged_released
            and p.state not in ("done", "cancel"))
        if not eligible:
            self._staged_raise_not_eligible("unprepare")
        return {
            "type": "ir.actions.act_window",
            "name": _("Undo Preparation"),
            "res_model": "mrp.production.unprepare.wizard",
            "view_mode": "form",
            "target": "new",
            "context": dict(
                self.env.context,
                default_production_ids=[(6, 0, eligible.ids)]),
        }

    # ── List batch action: prepare a daily set of MOs into ONE transfer ──
    # Бутон „Prepare for Production" в header-а на СПИСЪКА (след „Plan"). Цел:
    # 1 трансфер Stock→Pre-Production на ден за цеха. Подготвя всяко избрано
    # staged МО (per-MO логиката е НЕпроменена) и после АГРЕГИРА новородените
    # Pick Components пикинги в ЕДИН — подход #1 (само picking_id се мести;
    # procurement групите, веригата M→N и forced_lot_ids остават per-MO).
    # Скоупът е МАРКИРАНАТА партида (може от различни проекти), не per-SO.

    def action_prepare_production_batch(self):
        # `not p.staged_released`: MO, „prepared only" през wizard-а, остава
        # state='preparation' + staged_released=True. БЕЗ този филтър такова MO
        # се re-гейтва/re-оптимизира тук (ПРЕДИ action_prepare_production да го
        # изхвърли) → (a) собствената му вече-резервирана консумация → фалшив
        # infeasible → блокира ЦЯЛАТА партида; (b) презапис на
        # staged_cutting_optimization_id → чупи offcut credit-back anchor-а.
        # Огледало на гарда в action_prepare_production (adversarна вал. Finding 1).
        eligible = self.filtered(
            lambda p: p.staged_preparation_enabled and p.state == "preparation"
            and not p.staged_released
        )
        if not eligible:
            self._staged_raise_not_eligible("prepare")

        # ADR-0098 / ADR-0100: предупрежденията за късните компоненти и
        # разкроят (cross-MO, един за партидата) вървят във фоновата задача.
        return eligible.with_context(
            staged_prep_batch=True).action_prepare_production()

    # ── ADR-0098 / ADR-0100: „Подготви за производство“ като фонова задача ──

    def _staged_warn_late_components(self):
        """Лек запис в чатъра за неналичните ПО-КЪСНИ компоненти — без блок.

        Връща и бележките — за екрана за одобрение (TG 173288).
        """
        notes = []
        Piece = self.env.get("mrp.cutting.piece")
        for production in self:
            cut_ids = set()
            if Piece is not None and production.bom_id:
                cut_ids = set(Piece.sudo().search(
                    [("bom_line_id.bom_id", "=", production.bom_id.id)]
                ).mapped("product_id").ids)
            bad = production.move_raw_ids.filtered(
                lambda m: m.state not in ("done", "cancel")
                and m.product_id.id not in cut_ids
                and (m.forecast_availability or 0.0)
                < m.product_uom_qty - (m.product_uom.rounding or 0.01))
            if bad:
                note = _(
                    "⚠ Prepared while later-operation components are not yet "
                    "available (%s). They should arrive before consumption "
                    "(e.g. glass at installation).",
                    ", ".join(bad.mapped("product_id.display_name")))
                production.message_post(body=note)
                notes.append("%s: %s" % (production.name, note))
        return notes

    def _staged_prep_running(self):
        """МО-тата, чиято подготовка наистина още върви.

        Задача, която е свършила, паднала или изчезнала (спрян работник),
        не държи МО-то: иначе „тече подготовка“ би останало завинаги.
        """
        queued = self.filtered(
            lambda p: p.staged_prep_job_state in ("queued", "releasing"))
        if not queued:
            return queued
        Job = self.env["queue.job"].sudo()
        alive = set(Job.search([
            ("uuid", "in", [u for u in queued.mapped("staged_prep_job_uuid") if u]),
            ("state", "in", ("wait_dependencies", "pending", "enqueued", "started")),
        ]).mapped("uuid"))
        return queued.filtered(lambda p: p.staged_prep_job_uuid in alive)

    @api.depends("staged_prep_job_state", "staged_prep_job_uuid")
    def _compute_staged_prep_job_alive(self):
        """Същата истина, която пази сървърът — но видима и за екрана.

        `_staged_prep_check_not_running` отдавна пита опашката, а изгледът
        питаше само полето. Оттам идваше разминаването: сървърът би пуснал
        ПфП наново, а бутонът го нямаше (№312, 21 МО на RC1, 25.11).
        """
        running = self._staged_prep_running()
        for production in self:
            production.staged_prep_job_alive = production in running

    def _staged_prep_check_not_running(self):
        """Второ пускане за същите МО-та се отказва, докато върви първото."""
        running = self._staged_prep_running()
        if running:
            raise UserError(_(
                "Preparation is already running in the background for: %s. "
                "Wait for its notification.",
                ", ".join(running.mapped("name"))))

    def _staged_prep_check_nothing_started(self):
        """Един разкрой винаги (ADR-0100, Любо 21.10, TG 7298): „ако поне една
        поръчка е със статус In Process трябва да отказва ПфП“.

        Новият разкрой заменя стария за избраните МО-та, затова се гледат и
        МО-тата от СТАРИТЕ разкрои, които се заменят — не само избраните.
        Пример 20.10: 1209 носи M002315 (в процес) + M002309/316 ⇒ повторна
        ПфП на M002309/316 се отказва.
        """
        old_opts = self.mapped("staged_cutting_optimization_id")
        Alloc = self.env.get("mrp.cutting.allocation")
        if Alloc is not None:
            old_opts |= Alloc.sudo().search(
                [("production_id", "in", self.ids)]).mapped("optimization_id")
        scope = self
        if "production_ids" in old_opts._fields:
            scope |= old_opts.mapped("production_ids")
        started = scope.filtered(
            lambda p: p.state in ("progress", "to_close", "done"))
        if started:
            raise UserError(_(
                "Prepare for Production is refused: %(started)s already "
                "started production. One cutting run per order — the new run "
                "would replace the one these orders are cut by.",
                started=", ".join(started.mapped("name"))))

    def _staged_prep_check_not_awaiting(self):
        """Чакащ разкрой се одобрява или отказва — не се смята наново отгоре."""
        waiting = self.filtered(lambda p: p.staged_prep_job_state == "awaiting")
        if waiting:
            raise UserError(_(
                "The cutting of %s awaits approval. Approve or reject it first.",
                ", ".join(waiting.mapped("name"))))

    def _staged_prep_enqueue_job(self, method, state, description, **kwargs):
        job = getattr(self.with_delay(
            channel="root.staged_preparation",
            identity_key="staged_%s_%s" % (method, "_".join(
                str(i) for i in sorted(self.ids))),
            description=description,
        ), method)(**kwargs)
        self.write({
            "staged_prep_job_state": state,
            "staged_prep_job_uuid": job.uuid,
            "staged_prep_error": False,
        })
        return job

    def _staged_prepare_enqueue(self):
        """ПфП: задача А — само разкроят (ADR-0098, Любо 21.10, TG 173286)."""
        self._staged_prep_check_not_running()
        batch = bool(self.env.context.get("staged_prep_batch"))
        return self._staged_prep_enqueue_job(
            "_staged_prepare_job", "queued",
            _("Cutting for approval: %s", ", ".join(self.mapped("name"))[:200]),
            batch=batch)

    def _staged_release_enqueue(self, start=True, topup=False):
        """„Да“ на разкроя: задача Б — резервиране, Pre-Production, старт."""
        self._staged_prep_check_not_running()
        return self._staged_prep_enqueue_job(
            "_staged_release_job", "releasing",
            _("Prepare for Production: %s", ", ".join(self.mapped("name"))[:200]),
            start=start, topup=topup)

    def _staged_prep_fail(self, exc, what):
        """Обработчикът на провала НЕ бива да пада сам.

        Падне ли той, истинската причина се губи и — по-лошото — МО-тата
        остават в „тече подготовка“, без бутон, по който човек да ги върне.
        Затова тук се пипа в този ред: първо причината в лога, после само
        съществуващите записи.

        Откъде идват несъществуващите: `_staged_release_job` работи в
        savepoint и при допълване СЪЗДАВА МО (`self |= new`). Гръмне ли
        нещо след това, savepoint-ът се връща, редът изчезва от базата, а
        recordset-ът още носи id-то му. Всяко четене по него (`mapped`,
        `write`, `message_post`) гърми с MissingError ВМЕСТО причината.
        """
        reason = exc.args[0] if exc.args else str(exc)
        # Първо в лога, и само с id-та: `self.ids` е чист Python и не чете
        # от базата. Оттук нататък причината е записана и нищо не може да
        # я скрие.
        if not isinstance(exc, UserError):
            _logger.exception("Staged: %s на %s падна", what, self.ids)
        live = self.exists()
        gone = sorted(set(self.ids) - set(live.ids))
        if gone:
            _logger.warning(
                "Staged: %s — записите %s вече ги няма (върнати при отката "
                "на savepoint-а); отбелязвам останалите: %s",
                what, gone, live.ids)
        if not live:
            return False
        live.write({"staged_prep_job_state": "failed",
                    "staged_prep_error": reason})
        for production in live:
            production.message_post(
                body=_("Prepare for Production failed in the background. "
                       "Nothing was committed.\n\n%s", reason),
                subject=_("Preparation failed"))
        live._staged_prep_notify(failed=True, reason=reason)
        return False

    def _staged_cut_link(self):
        """Връзката към справката с прътите, в нов раздел (Любо 21.10)."""
        opt = self.mapped("staged_cutting_optimization_id")[:1]
        if not opt:
            return Markup("")
        url = (opt._cut_layout_url() if hasattr(opt, "_cut_layout_url")
               else "/odoo/action-mrp_cutting_optimization.action_mrp_cutting_optimization/%s" % opt.id)
        return Markup(' <a href="%s" target="_blank">%s</a>') % (url, opt.name)

    @contextlib.contextmanager
    def _staged_collect_warnings(self):
        """Събира WARNING/ERROR от лога на модулите, докато тече разкроят.

        Предупрежденията на разкроя („Saw '' has no mrp.saw.format mapping“,
        „no cutting pieces linked to its patterns“…) са записи в лога —
        човекът ги вижда само като изскачащо съобщение, ако изобщо. Тук се
        пазят, за да стоят в екрана за одобрение и в бележката.
        """
        lines = []

        class _Collector(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.WARNING:
                    text = record.getMessage().strip()
                    if text and text not in lines and len(lines) < 30:
                        lines.append(text)

        handler = _Collector(level=logging.WARNING)
        root = logging.getLogger("odoo.addons")
        root.addHandler(handler)
        try:
            yield lines
        finally:
            root.removeHandler(handler)

    def _staged_prepare_job(self, batch=False):
        """Задача А: късни компоненти + разкроят — САМО сметка.

        Любо 21.10 (TG 173286): „натискаш ПфП, започва оптимизация, изчислява
        всичко, дава ми разкроя и обобщените данни, пита ме дали одобрявам този
        разкрой и чак като кажа да, започва да пише и да стартира позициите“.
        Разпределенията са без резервация (`cut_allocation_no_assign`); нищо не
        се пренася и не се стартира. МО-тата стават „Cutting awaits approval“.
        """
        todo = self.filtered(
            lambda p: p.state == "preparation" and not p.staged_released)
        report = self._staged_prep_report
        try:
            with self.env.cr.savepoint(), self._staged_collect_warnings() as warnings:
                if batch:
                    report(5, _("Checking later-operation components"))
                    warnings += todo._staged_warn_late_components()
                todo._staged_prep_check_nothing_started()
                report(10, _("Cutting optimisation (%s orders)", len(todo)))
                opt = todo.with_context(
                    cut_allocation_no_assign=True)._staged_optimize_and_gate()
                if opt:
                    report(90, _("Top-up proposal from the remnants"))
                    todo._staged_compute_topups(opt)
                report(95, _("Finishing"))
        except psycopg2.OperationalError:
            raise
        except Exception as exc:  # noqa: BLE001 — причината отива при човека
            return self._staged_prep_fail(exc, "разкроят")
        text = "\n".join(warnings) or False
        self.write({"staged_prep_job_state": "awaiting", "staged_prep_error": False,
                    "staged_prep_warnings": text})
        link = todo._staged_cut_link()
        listing = Markup("")
        if warnings:
            listing = Markup("<br/>%s<ul>%s</ul>") % (
                _("Warnings:"), Markup("").join(Markup("<li>%s</li>") % w for w in warnings))
        for production in todo:
            production.message_post(body=Markup("%s%s%s") % (_(
                "The cutting is ready and awaits approval."), link, listing))
        # Известието с бутон „Одобри“ / формата сама (TG 173291) —
        # static/src/js/staged_cut_ready_service.js.
        self.env["bus.bus"]._sendone(
            self.env.user.partner_id, "staged_cut_ready",
            {"production_ids": todo.ids, "names": ", ".join(todo.mapped("name"))})
        if "live.refresh" in self.env:
            self.env["live.refresh"].notify(
                model="mrp.production", res_ids=self.ids, mode="record")
        return True

    def _staged_release_job(self, start=True, topup=False):
        """Задача Б (след „Да“): резервиране, Pre-Production, старт на позициите.

        С допълването (ADR-0099): редовете се прилагат (МО-то на варианта се
        увеличава или се създава ново), разкроят се смята наново с тях и чак
        тогава се подготвя.
        """
        todo = self.filtered(
            lambda p: p.state == "preparation" and not p.staged_released)
        report = self._staged_prep_report
        try:
            with self.env.cr.savepoint(), self._staged_collect_warnings() as warnings:
                todo._staged_prep_check_nothing_started()
                opts = todo.mapped("staged_cutting_optimization_id")
                lines = self.env["mrp.production.topup"].search(
                    [("optimization_id", "in", opts.ids)])
                if topup and lines.filtered(lambda t: t.qty > 0):
                    report(10, _("Top-up: orders for the remnants"))
                    new = todo._staged_apply_topups(lines)
                    new.write({"staged_prep_job_uuid": self[:1].staged_prep_job_uuid,
                               "staged_prep_job_state": "releasing"})
                    todo |= new
                    self |= new
                    report(15, _("Cutting again with the top-up"))
                    # „Да“ вече е казано — новият разкрой заменя стария без второ потвърждение (№265)
                    todo.with_context(cut_takeover_confirmed=True)._staged_optimize_and_gate()
                    # TG 173318: замененият разкрой (без поръчки, без трансфери)
                    # не остава като празен запис.
                    # 19: `picking_ids` на разкроя идва с mrp_cutting_optimization
                    # 1.36 — без полето разкроят няма свои трансфери.
                    for old in opts:
                        pickings = (old.picking_ids if "picking_ids" in old._fields
                                    else False)
                        if not pickings and not self.search_count(
                                [("staged_cutting_optimization_id", "=", old.id)]):
                            old.unlink()
                lines.unlink()
                # №265 (Любо 13.11, TG 177305): „Одобри“ е потвърждението на разкроя — ако той заменя
                # действащ, заменя го сега (плъгинът на разкроя); резервира подготовката по-долу
                current = todo.mapped("staged_cutting_optimization_id")
                if hasattr(current, "_cut_confirm_takeover"):
                    current.filtered("cut_pending_takeover").with_context(
                        cut_allocation_no_assign=True)._cut_confirm_takeover()
                report(20, _("Reserving and moving materials to Pre-Production"))
                todo.with_context(
                    staged_skip_optimize=True)._staged_do_prepare(start=start)
                report(95, _("Finishing"))
        except psycopg2.OperationalError:
            raise
        except Exception as exc:  # noqa: BLE001 — причината отива при човека
            return self._staged_prep_fail(exc, "подготовката")
        self.write({"staged_prep_job_state": False, "staged_prep_error": False,
                    "staged_prep_warnings": "\n".join(warnings) or False})
        link = todo._staged_cut_link()
        # TG 173318: предупрежденията на задача Б — и в бележката, не само изскачат.
        listing = Markup("")
        if warnings:
            listing = Markup("<br/>%s<ul>%s</ul>") % (
                _("Warnings:"), Markup("").join(Markup("<li>%s</li>") % w for w in warnings))
        for production in todo:
            production.message_post(body=Markup("%s%s%s") % (_(
                "Cutting approved — prepared for production%(start)s.",
                start=_(" and started") if start else ""), link, listing))
        self._staged_prep_notify(failed=False)
        return True

    def action_staged_review_cutting(self):
        """Екранът за одобрение — разкроят на всички МО-та от същата задача."""
        waiting = self.filtered(lambda p: p.staged_prep_job_state == "awaiting")
        if not waiting:
            raise UserError(_("No cutting awaits approval here."))
        uuids = waiting.mapped("staged_prep_job_uuid")
        group = self.search([("staged_prep_job_uuid", "in", uuids),
                             ("staged_prep_job_state", "=", "awaiting")])
        return {
            "type": "ir.actions.act_window",
            "name": _("Approve the Cutting"),
            "res_model": "mrp.production.prepare.wizard",
            "view_mode": "form",
            # TG 173315: през orm.call (известието) няма кой да добави
            # „views“ — без тях doAction гърми в _preprocessAction.
            "views": [(False, "form")],
            "target": "new",
            "context": {"default_production_ids": [(6, 0, group.ids)]},
        }

    def _staged_reject_cutting(self):
        """„Не“: разкроят се маха — нищо не остава (ADR-0098).

        Махат се разпределенията, пиновете на прътите от този разкрой и самият
        разкрой; МО-тата остават в „Preparation“ без разкрой.
        """
        opts = self.mapped("staged_cutting_optimization_id")
        bars = opts.mapped("pattern_ids.bar_product_id") if opts else self.env["product.product"]
        Alloc = self.env.get("mrp.cutting.allocation")
        if Alloc is not None:
            # №265: само разпределенията на отхвърления разкрой — действащият (потвърден) остава
            Alloc.search([("production_id", "in", self.ids), ("optimization_id", "in", opts.ids)]).unlink()
        if "forced_lot_ids" in self.env["stock.move"]._fields and bars:
            self.move_raw_ids.filtered(
                lambda m: m.product_id in bars and m.state not in ("done", "cancel")
            ).write({"forced_lot_ids": [(5, 0, 0)]})
        self.write({"staged_cutting_optimization_id": False,
                    "staged_prep_job_state": False, "staged_prep_error": False,
                    "staged_prep_warnings": False})
        names = ", ".join(opts.mapped("name"))
        for production in self:
            production.message_post(body=_("Cutting rejected: %s. Nothing was written.", names))
        others = opts.filtered(lambda o: not self.search_count(
            [("staged_cutting_optimization_id", "=", o.id)]))
        others.unlink()
        return True

    def _staged_prep_report(self, progress, stage):
        """Етап и процент на задачата — видими веднага (свой курсор)."""
        uuid = self[:1].staged_prep_job_uuid
        self.env["mrp.production.prep.progress"]._report(
            uuid, self.ids, progress, stage)

    def _staged_prep_notify(self, failed, reason="", title=None):
        """Известие до натисналия (той е потребителят на задачата).

        Чете се само по съществуващи записи: известието е последната
        стъпка и при провал тръгва с recordset, в който може да има МО,
        върнато при отката — то не бива да събаря и самото известие.
        """
        live = self.exists()
        names = ", ".join(live.mapped("name"))
        if failed:
            payload = {"type": "danger", "sticky": True,
                       "title": _("Preparation failed"),
                       "message": "%s\n%s" % (names, reason)}
        else:
            payload = {"type": "success", "sticky": bool(title),
                       "title": title or _("Preparation finished"),
                       "message": names}
        self.env["bus.bus"]._sendone(
            self.env.user.partner_id, "simple_notification", payload)
        if "live.refresh" in self.env:
            self.env["live.refresh"].notify(
                model="mrp.production", res_ids=live.ids, mode="record")
