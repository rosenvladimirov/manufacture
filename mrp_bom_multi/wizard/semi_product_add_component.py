# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _


class MrpSemiProductComponent(models.TransientModel):
    _name = "mrp.semi.product.component"
    _description = "Semi product on bom lines"

    product_tmpl_id = fields.Many2one('product.template', 'Product template')
    product_id = fields.Many2one('product.product', 'Product')
    operation_ids = fields.Many2many('mrp.routing.workcenter', string='Operations')
    bom_id = fields.Many2one('mrp.bom', 'Bom')
    auto_split = fields.Boolean('Auto split after')

    @api.multi
    def populate_semi_products(self):
        for record in self:
            boms = record.bom_id
            operation_ids = record.operation_ids
            if self._context.get('active_ids') and self._context.get('active_model', False) == 'mrp.bom':
                boms = self.env['mrp.bom'].browse(self._context['active_ids'])
            if len(operation_ids.ids) > 0:
                for bom in boms:
                    for line in bom.bom_line_ids:
                        if line.operation_id.id in operation_ids.ids:
                            if record.product_tmpl_id:
                                line.child_product_tmpl_id = record.product_tmpl_id
                                if record.product_id:
                                    line.child_product_id = record.product_id
                    if record.auto_split:
                        bom.split_to_child_product()
            return {'type': 'ir.actions.act_window_close'}
