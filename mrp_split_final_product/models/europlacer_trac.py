# -*- coding: utf-8 -*-
# dXFactory Proprietary License (dXF-PL) v1.0. See LICENSE file for full copyright and licensing details.

from odoo import fields, models, api, _, SUPERUSER_ID

import logging

_logger = logging.getLogger(__name__)


class EuroplacerTrac(models.Model):
    _inherit = "europlacer.trac"

    # @api.model
    # def _post_populate_movement(self, workorder_id, production_id):
    #     if production_id:
    #         production_id.fill_europlacer(production_id.name, production_id=production_id)

    @api.model
    def _post_populate_data(self, lpopulate):
        tracs = self.env['europlacer.trac'].sudo().browse(lpopulate)
        production = set([])
        for trac in tracs:
            if trac and trac.production_id:
                production.update([trac.production_id.id])
        for production_id in self.env['mrp.production'].browse(list(production)).filtered(lambda r: r.use_th):
            _logger.info("FILL %s" % production_id)
            production_id.fill_europlacer(production_id=production_id)
