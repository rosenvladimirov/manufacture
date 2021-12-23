# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, exceptions, fields, models, _

import logging
_logger = logging.getLogger(__name__)


class StockMove(models.Model):
    _inherit = 'stock.move'

    operation_ids = fields.One2many("mrp.routing.workcenter", compute="_compute_operation_ids")

    @api.depends('production_id.bom_id')
    def _compute_operation_ids(self):
        for move in self:
            record = []
            for operation in move.production_id.bom_id.mapped("bom_line_ids"):
                record.append(operation.operation_id.id)
            move.operation_ids = False

    @api.model
    def _prepare_account_move_line(self, qty, cost, credit_account_id, debit_account_id):
        res = super(StockMove, self)._prepare_account_move_line(qty, cost, credit_account_id, debit_account_id)
        for line in res:
            if self.production_id:
                line[2]['production_id'] = self.production_id.id
                if self.production_id.analytic_account_id:
                    line[2]['analytic_account_id'] = self.production_id.analytic_account_id.id
            elif self.raw_material_production_id:
                line[2]['production_id'] = \
                    self.raw_material_production_id.id
                if self.raw_material_production_id.analytic_account_id:
                    line[2]['analytic_account_id'] = self.raw_material_production_id.analytic_account_id.id
            elif self.unbuild_id:
                line[2]['unbuild_order_id'] = self.unbuild_id.id
            elif self.consume_unbuild_id:
                line[2]['unbuild_order_id'] = self.consume_unbuild_id.id
        return res

    @api.multi
    def _account_entry_move(self):
        self.ensure_one()
        res = super(StockMove, self)._account_entry_move()
        if res is not None and not res:
            # `super()` tends to `return False` as an indicator that no
            # valuation should happen in this case
            return res
        for move in self:
            if not move.workorder_id:
                continue
            if move.restrict_partner_id:
                continue
            if move.product_id.type != 'consu':
                continue
            amount = move.price_unit*move.quantity_done
            company_from = move._is_out() and move.mapped('move_line_ids.location_id.company_id') or False
            company_to = move._is_in() and move.mapped('move_line_ids.location_dest_id.company_id') or False
            # if self.product_id.type == 'consu':
            #     company_from = move.mapped('move_line_ids.location_id.company_id')
            #     company_to = move.mapped('move_line_ids.location_dest_id.company_id')
            #     journal_id, acc_src, acc_dest, acc_valuation = move._get_accounting_data_for_valuation()
            #     move.with_context(force_company=company_to.id,
            #                       force_valuation_amount=amount,
            #                       forced_quantity=move.quantity_done)._create_account_move_line(acc_src, acc_valuation,
            #                                                                                     journal_id)
            #     continue
            _logger.info("MOVE CREATE %s:%s:%s" % (move._is_in(), move._is_out(), move.product_id.type))
            if move._is_in():
                journal_id, acc_src, acc_dest, acc_valuation = move._get_accounting_data_for_valuation()
                move.with_context(force_company=company_to.id,
                                  force_valuation_amount=amount,
                                  forced_quantity=move.quantity_done)._create_account_move_line(acc_src, acc_valuation,
                                                                                                journal_id)
            if move._is_out():
                journal_id, acc_src, acc_dest, acc_valuation = move._get_accounting_data_for_valuation()
                if move.product_id.type == 'consu':
                    move.with_context(force_company=company_from.id,
                                      force_valuation_amount=amount,
                                      forced_quantity=move.quantity_done)._create_account_move_line(acc_dest,
                                                                                                    acc_valuation,
                                                                                                    journal_id)
                else:
                    move.with_context(force_company=company_from.id,
                                      force_valuation_amount=amount,
                                      forced_quantity=move.quantity_done)._create_account_move_line(acc_valuation, acc_dest,
                                                                                                    journal_id)
            if move.company_id.anglo_saxon_accounting:
                journal_id, acc_src, acc_dest, acc_valuation = move._get_accounting_data_for_valuation()
                if move._is_dropshipped():
                    move.with_context(force_company=move.company_id.id,
                                      force_valuation_amount=amount,
                                      forced_quantity=move.quantity_done)._create_account_move_line(acc_src, acc_dest,
                                                                                                    journal_id)
                elif move._is_dropshipped_returned():
                    move.with_context(force_company=move.company_id.id,
                                      force_valuation_amount=amount,
                                      forced_quantity=move.quantity_done)._create_account_move_line(acc_dest, acc_src,
                                                                                                    journal_id)
        return res

    # def _prepare_procurement_values(self):
    #     values = super(StockMove, self)._prepare_procurement_values()
    #     for move in self:
    #         if self._context.get('selection_follow', 'normal') == 'sub' and 'bom_id' not in values and len(move.product_id.product_tmpl_id.bom_ids.ids):
    #             if move.product_id.product_tmpl_id.bom_ids[0]
    #             values.update({
    #                 'bom_id': move.product_id.product_tmpl_id.bom_ids[0],
    #             })
    #     return values


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    special_qty = fields.Float(
        string='Special Quantity',
        help='Quantity from other move in MRP work order.',
    )
    used_special_qty = fields.Float(
        string='Special Used Quantity',
        help='Used quantity from other move in MRP work order.',
    )

    @api.onchange('lot_id')
    def _onchange_lot_id(self):
        for record in self:
            if record.workorder_id:
                production_id = record.workorder_id.production_id
                used_special_qty_ids = production_id.move_raw_ids.\
                    filtered(lambda r: r.product_id == record.product_id)
                special_qty = sum([x.product_qty for x in production_id.reserved_lot_ids.
                                  filtered(lambda r: r.product_id == record.product_id and r == record.lot_id)])
                used_special_qty = sum([x.qty_done for x in used_special_qty_ids.mapped('move_line_ids').
                                       filtered(lambda r: r.lot_id == record.lot_id)])
                record.write({
                    'special_qty': special_qty,
                    'used_special_qty': used_special_qty,
                })
