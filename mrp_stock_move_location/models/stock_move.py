# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _
from itertools import groupby
from odoo.exceptions import UserError, RedirectWarning
from odoo.tools import float_is_zero
import logging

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

    def _update_reserved_quantity(self, need, available_quantity, location_id, lot_id=None, package_id=None, owner_id=None, strict=True):
        _logger.info("UPDATE RESERVATION %s:%s:%s:%s::%s(%s)" % (self.product_id.display_name, need, available_quantity, location_id, lot_id, self._context))
        if self._context.get('force_pass') and self.raw_material_production_id:
            production_id = self.raw_material_production_id
            move_raw_ids = production_id.move_raw_ids.filtered(lambda r: r.product_id == self.product_id)
            used_lots = move_raw_ids.mapped('move_line_ids').mapped('lot_id')
            stock_move_lines_ids = production_id.stock_move_lines_ids.\
                sorted(lambda r: "%s-%s" % (r.product_id.id, r.lot_id.id)). \
                filtered(lambda r: r.product_id == self.product_id and r.lot_id.id not in used_lots.ids)
            work_stock_move_lines_ids = production_id.stock_move_lines_ids.\
                sorted(lambda r: "%s-%s" % (r.product_id.id, r.lot_id.id)). \
                filtered(lambda r: r.product_id == self.product_id)
            if stock_move_lines_ids:
                lot_id = stock_move_lines_ids[0].lot_id
            else:
                return 0.0
        return super(StockMove, self)._update_reserved_quantity(need, available_quantity, location_id, lot_id=lot_id, package_id=package_id, owner_id=owner_id, strict=strict)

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
                used_lots = move_raw_ids.mapped('move_line_ids').mapped('lot_id')
                _logger.info(
                    "RESERVATION-PREPARE %s:%s:%s:%s" %
                    (record.product_id.display_name, move_raw_ids, reserved_availability, used_lots))
                if record.id in move_raw_ids.ids and production_id.stock_move_lines_ids:
                    for line in production_id.stock_move_lines_ids. \
                            sorted(lambda r: "%s-%s" % (r.product_id.id, r.lot_id.id)). \
                            filtered(lambda r: r.product_id == record.product_id and r.lot_id.id not in used_lots.ids):
                        line_available_quantity = line.move_id.product_uom._compute_quantity(
                            line.qty_done,
                            line.product_id.uom_id,
                            rounding_method='HALF-UP')

                        missing_reserved_uom_quantity = record.product_uom_qty - reserved_availability[record]
                        missing_reserved_quantity = record.product_uom._compute_quantity(missing_reserved_uom_quantity,
                                                                                         record.product_id.uom_id,
                                                                                         rounding_method='HALF-UP')
                        if float_is_zero(missing_reserved_quantity,
                                         precision_rounding=record.product_id.uom_id.rounding):
                            continue

                        available_quantity = self.env['stock.quant']. \
                            _get_available_quantity(record.product_id, record.location_id, line.lot_id)

                        if available_quantity >= line_available_quantity:
                            available_quantity = line_available_quantity

                        if float_is_zero(available_quantity, precision_rounding=record.product_id.uom_id.rounding):
                            continue
                        if missing_reserved_quantity >= available_quantity:
                            quantity = available_quantity
                        elif missing_reserved_quantity < available_quantity:
                            quantity = missing_reserved_quantity
                        _logger.info("ADDED %s:qty=%s:missing_reserved_quantity=%s:available_quantity=%s" %
                                     (record.product_id.display_name, quantity, missing_reserved_quantity,
                                      available_quantity))
                        if reserved_quant is None:
                            reserved_quant = lambda: None
                        reserved_quant.location_id = record.location_id
                        reserved_quant.lot_id = line.lot_id
                        reserved_quant.package_id = line.package_id
                        reserved_quant.owner_id = line.owner_id
                        break
        return super(StockMove, self)._prepare_move_line_vals(quantity=quantity, reserved_quant=reserved_quant)

    def _action_assign(self):
        manufacture_route = self.env.ref('mrp.route_warehouse0_manufacture', raise_if_not_found=False)
        for move in self.filtered(lambda m: m.state in ['assigned', 'confirmed', 'waiting', 'partially_available']):
            if move.raw_material_production_id:
                production_id = move.raw_material_production_id
                move_raw_ids = production_id.move_raw_ids.filtered(lambda r: r.product_id == move.product_id)
                # available_stock_move_lines_ids = production_id.stock_move_lines_ids.filtered(lambda r: r.product_id == move.product_id)
                # for lot_id, lines in groupby(available_stock_move_lines_ids.sorted(lambda r: r.lot_id.id), lambda r: r.lot_id):
                _logger.info(
                    "TRY ASSIGN %s:%s:%s:%s:%s-%s::%s:%s" % (
                        move.product_id.display_name, production_id.stock_move_lines_ids. \
                            filtered(lambda r: r.product_id == move.product_id and r.state == 'done'),
                        move_raw_ids, move, manufacture_route.id,
                        move.product_id.product_tmpl_id.mapped('route_ids').ids, move.product_uom_qty - move.reserved_availability, move.state))
                # and manufacture_route.id not in record.product_id.product_tmpl_id.mapped('route_ids').ids \

                if move.id in move_raw_ids.ids \
                        and production_id.stock_move_lines_ids \
                        and not production_id.stock_move_lines_ids. \
                        filtered(lambda r: r.product_id == move.product_id and r.state == 'done') \
                        and move._context.get('force_pass'):
                    _logger.info("NOT ASSIGN %s:%s:%s:%s-%s" % (move.product_id.display_name,
                                                                production_id.stock_move_lines_ids.filtered(
                                                                    lambda r: r.product_id == move.product_id),
                                                                move,
                                                                manufacture_route.id,
                                                                move.product_id.product_tmpl_id.mapped(
                                                                    'route_ids').ids))
                    continue

                if move.id in move_raw_ids.ids \
                        and production_id.stock_move_lines_ids \
                        and production_id.stock_move_lines_ids. \
                        filtered(lambda r: r.product_id == move.product_id and r.state == 'done') \
                        and move.state == 'assigned' \
                        and move.product_uom_qty - move.reserved_availability != 0:
                    if move.product_uom_qty - move.reserved_availability > 0:
                        move.state = 'partially_available'
                    if move.reserved_availability == 0:
                        move.state = 'confirmed'
                    _logger.info("MOVE FORWARD TO ASSIGN %s:%s:%s" % (
                        move.product_id.display_name, move.product_uom_qty - move.reserved_availability, move.state))
            super(StockMove, move)._action_assign()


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
