# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _


class MrpProduction(models.Model):
    _inherit = 'mrp.production'

    stock_move_lines_ids = fields.Many2many(
        comodel_name='stock.move.line',
        relation='mrp_production_stock_move_line_rel',
        column1='mrp_production_id',
        column2='stock_move_line_id',
        string='Stock moves',
        copy=False,
    )

    picking_move_ids = fields.Many2many(
        comodel_name='stock.picking',
        relation='mrp_production_stock_picking_rel',
        column1='mrp_production_id',
        column2='stock_picking_id',
        string='Pickings',
        copy=False,
    )


