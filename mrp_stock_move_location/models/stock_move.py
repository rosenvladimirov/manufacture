# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _
from itertools import groupby
import logging

from odoo.exceptions import UserError, RedirectWarning
from odoo.tools import float_is_zero

_logger = logging.getLogger(__name__)


class StockMove(models.Model):
    _inherit = 'stock.move'

    production_ids = fields.Many2many(
        comodel_name='mrp.production',
        relation='mrp_production_stock_move_rel',
        column1='stock_move_id',
        column2='mrp_production_id',
        string='Productions',
    )

    def _prepare_move_line_vals(self, quantity=None, reserved_quant=None):
        for record in self:
            if record.raw_material_production_id:
                production_id = record.raw_material_production_id
                move_raw_ids = production_id.move_raw_ids.filtered(lambda r: r.product_id == record.product_id)
                # manufacture_route = self.env.ref('mrp.route_warehouse0_manufacture', raise_if_not_found=False)
                #
                # if self._context.get('force_pass'):
                #     if record.id in move_raw_ids.ids \
                #             and manufacture_route.id not in record.product_id.product_tmpl_id.mapped('route_ids').ids \
                #             and production_id.stock_move_lines_ids \
                #             and not production_id.stock_move_lines_ids. \
                #             filtered(lambda r: r.product_id == record.product_id):
                #         pass
                reserved_availability = {move: move.reserved_availability for move in move_raw_ids}
                _logger.info("RESERVATION %s:%s:%s" % (record.product_id.display_name, move_raw_ids, reserved_availability))
                if record.id in move_raw_ids.ids and production_id.stock_move_lines_ids:
                    for line in production_id.stock_move_lines_ids. \
                            sorted(lambda r: "%s-%s" % (r.product_id.id, r.lot_id.id)). \
                            filtered(lambda r: r.product_id == record.product_id):
                        missing_reserved_uom_quantity = record.product_uom_qty - reserved_availability[record]
                        missing_reserved_quantity = record.product_uom._compute_quantity(missing_reserved_uom_quantity,
                                                                                         record.product_id.uom_id,
                                                                                         rounding_method='HALF-UP')
                        if float_is_zero(missing_reserved_quantity,
                                         precision_rounding=record.product_id.uom_id.rounding):
                            continue

                        available_quantity = self.env['stock.quant']. \
                            _get_available_quantity(record.product_id, record.location_id, line.lot_id)

                        if available_quantity >= line.qty_done:
                            available_quantity = line.qty_done

                        if float_is_zero(available_quantity, precision_rounding=record.product_id.uom_id.rounding):
                            continue
                        if missing_reserved_quantity >= available_quantity:
                            quantity = available_quantity
                        elif missing_reserved_quantity < available_quantity:
                            quantity = missing_reserved_quantity
                        if reserved_quant is None:
                            reserved_quant = lambda: None
                        reserved_quant.location_id = record.location_id
                        reserved_quant.lot_id = line.lot_id
                        reserved_quant.package_id = line.package_id
                        reserved_quant.owner_id = line.owner_id
                        break
        return super(StockMove, self)._prepare_move_line_vals(quantity=quantity, reserved_quant=reserved_quant)

    def _action_assign(self):
        for record in self:
            if record.raw_material_production_id:
                manufacture_route = self.env.ref('mrp.route_warehouse0_manufacture', raise_if_not_found=False)
                production_id = record.raw_material_production_id
                move_raw_ids = production_id.move_raw_ids.filtered(lambda r: r.product_id == record.product_id)
                _logger.info(
                    "TRY ASSING %s:%s:%s:%s-%s" % (record.product_id.display_name, production_id.stock_move_lines_ids. \
                                               filtered(lambda r: r.product_id == record.product_id and r.state == 'done'),
                                               record, manufacture_route.id,
                                               record.product_id.product_tmpl_id.mapped('route_ids').ids))
                # and manufacture_route.id not in record.product_id.product_tmpl_id.mapped('route_ids').ids \

                if record.id in move_raw_ids.ids \
                        and production_id.stock_move_lines_ids \
                        and not production_id.stock_move_lines_ids.\
                        filtered(lambda r: r.product_id == record.product_id and r.state == 'done'):
                    if self._context.get('force_pass'):
                        _logger.info("NOT ASSING %s:%s:%s:%s-%s" % (record.product_id.display_name, production_id.stock_move_lines_ids.\
                        filtered(lambda r: r.product_id == record.product_id),
                        record, manufacture_route.id, record.product_id.product_tmpl_id.mapped('route_ids').ids))
                        continue
                    # raise UserError(_('There is no quantity available for the product (% s) in the special transfer.\n'
                    #                   'Reservations are not possible if a special transfer is available.\n'
                    #                   'Remove the transfer link from the production order.') %
                    #                 record.product_id.display_name)
            super(StockMove, record)._action_assign()


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    production_ids = fields.Many2many(
        comodel_name='mrp.production',
        relation='mrp_production_stock_move_line_rel',
        column1='stock_move_line_id',
        column2='mrp_production_id',
        string='Productions',
    )

    @api.model
    def create(self, vals):
        # _logger.info("VALS CREATE %s" % vals)
        if 'move_id' in vals:
            move = self.env['stock.move'].browse(vals['move_id'])
            if move.production_ids:
                vals['production_ids'] = [(6, False, move.production_ids.ids)]
        return super(StockMoveLine, self).create(vals)

    @api.multi
    def write(self, vals):
        for record in self:
            # _logger.info("VALS WRITE %s" % vals)
            if record.move_id and record.move_id.production_ids and not record.production_ids:
                vals['production_ids'] = [(6, False, record.move_id.production_ids.ids)]
        return super(StockMoveLine, self).write(vals)
