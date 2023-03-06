# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _
from odoo.exceptions import UserError
from itertools import groupby

import logging

_logger = logging.getLogger(__name__)


class MrpCollectionWizard(models.TransientModel):
    _name = "wiz.mrp.collection"

    production_ids = fields.Many2many('mrp.production', string='Production')

    @api.model
    def default_get(self, fields_list):
        res = super(MrpCollectionWizard, self).default_get(fields_list)
        if not res.get('production_ids') and self._context.get('active_model') == 'mrp.production':
            production_ids = self.env['mrp.production'].browse(self._context['active_ids'])
            if production_ids:
                res['production_ids'] = [(6, False, production_ids.ids)]
        if not res.get('production_ids'):
            raise UserError(_('Not found any production!'))
        return res

    @api.multi
    def action_collection(self):
        for record in self:
            for production_id in record.production_ids.filtered(lambda r: r.product_id.for_collection and not r.use_th):
                production_id.use_th = True
                production_id.toggle_use_th()
