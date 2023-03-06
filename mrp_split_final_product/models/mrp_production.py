# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import models, fields, api, _, SUPERUSER_ID
from odoo.addons.mrp.models.mrp_production import MrpProduction as mrpproduction

import logging

from odoo.addons.queue_job.job import job
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class MecMrpProduction(models.Model):
    _inherit = 'mrp.production'

    trac_links = fields.Char('Europlacer trac batch', copy=False)
    production_links_ids = fields.Many2many('mrp.production.trac', string="Europlacer trac's batch")
    trac_ids = fields.One2many('mrp.europlacer.trac', 'mrp_production_id', string='Europlacer tracs')
    track_ready = fields.Selection([
        ('normal', 'Grey'),
        ('done', 'Green'),
        ('blocked', 'Red')], string='Europlacer Tracks State',
        copy=False, default='normal',
        compute="_compute_track_ready",
        store=True,
        help="A task's kanban state indicates special situations affecting it:\n"
             " * Grey no information has been downloaded.\n"
             " * Red indicates something is preventing the progress of this task\n"
             " * Green indicates the task is ready to be pulled to the next stage")
    use_th = fields.Boolean('Collect boards')
    count_th_ready = fields.Integer('Collect boards up')

    @api.multi
    def _compute_track_ready(self):
        for record in self:
            if len(record.trac_ids.ids) > 0 and record.track_ready != 'done' \
                    or any([x for x in record.production_links_ids if x.mrp_production_id.track_ready == 'done']):
                record.track_ready = 'done'

    @api.multi
    def toggle_use_th(self):
        for record in self:
            if not record.product_id.for_collection:
                raise UserError(_('Your try to start collection on product without checked for collection'))
            use_th = False
            if record.use_th:
                use_th = True
                production = set([])
                for trac in self.europlacer_trac_id:
                    if trac and trac.production_id:
                        production.update([trac.production_id.id])
                for production_id in self.env['mrp.production'].browse(list(production)).filtered(lambda r: r.use_th):
                    _logger.info("FILL %s" % production_id)
                    production_id.with_delay().fill_europlacer(production_id=production_id)
            if not use_th:
                record.use_th = not record.use_th

    @api.multi
    @job(default_channel='root.collect')
    def fill_europlacer(self, production_id=None, production_links_ids=None):
        for record in self:
            if production_links_ids is None:
                production_links_ids = self.env['mrp.production']
            production = record
            if production_id is not None:
                production = production_id
                production_links_ids = self.env['mrp.production']
            production_links_ids |= production

            production.trac_ids = self.env['mrp.europlacer.trac']
            production.track_ready = 'normal'
            _logger.info("START PREPARE TRACKS %s(%s)" % (production_id, production.track_ready))

            for trac_id in production_links_ids:
                trac = trac_id.name
                query = """INSERT INTO mrp_europlacer_trac
(mrp_production_id, old_id, name, filename, begin_date_trac, dummy_begin_date, end_date_trac, dummy_end_date, product_id,
dummy_product_id, dummy_barcode, batch, production_id, dummy_production_id, final_lot_id, dummy_batch,
software_rc_version, dummy_rc_version, software_tr_version, dummy_tr_version, date_lib, date_plib,
warehouse_id, location_id, workcenter_id, dummy_workcenter_id, partner_id, error_index, dummy, note,
location_dest_id, stage_id, create_uid, create_date)
(SELECT %s AS mrp_production_id, id, name, filename, begin_date_trac, dummy_begin_date, end_date_trac, dummy_end_date, product_id,
dummy_product_id, dummy_barcode, batch, production_id, dummy_production_id, final_lot_id, dummy_batch,
software_rc_version, dummy_rc_version, software_tr_version, dummy_tr_version, date_lib, date_plib,
warehouse_id, location_id, workcenter_id, dummy_workcenter_id, partner_id, error_index, dummy, note,
location_dest_id, stage_id, %s AS uid, %s AS create_date
FROM europlacer_trac
WHERE dummy_production_id = %s)"""
                res = self._cr.execute(query, (production.id, self.env.uid, fields.Date().today() + ' 00:00:00', trac, ))

                query = """SELECT id
FROM mrp_europlacer_trac
WHERE mrp_production_id = %s"""
                res = self._cr.execute(query, (production.id,))
                track_ids = self._cr.dictfetchall()

                for track_old in self.env['mrp.europlacer.trac'].browse([x['id'] for x in track_ids]):
                    # track_old.lines = self.env['mrp.europlacer.trac.line']
                    production.track_ready = 'blocked'
                    old_id = track_old.old_id
                    _logger.info("TRACK %s:(%s)" % (track_old.id, old_id.id,))
                    query = """INSERT INTO mrp_europlacer_trac_line
(mrp_trac_id, trac_id, position, product_id, dummy_product_barcode, dummy_product_name,
dummy_product_code, mark, concerned_pattern, feeder_id, dummy_feeder_barcode, batch_id,
dummy_batch_id, location_id, dummy_location_id, lot_id, dummy_product_sn, pcb_lot_id,
pcb_product_id, package_id, dummy_package_code, dummy_check_code, tolerance, measure_theorical,
measure, create_uid, create_date)
(SELECT %s AS mrp_trac_id, trac_id, position, product_id, dummy_product_barcode, dummy_product_name,
dummy_product_code, mark, concerned_pattern, feeder_id, dummy_feeder_barcode, batch_id,
dummy_batch_id, location_id, dummy_location_id, lot_id, dummy_product_sn, pcb_lot_id,
pcb_product_id, package_id, dummy_package_code, dummy_check_code, tolerance, measure_theorical,
measure, %s AS uid, %s AS create_date
FROM europlacer_trac_line
WHERE trac_id = %s)
"""
                    self._cr.execute(query, (track_old.id, self.env.uid,  fields.Date().today() + ' 00:00:00', old_id.id, ))
                    query = """SELECT id
FROM mrp_europlacer_trac_line
WHERE mrp_trac_id = %s"""
                    res = self._cr.execute(query, (track_old.id,))
                    track_line_ids = self._cr.dictfetchall()
                    track_old.lines |= self.env['mrp.europlacer.trac.line'].browse([x['id'] for x in track_line_ids])
                    _logger.info("LINE %s:%s(%s)" % (track_old, old_id, len(track_old.lines.ids)))
            if production.track_ready == 'blocked':
                production.track_ready = 'done'
        return True

    @api.model
    def create(self, vals):
        if vals.get('trac_links'):
            production_links_ids = self.env['mrp.production']
            for trac in vals['trac_links'].split(","):
                trac = trac.strip()
                production_tmp = self.env['mrp.production'].search([('name', '=', trac)], limit=1)
                if production_tmp:
                    production_links_ids += production_tmp
            if len(production_links_ids.ids) > 1:
                vals['production_links_ids'] = [(0, False, {'mrp_production_id': x.id}) for x in production_links_ids]
        # res = super(MecMrpProduction, self).create(vals)
        # if len(res.production_links_ids.ids) > 0:
        #     res.with_delay().fill_europlacer(production_links_ids=res.production_links_ids.mapped('mrp_production_id'))
        return super(MecMrpProduction, self).create(vals)

    @api.multi
    def write(self, vals):
        if vals.get('trac_links'):
            production_links_ids = self.env['mrp.production']
            for trac in vals['trac_links'].split(","):
                trac = trac.strip()
                production_tmp = self.env['mrp.production'].search([('name', '=', trac)], limit=1)
                if production_tmp:
                    production_links_ids += production_tmp
            if len(production_links_ids.ids) > 1:
                vals['production_links_ids'] = [(5, False, False)] + [(0, False, {'mrp_production_id': x.id}) for x in production_links_ids]
        # res = super(MecMrpProduction, self).write(vals)
        # for record in self:
        #     if len(record.production_links_ids.ids) > 0:
        #         record.with_delay().fill_europlacer(production_links_ids=record.production_links_ids.mapped('mrp_production_id'))
        return super(MecMrpProduction, self).write(vals)


class MrpProductTrac(models.Model):
    _name = "mrp.production.trac"
    _description = "Link to europlacer trac files for split"

    name = fields.Char('Ref')
    mrp_production_id = fields.Many2one('mrp.production', 'Production', required=True)
    track_id = fields.Many2one('europlacer.trac', 'Europlacer Trac')
    display_name = fields.Char(compute='_compute_display_name')

    @api.multi
    @api.depends('mrp_production_id', 'track_id')
    def name_get(self):
        result = []
        for production in self:
            name = 'Unknown'
            if production.mrp_production_id:
                name = production.mrp_production_id.name
            result.append((production.id, name))
        return result

    @api.multi
    @api.depends('mrp_production_id', 'track_id')
    def _compute_display_name(self):
        for production in self:
            if production.mrp_production_id:
                production.display_name = production.mrp_production_id.name
            else:
                production.display_name = 'Unknown'

    @api.model
    def create(self, vals):
        if 'name' not in vals:
            vals['name'] = self.env['mrp.production'].browse(vals['mrp_production_id']).name
        return super(MrpProductTrac, self).create(vals)


class MrpEuroplacerTrac(models.Model):
    _name = "mrp.europlacer.trac"

    mrp_production_id = fields.Many2one('mrp.production', 'Production')
    old_id = fields.Many2one("europlacer.trac", "Europlacer trac origin")
    name = fields.Char(string='Reference/Description', index=True,
                       copy=False, help='The name that will be used from trac return')
    filename = fields.Char("File name")
    begin_date_trac = fields.Datetime("Start production",
                                      help="beginning time and date for the production of the board")
    dummy_begin_date = fields.Char("Start production")
    end_date_trac = fields.Datetime("End production", help="end time and date for the production of the board")
    dummy_end_date = fields.Char("End production")
    product_id = fields.Many2one("product.product")
    dummy_product_id = fields.Char("product reference")
    dummy_barcode = fields.Char("product serial number")
    batch = fields.Char('Batch')
    production_id = fields.Many2one("mrp.production", string="Production Order")
    dummy_production_id = fields.Char("Production Order")
    final_lot_id = fields.Many2one('stock.production.lot', 'Lot/Serial Number', ondelete='restrict')
    dummy_batch = fields.Char("product batch number", index=True)
    software_rc_version = fields.Many2one(comodel_name="europlacer.trac.rc")
    dummy_rc_version = fields.Char("version of RC software")
    software_tr_version = fields.Many2one(comodel_name="europlacer.trac.tr")
    dummy_tr_version = fields.Char("version of the traceability file")
    date_lib = fields.Date("Date item lib", help="date of the item library")
    date_plib = fields.Date("Date package lib", help="date of the package library")
    warehouse_id = fields.Many2one('stock.warehouse', 'Warehouse', ondelete='cascade',
                                   default=lambda self: self.env['stock.warehouse'].search(
                                       [('company_id', '=', self.env.user.company_id.id)], limit=1))
    location_id = fields.Many2one('stock.location', 'Default Source Location',
                                  help="This is the default source location when you create a picking manually with "
                                       "this operation type. It is "
                                       "possible however to change it or that the routes put another location.")
    workcenter_id = fields.Many2one('mrp.workcenter', "Work Center")
    dummy_workcenter_id = fields.Char("Europlacer machine identification")
    partner_id = fields.Many2one("res.partner")
    error_index = fields.Char("Program issue")
    dummy = fields.Integer("Save current row")
    note = fields.Html('File informations')
    # location_id = fields.Many2one(
    #     'stock.location', "Source Location",
    #     default=lambda self: self.env['stock.picking.type'].browse(self._context.get('default_picking_type_id')).default_location_src_id)
    location_dest_id = fields.Many2one(
        'stock.location', "Destination Location",
        default=lambda self: self.env['stock.picking.type'].browse(
            self._context.get('default_picking_type_id')).default_location_dest_id)
    lines = fields.One2many(comodel_name="mrp.europlacer.trac.line", inverse_name="mrp_trac_id", string="Trace details")
    lines_wh = fields.One2many(comodel_name="europlacer.warehouse", inverse_name="trac_id",
                               string="Warehouse movement details")

    stage_id = fields.Many2one('europlacer.trac.stage', 'Stage',
                               group_expand='_read_group_stage_ids',
                               default=lambda self: self.env['europlacer.trac.stage'].search([], limit=1).id)

    @api.model
    def _read_group_stage_ids(self, stages, domain, order):
        """ Read group customization in order to display all the stages of the ECO type
        in the Kanban view, even if there is no ECO in that stage
        """
        stage_ids = stages._search([], order=order, access_rights_uid=SUPERUSER_ID)
        return stages.browse(stage_ids)

    @api.model_cr
    def _transient_clean_rows_older_than(self, seconds):
        assert self._transient, "Model %s is not transient, it cannot be vacuumed!" % self._name
        print_properties = False
        print_properties_wizards = False
        # Never delete rows used in last 5 minutes
        seconds = max(seconds, 300)
        query = ("SELECT id FROM " + self._table + " WHERE"
            " COALESCE(write_date, create_date, (now() at time zone 'UTC'))::timestamp"
            " < ((now() at time zone 'UTC') - interval %s)")
        self._cr.execute(query, ("%s seconds" % seconds,))
        ids = [x[0] for x in self._cr.fetchall()]
        # Remove before it the rows in product.properties.print
        if self._table == 'mrp.europlacer.trac':
            if self.mrp_production_id.state in ('done', 'cancel'):
                self.sudo().browse(ids).unlink()
        else:
            self.sudo().browse(ids).unlink()


class MrpEuroplacerTracLine(models.Model):
    _name = "mrp.europlacer.trac.line"
    _description = "Europlacer The Traceability option lines"

    mrp_trac_id = fields.Many2one(comodel_name="mrp.europlacer.trac", string="Hold trac")
    trac_id = fields.Many2one(comodel_name="europlacer.trac", string="Trace header")
    production_id = fields.Many2one("mrp.production", string="Production Order", related="trac_id.production_id")
    dummy_batch = fields.Char(related="trac_id.dummy_batch", string="product batch number")

    position = fields.Integer("Position")
    product_id = fields.Many2one(comodel_name="product.product", string="Item name")
    dummy_product_barcode = fields.Char("item code used for the production")
    dummy_product_name = fields.Char("item name")
    dummy_product_code = fields.Char("item code for reference")
    mark = fields.Char("Topographical mark")
    concerned_pattern = fields.Char("Concerned pattern",
                                    help='concerned pattern (- for root, 1 for each pattern call of order 1, ...). See the column "Pattern" in the menu "Placement program modification"')
    feeder_id = fields.Many2one(comodel_name="product.product", string="Feeder")
    dummy_feeder_barcode = fields.Char("serial number of the feeder")
    batch_id = fields.Many2one(
        'stock.picking.batch', string='Batch Picking', oldname="wave_id",
        help='Batch associated to this picking')
    dummy_batch_id = fields.Char("batch number of the item")
    location_id = fields.Many2one(
        'stock.location', 'Slot number feeder')
    dummy_location_id = fields.Char("slot number of the feeder")
    lot_id = fields.Many2one(
        'stock.production.lot', 'Lot/Serial Number',
        ondelete='restrict')
    dummy_product_sn = fields.Char("pattern serial number")
    pcb_lot_id = fields.Many2one(
        'stock.production.lot', 'PCB Lot/Serial Number',
        ondelete='restrict')
    pcb_product_id = fields.Many2one(comodel_name="product.product", string="PCB Single")
    package_id = fields.Many2one(
        'stock.quant.package', 'Reel',
        help='The package containing this quant')
    dummy_package_code = fields.Char("reel code")
    # check_ids = fields.One2many('quality.check', 'europlacer_trac_id', 'Checks')
    dummy_check_code = fields.Char("the electrical test procedure")
    tolerance = fields.Float("accepted tolerance in %")
    measure_theorical = fields.Float("theorical electrical value")
    measure = fields.Float("measured electrical value")

    @api.model_cr
    def _transient_clean_rows_older_than(self, seconds):
        assert self._transient, "Model %s is not transient, it cannot be vacuumed!" % self._name
        print_properties = False
        print_properties_wizards = False
        # Never delete rows used in last 5 minutes
        seconds = max(seconds, 300)
        query = ("SELECT id FROM " + self._table + " WHERE"
            " COALESCE(write_date, create_date, (now() at time zone 'UTC'))::timestamp"
            " < ((now() at time zone 'UTC') - interval %s)")
        self._cr.execute(query, ("%s seconds" % seconds,))
        ids = [x[0] for x in self._cr.fetchall()]
        # Remove before it the rows in product.properties.print
        if self._table == 'mrp.europlacer.trac.line':
            if self.mrp_trac_id.mrp_production_id.state not in ('done', 'cancel'):
                pass
        else:
            self.sudo().browse(ids).unlink()
