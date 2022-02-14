# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

import datetime
from odoo import models, fields, api, _

import logging
_logger = logging.getLogger(__name__)


class WizardMrpLocationChange(models.TransientModel):
    _name = "wizard.mrp.location.change"

    production_ids = fields.Many2many('mrp.production', string='Productions')
    location_src_id = fields.Many2one('stock.location', string='Source locations')

    @api.model
    def default_get(self, fields_list):
        res = super(WizardMrpLocationChange, self).default_get(fields_list)
        productions = False
        if self._context.get('active_ids') and self._context.get('active_model') == 'mrp.production':
            productions = self.env['mrp.production'].browse(self._context['active_ids'])
        if productions:
            res.update({
                'production_ids': [(6, False, productions.ids)]
            })
        return res

    @api.multi
    def action_change_location(self):
        for record in self:
            if record.production_ids and record.location_src_id:
                for production in record.production_ids.filtered(lambda r: r.state in ('progress', 'planned', 'confirmed')):
                    production.location_src_id = record.location_src_id
                    pickings = production.picking_move_ids
                    for picking in pickings:
                        if picking.state not in ('done', 'cancel'):
                            picking.location_dest_id = record.location_src_id

                    moves = production.move_raw_ids
                    move_lines = production.stock_move_lines_ids
                    move_lines |= moves.filtered(lambda r: r.state not in ('done', 'cancel')).\
                        mapped('move_line_ids')
                    if move_lines:
                        production.button_unreserve()
                    for move_line in moves:
                        move_line.location_id = record.location_src_id
                    production.action_assign()
                    # for move_line in move_lines:
                    #     move_line.location_id = record.location_src_id
        return {'type': 'ir.actions.act_window_close'}
