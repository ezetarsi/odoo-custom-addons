from odoo import models, fields, api

class hrLicenseType(models.Model):
    _name = 'hr.license.type'
    _description = 'Tipo de Licencia'
    
    name = fields.Char('Nombre', required=True)
    description = fields.Text('Descripción')
    active = fields.Boolean('Activo', default=True)
    document_required = fields.Boolean(
        'Requiere documento',
        default=False,
        help='Marcado, la licencia de este tipo no se puede confirmar ni '
             'aprobar sin el respaldo adjunto: certificado médico, acta, '
             'constancia. Sin marcar el adjunto queda opcional.')