# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.
import logging

from odoo import api, fields, models, _

_logger = logging.getLogger(__name__)


class MrpWorkorder(models.Model):
    _inherit = 'mrp.workorder'

    clue_block = fields.HomieBoolean(string='Clue Block')

    @api.multi
    def _get_clue_block(self):
        for record in self:
            _logger.info("CLUE BLOCK %s" % record.clue_block)

    @api.multi
    def _set_clue_block(self):
        for record in self:
            record.clue_block.update_boolean(record.clue_block)
            _logger.info("CLUE BLOCK %s" % record.clue_block)
