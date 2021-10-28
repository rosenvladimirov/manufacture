from odoo import api, models, fields, _
from odoo.exceptions import UserError

import logging
_logger = logging.getLogger(__name__)


class PopupDeleteLot(models.TransientModel):
    _name = 'popup.delete.lot'

    lot_id = fields.Many2one('stock.production.lot', 'Lot/SN')

    @api.multi
    def delete_lot(self):
        """ cancel multiple journal entries from the tree view."""
        lot_id = self.env['stock.production.lot'].browse(self._context.get('lot_id'))
        if lot_id:
            lot_id.unlink()
        _logger.info("Try to delete lot %s" % lot_id.name)
        return True

