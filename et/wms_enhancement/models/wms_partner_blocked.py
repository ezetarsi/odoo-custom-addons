from odoo import models, fields, api, _


class WmsPartnerBlocked(models.Model):
    _name = 'wms.partner.blocked'
    _description = 'Clientes Bloqueados para WMS'

    partner_id = fields.Many2one(string="Cliente", comodel_name="res.partner", index=True)
    partner_type = fields.Selection(string="Tipo de cliente", related="partner_id.type", readonly=True, store=True)
    cuit = fields.Char(string="CUIT", related="partner_id.vat", store=True)
    is_debtor = fields.Boolean(string="Deudor", store=True)
    is_not_receive = fields.Boolean(string="No recibe", store=True)
    is_priority = fields.Boolean(string="Prioritario", store=True)
    
    _sql_constraints = [
        (
            'partner_id_uniq',
            'unique(partner_id)',
            'El cliente ya está registrado.'
        ),
    ]

    @api.onchange('partner_id')
    def _onchange_partner_id(self):
        if self.partner_id:
            self.cuit = self.partner_id.vat
            self.is_debtor = False
            self.is_not_receive = False
            self.is_priority = False

    @api.onchange('is_debtor')
    def onchange_is_debtor(self):
        for record in self:
            if record.is_debtor:
                record.is_not_receive = False
                record.is_priority = False
                
    @api.onchange('is_not_receive')
    def onchange_is_not_receive(self):
        for record in self:
            if record.is_not_receive:
                record.is_debtor = False
                record.is_priority = False
                
    @api.onchange('is_priority')
    def onchange_is_priority(self):
        for record in self:
            if record.is_priority:
                record.is_debtor = False
                record.is_not_receive = False
            
            
    @api.model
    def create(self, vals):
        record = super(WmsPartnerBlocked, self).create(vals)
        record.update_transfer_task_blocked_receive()
        return record 
    
    def update_transfer_task_blocked_receive(self):
        for record in self:
            if record.partner_id:
                # Buscar tareas de transferencia relacionadas con el cliente
                if record.partner_id.type == 'contact':
                        sql = """
                            UPDATE wms_task
                            SET is_debtor = %s, is_not_receive = %s, is_priority = %s
                            WHERE partner_id = %s and digip_state not in ('remitido', 'received')
                        """
                        self.env.cr.execute(sql, (record.is_debtor, record.is_not_receive, record.is_priority, record.partner_id.id))
                        
                        sql = """
                            UPDATE wms_transfer
                            SET is_debtor = %s, is_not_receive = %s, is_priority = %s
                            WHERE partner_id = %s and state not in ('finished', 'cancel')
                        """
                        self.env.cr.execute(sql, (record.is_debtor, record.is_not_receive, record.is_priority, record.partner_id.id))
                elif record.partner_id.type == 'delivery':
                        sql = """
                            UPDATE wms_task
                            SET is_debtor = %s, is_not_receive = %s, is_priority = %s
                            WHERE partner_address_id = %s and digip_state not in ('remitido', 'received')
                        """
                        self.env.cr.execute(sql, (record.is_debtor, record.is_not_receive, record.is_priority, record.partner_id.id))
                        
                        sql = """
                            UPDATE wms_transfer
                            SET is_debtor = %s, is_not_receive = %s, is_priority = %s
                            WHERE partner_address_id = %s and state not in ('finished', 'cancel')
                        """
                        self.env.cr.execute(sql, (record.is_debtor, record.is_not_receive, record.is_priority, record.partner_id.id))
        return True
                    
    def write(self, vals):
        res = super(WmsPartnerBlocked, self).write(vals)
        self.update_transfer_task_blocked_receive()
        return res
    
    
    #antes de eliminar el registro, se actualizan las tareas de transferencia relacionadas con el cliente para que no estén bloqueadas
    def unlink(self):
        for record in self:
            if record.partner_id:
                if record.partner_id.type == 'contact':
                        sql = """
                            UPDATE wms_task
                            SET is_debtor = False, is_not_receive = False, is_priority = False
                            WHERE partner_id = %s and digip_state not in ('remitido', 'received')
                        """
                        self.env.cr.execute(sql, (record.partner_id.id,))
                        
                        sql = """
                            UPDATE wms_transfer
                            SET is_debtor = False, is_not_receive = False, is_priority = False
                            WHERE partner_id = %s and state not in ('finished', 'cancel')
                        """
                        self.env.cr.execute(sql, (record.partner_id.id,))
                elif record.partner_id.type == 'delivery':
                        sql = """
                            UPDATE wms_task
                            SET is_debtor = False, is_not_receive = False, is_priority = False
                            WHERE partner_address_id = %s and digip_state not in ('remitido', 'received')
                        """
                        self.env.cr.execute(sql, (record.partner_id.id,))
                        
                        sql = """
                            UPDATE wms_transfer
                            SET is_debtor = False, is_not_receive = False, is_priority = False
                            WHERE partner_address_id = %s and state not in ('finished', 'cancel')
                        """
                        self.env.cr.execute(sql, (record.partner_id.id,))
        return super(WmsPartnerBlocked, self).unlink()
